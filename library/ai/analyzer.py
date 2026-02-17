"""
Production-grade document analyzer for library assets.

This module replaces the old local model-based analysis with a cost-optimized
OpenAI-powered solution using the DocumentAnalysisAgent.

Features:
- Multi-modal file analysis (images, PDFs, documents, fonts)
- Cost optimization through smart model selection
- Rich metadata extraction for search
- Meilisearch integration
- Async processing support via Celery

Usage:
    from library.ai.analyzer import analyze_asset_file

    # Synchronous
    result = analyze_asset_file(asset)

    # Async (recommended for production)
    from library.tasks import analyze_asset_async
    analyze_asset_async.delay(asset.id)
"""
import os
import json
import tempfile
from typing import Dict, Any
from pathlib import Path
import magic

from django.template.defaultfilters import filesizeformat

from ai_agents.agents import analyze_document
from library.ai.types import FileData
from library.constants import FileTypeChoices, AssetTypeChoices


def determine_file_type(file_path: str) -> str:
    """
    Determine the file type category from MIME type.

    Returns: FileTypeChoices value
    """
    mime_type = magic.from_file(file_path, mime=True)

    if mime_type.startswith("image/"):
        return FileTypeChoices.IMAGE
    elif "pdf" in mime_type or any(x in mime_type for x in ["document", "word", "text"]):
        return FileTypeChoices.DOCUMENT
    elif "font" in mime_type or file_path.endswith(('.ttf', '.otf', '.woff', '.woff2')):
        return FileTypeChoices.FONT
    elif "zip" in mime_type or "archive" in mime_type:
        return FileTypeChoices.ARCHIVE
    else:
        return FileTypeChoices.OTHER


def should_use_deep_analysis(asset) -> bool:
    """
    Determine if deep analysis should be used based on asset type and size.

    Deep analysis uses GPT-4o (more expensive but better quality).
    Standard analysis uses GPT-4o-mini (cheaper, still good).

    Cost optimization strategy:
    - Use deep analysis for important design assets
    - Use standard analysis for general files
    - Use standard for large files to save tokens
    """
    # Check asset type
    if asset.asset_type == AssetTypeChoices.DESIGN:
        # Design assets get deep analysis if they're reasonably sized
        if asset.file.size < 5 * 1024 * 1024:  # < 5MB
            return True

    # Email attachment PDFs get deep analysis for text extraction
    if asset.asset_type == AssetTypeChoices.EMAIL_ATTACHMENT:
        if asset.file_type == FileTypeChoices.DOCUMENT and asset.file.size < 10 * 1024 * 1024:  # < 10MB
            return True

    # Check file size - large files use standard to save costs
    if asset.file.size > 10 * 1024 * 1024:  # > 10MB
        return False

    # Default to standard analysis
    return False


def analyze_asset_file(asset) -> FileData:
    """
    Analyze an asset file using the DocumentAnalysisAgent.

    This function:
    1. Saves the file temporarily
    2. Runs the DocumentAnalysisAgent
    3. Extracts structured information
    4. Returns FileData for Meilisearch indexing

    Args:
        asset: Asset model instance

    Returns:
        FileData object with rich metadata
    """
    file_name, extension = os.path.splitext(asset.file.name)

    # Get content type information
    content_type_name = ""
    content_type_id = None
    if asset.content_type:
        content_type_name = f"{asset.content_type.app_label}.{asset.content_type.model}"
        content_type_id = asset.content_type.id

    # Get created_by_id from asset
    created_by_id = None
    if hasattr(asset, 'created_by') and asset.created_by:
        created_by_id = asset.created_by.id

    # Prepare file data structure
    file_data = FileData(
        id=asset.pk,
        name=file_name,
        project_id=None,  # Set if asset has project relation
        client_id=None,
        project_name="",
        client_name="",
        created_by_id=created_by_id,
        created_at=asset.created_at,
        updated_at=asset.updated_at,
        file=asset.file.url,
        file_size=filesizeformat(asset.file.size),
        asset_type=asset.asset_type,
        content_type_name=content_type_name,
        content_type_id=content_type_id,
    )

    # Read file bytes
    try:
        file_bytes = asset.file.read()
    except Exception as e:
        print(f"Error reading file: {e}")
        file_data.description = f"Error reading file: {str(e)}"
        file_data.file_type = FileTypeChoices.OTHER
        return file_data

    # Create temporary file for analysis
    with tempfile.NamedTemporaryFile(delete=False, suffix=extension) as tmp:
        try:
            tmp.write(file_bytes)
            tmp.flush()

            # Determine file type
            file_type = determine_file_type(tmp.name)
            file_data.file_type = file_type

            # Determine analysis depth
            analysis_depth = 'deep' if should_use_deep_analysis(asset) else 'standard'

            # Run document analysis agent
            print(f"Analyzing {file_name} with {analysis_depth} analysis...")
            result = analyze_document(
                file_path=tmp.name,
                file_type=file_type,
                analysis_depth=analysis_depth,
                asset_name=file_name
            )

            # Extract analysis results
            if result.get('success') and 'analysis' in result:
                analysis = result['analysis']

                # Extract description
                file_data.description = analysis.get('description', '')

                # Extract tags
                tags = analysis.get('tags', [])
                if isinstance(tags, list):
                    file_data.tags = tags

                # Merge colors if present
                colors = analysis.get('colors', [])
                if colors:
                    if file_data.tags:
                        file_data.tags.extend(colors)
                    else:
                        file_data.tags = colors

                # Store full analysis in details field
                # This can be used for debugging or extended search
                asset.details = json.dumps(analysis, indent=2)

            else:
                # Analysis failed
                error = result.get('error', 'Unknown error')
                print(f"Analysis failed for {file_name}: {error}")
                file_data.description = f"Analysis failed: {error}"
                file_data.tags = [file_type]

        except Exception as e:
            print(f"Error during analysis: {e}")
            file_data.description = f"Analysis error: {str(e)}"
            file_data.tags = [file_data.file_type] if file_data.file_type else []

        finally:
            # Clean up temporary file
            try:
                os.unlink(tmp.name)
            except:
                pass

    return file_data


def analyze_asset_batch(assets: list) -> list[FileData]:
    """
    Analyze multiple assets in batch.

    This is more efficient than analyzing one-by-one.
    Can be used for bulk imports or migrations.

    Args:
        assets: List of Asset instances

    Returns:
        List of FileData objects
    """
    results = []

    for asset in assets:
        try:
            file_data = analyze_asset_file(asset)
            results.append(file_data)
        except Exception as e:
            print(f"Error analyzing asset {asset.id}: {e}")
            # Create minimal file_data on error
            content_type_name = ""
            content_type_id = None
            if asset.content_type:
                content_type_name = f"{asset.content_type.app_label}.{asset.content_type.model}"
                content_type_id = asset.content_type.id

            created_by_id = None
            if hasattr(asset, 'created_by') and asset.created_by:
                created_by_id = asset.created_by.id

            file_data = FileData(
                id=asset.pk,
                name=os.path.splitext(asset.file.name)[0],
                description=f"Error: {str(e)}",
                file_type=FileTypeChoices.OTHER,
                file=asset.file.url,
                file_size=filesizeformat(asset.file.size),
                asset_type=asset.asset_type,
                tags=[],
                created_by_id=created_by_id,
                content_type_name=content_type_name,
                content_type_id=content_type_id,
            )
            results.append(file_data)

    return results


# Backwards compatibility exports
def analyze_asset(asset) -> FileData:
    """
    Legacy function name for compatibility.
    Redirects to analyze_asset_file.
    """
    return analyze_asset_file(asset)

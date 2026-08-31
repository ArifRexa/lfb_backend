"""
LangChain tools for document and file analysis.

These tools provide specialized analysis for different file types:
- Images: OCR, object detection, color analysis using OpenAI Vision API
- PDFs: Text extraction and summarization
- Documents: Content extraction
- Fonts: Font characteristic analysis
- Metadata: File metadata extraction
"""
from typing import Any, Dict, Optional, Type, List, ClassVar
import base64
import os
from pathlib import Path
import json
from io import BytesIO

from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from PIL import Image
from colorthief import ColorThief
import webcolors
from math import sqrt
import magic

# OpenAI client for vision API
from openai import OpenAI
from django.conf import settings

from ai_agents.observability.openai_client import get_openai_client


class AnalyzeImageInput(BaseModel):
    """Input schema for AnalyzeImageTool."""
    file_path: str = Field(description="Path to the image file")
    detail_level: str = Field(
        default="auto",
        description="Detail level for vision API: 'low', 'high', or 'auto'"
    )


class AnalyzeImageTool(BaseTool):
    """
    Analyze images using OpenAI Vision API with cost optimization.

    Features:
    - OCR: Extract visible text
    - Object detection: Identify objects, scenes, people
    - Color analysis: Extract color palette
    - Design analysis: Identify composition, style
    - Text overlay: Detect UI elements, branding

    Cost optimization:
    - Resize images to 1024x1024 max (reduces tokens)
    - Use 'low' detail for simple images
    - Use 'auto' for balanced cost/quality
    """
    name: str = "analyze_image"
    description: str = """
    Analyze an image file using OpenAI Vision API.
    Extracts: visual description, text (OCR), colors, objects, design elements.
    Returns JSON with description, extracted_text, tags, colors, and metadata.
    Use this for: photos, screenshots, UI designs, logos, illustrations.
    """
    args_schema: Type[BaseModel] = AnalyzeImageInput

    MAX_SIZE: ClassVar[tuple] = (1024, 1024)  # Resize to save tokens

    def _run(self, file_path: str, detail_level: str = "auto") -> str:
        """Execute the tool."""
        try:
            # Initialize OpenAI client
            client = get_openai_client()

            # Resize and encode image
            image_data = self._prepare_image(file_path)

            # Extract color palette
            colors = self._extract_colors(file_path)

            # Analyze with OpenAI Vision
            response = client.chat.completions.create(
                model="gpt-4o-mini",  # Cost-effective model
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": """Analyze this image and provide a structured response with:
1. description: Detailed visual description (what's shown, colors, composition, mood)
2. extracted_text: Any visible text (OCR) - be thorough
3. tags: 8-10 searchable keywords
4. objects: List of identified objects/elements
5. style: Visual style (realistic, illustration, UI, logo, etc.)
6. use_case: Likely business use case

Format as JSON."""
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{image_data}",
                                    "detail": detail_level
                                }
                            }
                        ]
                    }
                ],
                max_tokens=800,
                temperature=0.1,
            )

            analysis = response.choices[0].message.content

            # Try to parse as JSON
            try:
                analysis_json = json.loads(analysis)
                # Add colors to the analysis
                analysis_json['colors'] = colors
                return json.dumps(analysis_json, indent=2)
            except json.JSONDecodeError:
                # If not JSON, wrap it
                return json.dumps({
                    "description": analysis,
                    "extracted_text": "",
                    "tags": [],
                    "colors": colors,
                    "metadata": {}
                }, indent=2)

        except Exception as e:
            return json.dumps({
                "error": f"Failed to analyze image: {str(e)}",
                "description": "",
                "tags": [],
                "colors": []
            })

    def _prepare_image(self, file_path: str) -> str:
        """Resize and encode image to base64."""
        with Image.open(file_path) as img:
            # Convert to RGB if needed
            if img.mode in ('RGBA', 'LA', 'P'):
                # Create white background
                background = Image.new('RGB', img.size, (255, 255, 255))
                if img.mode == 'P':
                    img = img.convert('RGBA')
                background.paste(img, mask=img.split()[-1] if img.mode in ('RGBA', 'LA') else None)
                img = background

            # Resize if too large
            if img.size[0] > self.MAX_SIZE[0] or img.size[1] > self.MAX_SIZE[1]:
                img.thumbnail(self.MAX_SIZE, Image.Resampling.LANCZOS)

            # Encode to base64
            buffer = BytesIO()
            img.save(buffer, format='JPEG', quality=85)
            return base64.b64encode(buffer.getvalue()).decode('utf-8')

    def _extract_colors(self, file_path: str) -> List[str]:
        """Extract dominant colors from image."""
        try:
            ct = ColorThief(file_path)
            palette = ct.get_palette(color_count=5, quality=10)
            return [self._rgb_to_color_name(color) for color in palette]
        except:
            return []

    def _rgb_to_color_name(self, rgb: tuple) -> str:
        """Convert RGB to color name or hex."""
        try:
            return webcolors.rgb_to_name(rgb, spec="css3")
        except ValueError:
            # Return hex if no exact name match
            return webcolors.rgb_to_hex(rgb)

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class ExtractPDFTextInput(BaseModel):
    """Input schema for ExtractPDFTextTool."""
    file_path: str = Field(description="Path to the PDF file")
    max_pages: int = Field(default=10, description="Maximum pages to analyze")
    summarize: bool = Field(default=True, description="Generate summary of content")


class ExtractPDFTextTool(BaseTool):
    """
    Extract and summarize text from PDF files.

    Cost optimization:
    - Limit pages analyzed (configurable)
    - Use GPT-4o-mini for summarization
    - Extract only key sections for large PDFs
    """
    name: str = "extract_pdf_text"
    description: str = """
    Extract text content from PDF files and generate a searchable summary.
    Use this for PDF documents to get: main topics, key information, summary.
    Returns JSON with extracted text, summary, tags, and metadata.
    """
    args_schema: Type[BaseModel] = ExtractPDFTextInput

    def _run(
        self,
        file_path: str,
        max_pages: int = 10,
        summarize: bool = True
    ) -> str:
        """Execute the tool."""
        try:
            import PyPDF2

            # Extract text from PDF
            text_content = []
            page_count = 0

            with open(file_path, 'rb') as file:
                pdf_reader = PyPDF2.PdfReader(file)
                total_pages = len(pdf_reader.pages)

                for i, page in enumerate(pdf_reader.pages[:max_pages]):
                    text = page.extract_text()
                    if text.strip():
                        text_content.append(text)
                        page_count += 1

            full_text = '\n\n'.join(text_content)

            # If summarization requested, use OpenAI
            if summarize and full_text:
                client = get_openai_client()

                # Truncate if too long (save tokens)
                max_chars = 10000
                text_for_analysis = full_text[:max_chars]
                if len(full_text) > max_chars:
                    text_for_analysis += "\n...[truncated]"

                response = client.chat.completions.create(
                    model="gpt-4o-mini",
                    messages=[
                        {
                            "role": "user",
                            "content": f"""Analyze this PDF content and provide:
1. summary: Concise summary (2-3 paragraphs)
2. main_topics: Key topics/themes
3. tags: 8-10 searchable keywords
4. document_type: Type of document (report, guide, article, etc.)
5. key_entities: Important names, dates, numbers

PDF Content:
{text_for_analysis}

Format as JSON."""
                        }
                    ],
                    max_tokens=600,
                    temperature=0.1,
                )

                analysis = response.choices[0].message.content

                try:
                    analysis_json = json.loads(analysis)
                    analysis_json['page_count'] = page_count
                    analysis_json['total_pages'] = total_pages
                    analysis_json['extracted_text'] = full_text[:1000]  # First 1000 chars
                    return json.dumps(analysis_json, indent=2)
                except:
                    return json.dumps({
                        "summary": analysis,
                        "extracted_text": full_text[:1000],
                        "page_count": page_count,
                        "total_pages": total_pages,
                        "tags": []
                    })
            else:
                return json.dumps({
                    "extracted_text": full_text[:1000],
                    "page_count": page_count,
                    "total_pages": total_pages,
                    "description": "PDF text extracted successfully",
                    "tags": []
                })

        except Exception as e:
            return json.dumps({
                "error": f"Failed to extract PDF text: {str(e)}",
                "description": "",
                "tags": []
            })

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class ExtractDocumentTextInput(BaseModel):
    """Input schema for ExtractDocumentTextTool."""
    file_path: str = Field(description="Path to the document file")


class ExtractDocumentTextTool(BaseTool):
    """
    Extract text from document files (TXT, MD, etc.).

    Handles plain text files and extracts key information.
    """
    name: str = "extract_document_text"
    description: str = """
    Extract and analyze text from document files (TXT, MD, RTF, etc.).
    Returns structured information about the document content.
    """
    args_schema: Type[BaseModel] = ExtractDocumentTextInput

    def _run(self, file_path: str) -> str:
        """Execute the tool."""
        try:
            # Read file with encoding detection
            encodings = ['utf-8', 'latin-1', 'cp1252']
            text = None

            for encoding in encodings:
                try:
                    with open(file_path, 'r', encoding=encoding) as f:
                        text = f.read()
                    break
                except UnicodeDecodeError:
                    continue

            if text is None:
                return json.dumps({
                    "error": "Could not decode file",
                    "description": "",
                    "tags": []
                })

            # Analyze with OpenAI if substantial content
            if len(text) > 100:
                client = get_openai_client()

                # Truncate for analysis
                text_for_analysis = text[:8000]

                response = client.chat.completions.create(
                    model="gpt-4o-mini",
                    messages=[
                        {
                            "role": "user",
                            "content": f"""Analyze this document and provide:
1. summary: Brief summary
2. main_topics: Key topics
3. tags: 6-8 keywords
4. document_type: Type (notes, article, code, etc.)

Document:
{text_for_analysis}

Format as JSON."""
                        }
                    ],
                    max_tokens=400,
                    temperature=0.1,
                )

                analysis = response.choices[0].message.content

                try:
                    analysis_json = json.loads(analysis)
                    analysis_json['extracted_text'] = text[:1000]
                    analysis_json['word_count'] = len(text.split())
                    return json.dumps(analysis_json, indent=2)
                except:
                    return json.dumps({
                        "description": analysis,
                        "extracted_text": text[:1000],
                        "word_count": len(text.split()),
                        "tags": []
                    })
            else:
                return json.dumps({
                    "description": "Short document",
                    "extracted_text": text,
                    "word_count": len(text.split()),
                    "tags": []
                })

        except Exception as e:
            return json.dumps({
                "error": f"Failed to extract document: {str(e)}",
                "tags": []
            })

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class AnalyzeFontInput(BaseModel):
    """Input schema for AnalyzeFontTool."""
    file_path: str = Field(description="Path to the font file")


class AnalyzeFontTool(BaseTool):
    """
    Analyze font files to extract characteristics.

    Extracts font metadata, family, style information.
    """
    name: str = "analyze_font"
    description: str = """
    Analyze font files (TTF, OTF, WOFF) to extract font characteristics.
    Returns font family, style, weight, and suggested use cases.
    """
    args_schema: Type[BaseModel] = AnalyzeFontInput

    def _run(self, file_path: str) -> str:
        """Execute the tool."""
        try:
            from fontTools import ttLib

            font = ttLib.TTFont(file_path)

            # Extract name table
            name_table = font['name']
            font_info = {}

            # Get font names
            for record in name_table.names:
                if record.nameID in [1, 2, 4, 6]:  # Family, Subfamily, Full name, PostScript
                    try:
                        name = record.toUnicode()
                        if record.nameID == 1:
                            font_info['family'] = name
                        elif record.nameID == 2:
                            font_info['subfamily'] = name
                        elif record.nameID == 4:
                            font_info['full_name'] = name
                        elif record.nameID == 6:
                            font_info['postscript_name'] = name
                    except:
                        pass

            # Determine style characteristics
            style_tags = []
            subfamily = font_info.get('subfamily', '').lower()

            if 'bold' in subfamily:
                style_tags.append('bold')
            if 'italic' in subfamily or 'oblique' in subfamily:
                style_tags.append('italic')
            if 'light' in subfamily:
                style_tags.append('light')
            if 'regular' in subfamily:
                style_tags.append('regular')

            # Check if serif/sans-serif (basic heuristic)
            font_name_lower = font_info.get('family', '').lower()
            if any(word in font_name_lower for word in ['sans', 'arial', 'helvetica', 'roboto']):
                style_tags.append('sans-serif')
            elif any(word in font_name_lower for word in ['serif', 'times', 'georgia']):
                style_tags.append('serif')
            elif any(word in font_name_lower for word in ['mono', 'code', 'courier']):
                style_tags.append('monospace')

            return json.dumps({
                "description": f"{font_info.get('family', 'Unknown')} - {font_info.get('subfamily', 'Unknown')} font",
                "tags": style_tags + [font_info.get('family', '').lower()],
                "metadata": font_info,
                "file_type": "font"
            }, indent=2)

        except Exception as e:
            return json.dumps({
                "error": f"Failed to analyze font: {str(e)}",
                "description": "Font file",
                "tags": ["font"]
            })

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class ExtractMetadataInput(BaseModel):
    """Input schema for ExtractMetadataTool."""
    file_path: str = Field(description="Path to the file")


class ExtractMetadataTool(BaseTool):
    """
    Extract general file metadata for any file type.

    Falls back tool when specific analyzers aren't available.
    """
    name: str = "extract_metadata"
    description: str = """
    Extract basic metadata from any file (size, type, mime, etc.).
    Use as fallback when other specialized tools aren't applicable.
    """
    args_schema: Type[BaseModel] = ExtractMetadataInput

    def _run(self, file_path: str) -> str:
        """Execute the tool."""
        try:
            path = Path(file_path)
            stat = path.stat()

            # Get MIME type
            mime_type = magic.from_file(file_path, mime=True)

            # Determine file category
            file_type = "other"
            if mime_type.startswith("image/"):
                file_type = "image"
            elif mime_type.startswith("video/"):
                file_type = "video"
            elif mime_type.startswith("audio/"):
                file_type = "audio"
            elif "pdf" in mime_type:
                file_type = "document"
            elif any(x in mime_type for x in ["text", "document", "word", "excel"]):
                file_type = "document"
            elif "font" in mime_type:
                file_type = "font"
            elif "zip" in mime_type or "archive" in mime_type:
                file_type = "archive"

            return json.dumps({
                "description": f"{file_type.title()} file: {path.name}",
                "tags": [file_type, path.suffix.lstrip('.')],
                "metadata": {
                    "filename": path.name,
                    "extension": path.suffix,
                    "size_bytes": stat.st_size,
                    "mime_type": mime_type,
                    "file_type": file_type
                },
                "file_type": file_type
            }, indent=2)

        except Exception as e:
            return json.dumps({
                "error": f"Failed to extract metadata: {str(e)}",
                "description": "File",
                "tags": []
            })

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")

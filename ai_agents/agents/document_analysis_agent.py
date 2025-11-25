"""
Document Analysis Agent - Intelligent file analysis for the library module.

This agent uses OpenAI's multimodal API (GPT-4 Vision) to analyze various file types:
- Images: Extract text (OCR), identify objects, colors, design elements
- PDFs: Extract and summarize content, identify structure
- Documents: Extract key information and generate descriptions
- Fonts: Analyze font characteristics
- Other files: Metadata extraction

Cost optimization strategies:
1. Use GPT-4o-mini for simple tasks (image captioning, basic OCR)
2. Use GPT-4o for complex analysis (design critique, detailed extraction)
3. Batch processing where possible
4. Smart image resizing to minimize token usage
5. Caching of results to avoid re-analysis
"""
from typing import Any, Dict, List, Optional, Literal
from pathlib import Path
import base64
import os
import magic
from PIL import Image
import io

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.agents.base import BaseAgent
from library.constants import FileTypeChoices


class DocumentAnalysisAgent(BaseAgent):
    """
    Agent that analyzes documents and extracts relevant information for search indexing.

    This agent handles multiple file types and uses cost-optimized strategies
    to extract maximum value while minimizing API costs.

    Usage:
        agent = DocumentAnalysisAgent()
        result = agent.run(
            file_path="/path/to/file.pdf",
            file_type="document",
            analysis_depth="standard"  # or "deep"
        )
    """

    agent_name = "document_analysis_agent"
    default_model = "gpt-4o-mini"  # Cost-effective for most tasks
    default_temperature = 0.1  # Low temperature for consistent extraction
    default_max_tokens = 2000  # Reasonable limit for descriptions

    # Cost optimization settings
    MAX_IMAGE_SIZE = (1024, 1024)  # Resize images to save tokens
    DEEP_ANALYSIS_MODEL = "gpt-4o"  # Use for complex analysis only

    def get_system_prompt(self) -> str:
        """Return the system prompt for document analysis."""
        return """You are an expert document and image analyzer specializing in metadata extraction and content understanding.

Your goal is to analyze files and extract rich, searchable information including:

For IMAGES:
- Visual description (objects, scenes, people, actions)
- Text content (OCR if text is visible)
- Design elements (colors, composition, style)
- Mood and tone
- Suggested tags and categories
- Business/professional context (logos, branding, UI elements)

For DOCUMENTS (PDF, Word, Text):
- Main topics and themes
- Key information and entities
- Document structure and type
- Summary of content (concise but informative)
- Suggested categories
- Important dates, names, or numbers

For FONTS:
- Font family and style
- Characteristics (serif, sans-serif, decorative)
- Mood and use cases
- Similar fonts

IMPORTANT GUIDELINES:
1. Be VERY concise and focused - prioritize quality over quantity
2. Focus on searchable keywords and relevant terms
3. Extract actual text when visible (critical for search)
4. Identify key visual elements that aid discovery
5. Suggest 5-10 highly relevant tags
6. Keep descriptions under 255 words - be succinct and meaningful
7. Output in structured JSON format
8. Every word should add search value - remove fluff

Always return your analysis as a JSON object with these keys:
{
    "description": "Main description of the file content",
    "extracted_text": "Any visible text (OCR)",
    "tags": ["tag1", "tag2", ...],
    "colors": ["color1", "color2", ...],  // for images
    "file_type": "detected file category",
    "metadata": {
        // Additional key-value pairs
    }
}"""

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to this agent."""
        from ai_agents.tools.document_tools import (
            AnalyzeImageTool,
            ExtractPDFTextTool,
            ExtractDocumentTextTool,
            AnalyzeFontTool,
            ExtractMetadataTool,
        )

        return [
            AnalyzeImageTool(),
            ExtractPDFTextTool(),
            ExtractDocumentTextTool(),
            AnalyzeFontTool(),
            ExtractMetadataTool(),
        ]

    def validate_input(self, **kwargs) -> bool:
        """Validate input parameters."""
        if 'file_path' not in kwargs:
            raise ValueError("file_path is required")

        file_path = kwargs['file_path']
        if not os.path.exists(file_path):
            raise ValueError(f"File not found: {file_path}")

        return True

    def prepare_input(self, **kwargs) -> str:
        """Transform input into a prompt for the agent."""
        file_path = kwargs.get('file_path')
        file_type = kwargs.get('file_type', 'unknown')
        analysis_depth = kwargs.get('analysis_depth', 'standard')
        asset_name = kwargs.get('asset_name', Path(file_path).name)

        # Detect MIME type
        mime_type = magic.from_file(file_path, mime=True)

        prompt = f"""
**DOCUMENT ANALYSIS REQUEST**

Asset Name: {asset_name}
File Path: {file_path}
Type: {file_type}
MIME: {mime_type}
Analysis Depth: {analysis_depth}

**YOUR TASK:**
Analyze this file and extract comprehensive, searchable information.

**CRITICAL: When calling any tool, you MUST use the File Path above: {file_path}**
Do NOT use the Asset Name as a file path - it is only a display name.

**INSTRUCTIONS:**

1. **USE THE APPROPRIATE TOOL WITH THE CORRECT PATH:**
   - For images: Use analyze_image tool with file_path="{file_path}"
   - For PDFs: Use extract_pdf_text tool with file_path="{file_path}"
   - For documents: Use extract_document_text tool with file_path="{file_path}"
   - For fonts: Use analyze_font tool with file_path="{file_path}"
   - For metadata: Use extract_metadata tool with file_path="{file_path}"

2. **EXTRACT INFORMATION:**
   Based on the file type, extract:
   - Visual/textual description
   - Any readable text (OCR for images)
   - Key themes and topics
   - Colors (for visual files)
   - Relevant tags for search
   - Technical metadata

3. **OPTIMIZE FOR SEARCH:**
   - Think about how users will search for this file
   - Use clear, searchable keywords and categories
   - Extract ALL text that appears in the file (critical for matching)
   - Focus on relevant, meaningful content - skip generic descriptions
   - Identify specific business/professional context and use cases

4. **OUTPUT FORMAT:**
   Return a structured JSON with:
   - description: Main content description (max 255 words - concise and search-focused)
   - extracted_text: Any text found in the file
   - tags: 5-10 highly relevant searchable tags
   - colors: Color palette (for images)
   - metadata: Additional useful information

**ANALYSIS DEPTH:**
{'DEEP ANALYSIS: Perform thorough examination with detailed extraction.' if analysis_depth == 'deep' else 'STANDARD ANALYSIS: Focus on key information efficiently.'}

Begin your analysis now.
"""

        return prompt.strip()

    def _optimize_model_selection(self, file_type: str, analysis_depth: str) -> str:
        """
        Select the most cost-effective model based on task complexity.

        Cost optimization strategy:
        - GPT-4o-mini: Simple tasks (basic OCR, simple descriptions)
        - GPT-4o: Complex tasks (design analysis, detailed extraction)
        """
        if analysis_depth == 'deep':
            return self.DEEP_ANALYSIS_MODEL

        # Use cheaper model for standard analysis
        return self.default_model


# Convenience function
def analyze_document(
    file_path: str,
    file_type: str = None,
    analysis_depth: Literal['standard', 'deep'] = 'standard',
    asset_name: str = None
) -> Dict[str, Any]:
    """
    Analyze a document and extract searchable information.

    Args:
        file_path: Path to the file to analyze
        file_type: Type of file (image, document, font, etc.)
        analysis_depth: 'standard' for basic analysis, 'deep' for detailed
        asset_name: Optional name for the asset

    Returns:
        Dictionary with analysis results:
        {
            'success': True/False,
            'output': 'Structured analysis',
            'metrics': {...},
            'analysis': {...}  # Parsed JSON if available
        }

    Example:
        result = analyze_document(
            file_path='/path/to/image.jpg',
            file_type='image',
            analysis_depth='standard'
        )
    """
    agent = DocumentAnalysisAgent()

    result = agent.run(
        file_path=file_path,
        file_type=file_type or 'unknown',
        analysis_depth=analysis_depth,
        asset_name=asset_name or Path(file_path).name
    )

    # Try to parse JSON from output
    if result['success']:
        import json
        try:
            # Extract JSON from the output
            output = result['output']
            if '{' in output and '}' in output:
                # Find JSON in the output
                start = output.find('{')
                end = output.rfind('}') + 1
                json_str = output[start:end]
                result['analysis'] = json.loads(json_str)
        except:
            # If JSON parsing fails, keep the raw output
            result['analysis'] = {
                'description': result['output'],
                'tags': [],
                'extracted_text': '',
            }

    return result

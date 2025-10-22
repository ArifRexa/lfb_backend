"""
Library AI module for asset analysis.

Production implementation using OpenAI-powered DocumentAnalysisAgent.
Supports multiple file types with cost-optimized analysis.
"""

# Import new analyzer
from .analyzer import (
    analyze_asset,
    analyze_asset_file,
    analyze_asset_batch,
)

# Export main functions
__all__ = [
    'analyze_asset',
    'analyze_asset_file',
    'analyze_asset_batch',
]

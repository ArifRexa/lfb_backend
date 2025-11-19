"""
Task Templates for AI-Powered Task Generation.

This module provides pre-defined task structures for different project types.
Templates ensure consistent, domain-specific task breakdowns.
"""
from .template_selector import get_template_for_project, fill_template_with_project_data
from .merchandise_templates import (
    MERCHANDISE_APPAREL_TEMPLATE,
    MERCHANDISE_PROMOTIONAL_TEMPLATE,
    MERCHANDISE_SIGNAGE_TEMPLATE,
    MERCHANDISE_PACKAGING_TEMPLATE,
)
from .design_templates import (
    DESIGN_LOGO_TEMPLATE,
    DESIGN_PRINT_TEMPLATE,
    DESIGN_SOCIAL_TEMPLATE,
    DESIGN_WEB_ASSETS_TEMPLATE,
)
from .digital_templates import (
    DIGITAL_WEBSITE_TEMPLATE,
    DIGITAL_EMAIL_TEMPLATE,
    DIGITAL_PRESENTATION_TEMPLATE,
)

__all__ = [
    'get_template_for_project',
    'fill_template_with_project_data',
    # Merchandise
    'MERCHANDISE_APPAREL_TEMPLATE',
    'MERCHANDISE_PROMOTIONAL_TEMPLATE',
    'MERCHANDISE_SIGNAGE_TEMPLATE',
    'MERCHANDISE_PACKAGING_TEMPLATE',
    # Design
    'DESIGN_LOGO_TEMPLATE',
    'DESIGN_PRINT_TEMPLATE',
    'DESIGN_SOCIAL_TEMPLATE',
    'DESIGN_WEB_ASSETS_TEMPLATE',
    # Digital
    'DIGITAL_WEBSITE_TEMPLATE',
    'DIGITAL_EMAIL_TEMPLATE',
    'DIGITAL_PRESENTATION_TEMPLATE',
]

"""
Template Selector - Intelligently selects the right task template for a project.

This module analyzes project details and returns the most appropriate task template.
"""
from typing import Dict, Any
from . import merchandise_templates, design_templates, digital_templates


def get_template_for_project(project_details: Dict[str, Any]) -> Dict[str, Any]:
    """
    Select appropriate task template based on project work_type and merch_item.

    Args:
        project_details: Dictionary from GetProjectDetailsTool containing:
            - work_type: str (e.g., "Apparel", "Logo Design", "Website")
            - work_type_category: str ("design", "merchandise", "digital")
            - merch_item: str (e.g., "T-Shirts", "Mugs") - for merchandise projects (flattened from first merch_items[0])

    Returns:
        Task template dictionary with main_tasks structure

    Examples:
        >>> project = {'work_type': 'Apparel', 'work_type_category': 'merchandise', 'merch_item': 'T-Shirts'}
        >>> template = get_template_for_project(project)
        >>> template['work_type']
        'Apparel (Merchandise)'
    """
    work_type_category = (project_details.get('work_type_category') or '').lower()
    work_type_name = project_details.get('work_type') or ''

    # Extract merch_item - now available as flattened field from GetProjectDetailsTool
    merch_item = project_details.get('merch_item') or ''

    # ===== MERCHANDISE CATEGORY =====
    if work_type_category == "merchandise":
        # Apparel items (T-Shirts, Hats, Fleece/Outerwear, etc.)
        if merch_item in [
            "T-Shirts",
            "Hats",
            "Fleece/Outerwear",
            "Polos/Knits",
            "Uniforms/Workwear",
            "Bags",
            "Accessories",
            "I'm not sure - looking for ideas",
        ]:
            return merchandise_templates.MERCHANDISE_APPAREL_TEMPLATE

        # Signage
        elif work_type_name == "Signage":
            return merchandise_templates.MERCHANDISE_SIGNAGE_TEMPLATE

        # Packaging
        elif work_type_name == "Packaging":
            return merchandise_templates.MERCHANDISE_PACKAGING_TEMPLATE

        # Promotional items (Mugs, Pens, Bags, Keychains, Water Bottles, etc.)
        else:
            return merchandise_templates.MERCHANDISE_PROMOTIONAL_TEMPLATE

    # ===== DESIGN CATEGORY =====
    elif work_type_category == "design":
        if work_type_name == "Logo Design":
            return design_templates.DESIGN_LOGO_TEMPLATE

        elif work_type_name == "Print Design":
            return design_templates.DESIGN_PRINT_TEMPLATE

        elif work_type_name == "Social Graphics":
            return design_templates.DESIGN_SOCIAL_TEMPLATE

        elif work_type_name == "Web Assets":
            return design_templates.DESIGN_WEB_ASSETS_TEMPLATE

        else:
            # Default to Logo Design template for unknown design types
            return design_templates.DESIGN_LOGO_TEMPLATE

    # ===== DIGITAL CATEGORY =====
    elif work_type_category == "digital":
        if work_type_name == "Website":
            return digital_templates.DIGITAL_WEBSITE_TEMPLATE

        elif work_type_name == "Email Template":
            return digital_templates.DIGITAL_EMAIL_TEMPLATE

        elif work_type_name == "Presentation":
            return digital_templates.DIGITAL_PRESENTATION_TEMPLATE

        else:
            # Default to Website template for unknown digital types
            return digital_templates.DIGITAL_WEBSITE_TEMPLATE

    # ===== FALLBACK - Generic Template =====
    else:
        # Return a simple generic template
        return _get_generic_template()


def _get_generic_template() -> Dict[str, Any]:
    """
    Fallback template for projects that don't match any specific category.

    This is a simple, generic task structure that can work for any project type.
    """
    return {
        "work_type": "Generic",
        "description": "Generic template for projects without specific category",
        "main_tasks": [
            {
                "order": 1,
                "name": "Project Planning & Requirements",
                "description_template": """Define project requirements and scope:

**Requirements:**
- Gather all project requirements
- Define deliverables
- Establish timeline: {desired_due_date}
- Identify stakeholders

**Planning:**
- Create project plan
- Define milestones
- Allocate resources

**Deliverable:**
- Project plan document
- Requirements specification""",
                "priority": 1,
                "depends_on_order": None,
                "dependent_status": None,
                "subtasks": [
                    {
                        "name": "Gather requirements",
                        "description": "Collect and document all project requirements from client",
                        "priority": 1
                    },
                    {
                        "name": "Create project plan",
                        "description": "Develop timeline and resource allocation plan",
                        "priority": 1
                    }
                ]
            },
            {
                "order": 2,
                "name": "Execution",
                "description_template": """Execute project deliverables:

**Execution Phase:**
- Implement planned deliverables
- Follow project timeline
- Maintain quality standards

**Quality Control:**
- Review work in progress
- Ensure requirements are met

**Deliverable:**
- Project work completed per requirements""",
                "priority": 1,
                "depends_on_order": 1,
                "dependent_status": "completed",
                "subtasks": []
            },
            {
                "order": 3,
                "name": "Client Review",
                "description_template": """Present work for client review:

**Review Phase:**
- Present completed work
- Collect client feedback
- Document requested changes

**Approval:**
- Get client sign-off or revision requests""",
                "priority": 1,
                "depends_on_order": 2,
                "dependent_status": "completed",
                "subtasks": []
            },
            {
                "order": 4,
                "name": "Revisions & Finalization",
                "description_template": """Apply feedback and finalize project:

**Revisions:**
- Apply client feedback
- Make requested changes
- Quality check

**Finalization:**
- Final review
- Prepare for delivery""",
                "priority": 1,
                "depends_on_order": 3,
                "dependent_status": "completed",
                "subtasks": []
            },
            {
                "order": 5,
                "name": "Delivery",
                "description_template": """Deliver final project:

**Delivery:**
- Package all deliverables
- Provide documentation
- Complete handoff

**Client:**
- Ship to: {ship_to_name}
- Address: {ship_to_address}
- Method: {delivery_method}

**Timeline:**
Target completion: {desired_due_date}""",
                "priority": 1,
                "depends_on_order": 4,
                "dependent_status": "completed",
                "subtasks": []
            }
        ]
    }


def fill_template_with_project_data(template: Dict[str, Any], project_details: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fill template placeholders with actual project data.

    Args:
        template: Task template dictionary
        project_details: Project information from GetProjectDetailsTool

    Returns:
        Template with descriptions filled with project data

    This helper function replaces {placeholder} values in task descriptions
    with actual project data like {quantity}, {merch_item}, {ship_to_address}, etc.
    """
    from .base_template import TaskTemplate

    # Convert dict to TaskTemplate instance
    task_template = TaskTemplate(
        work_type=template['work_type'],
        description=template['description'],
        main_tasks=template['main_tasks']
    )

    # Fill with project data
    filled_tasks = task_template.fill_with_project_data(project_details)

    return {
        'work_type': template['work_type'],
        'description': template['description'],
        'main_tasks': filled_tasks
    }

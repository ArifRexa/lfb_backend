"""
Base template structure for task generation.

All task templates follow this structure to ensure consistency.
"""
from typing import Dict, List, Optional, Any


class TaskTemplate:
    """
    Base class for task templates.

    A template defines:
    - Work type it applies to
    - Main tasks (limited to 5-8)
    - Each main task can have optional subtasks
    - Dependencies between tasks
    """

    def __init__(
        self,
        work_type: str,
        description: str,
        main_tasks: List[Dict[str, Any]]
    ):
        self.work_type = work_type
        self.description = description
        self.main_tasks = main_tasks

    def fill_with_project_data(self, project_details: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Fill template placeholders with actual project data.

        Args:
            project_details: Project information from GetProjectDetailsTool

        Returns:
            List of tasks with filled descriptions
        """
        filled_tasks = []

        for main_task in self.main_tasks:
            # Fill main task description
            filled_main_task = main_task.copy()
            filled_main_task['description'] = self._fill_description(
                main_task.get('description_template', ''),
                project_details
            )

            # Fill subtask descriptions
            if 'subtasks' in main_task:
                filled_subtasks = []
                for subtask in main_task['subtasks']:
                    filled_subtask = subtask.copy()
                    filled_subtask['description'] = self._fill_description(
                        subtask.get('description', ''),
                        project_details
                    )
                    filled_subtasks.append(filled_subtask)
                filled_main_task['subtasks'] = filled_subtasks

            filled_tasks.append(filled_main_task)

        return filled_tasks

    def _fill_description(self, template: str, project_data: Dict[str, Any]) -> str:
        """
        Replace {placeholders} in template with actual project data and convert to HTML.

        Supports:
        - {quantity}
        - {merch_item}
        - {decoration_method}
        - {delivery_method}
        - {ship_to_name}
        - {ship_to_address}
        - {desired_due_date}
        - {sizes_breakdown}
        - {brand}
        - etc.

        Returns HTML formatted description.
        """
        # Get client info safely
        client_info = project_data.get('client', {})
        client_name = client_info.get('name', 'client') if isinstance(client_info, dict) else 'client'

        # Build full shipping address
        full_address = project_data.get('full_ship_address', '')
        if not full_address:
            # Fallback: construct from individual fields
            addr_parts = []
            if project_data.get('ship_to_address'):
                addr_parts.append(project_data['ship_to_address'])
            if project_data.get('ship_to_city'):
                addr_parts.append(project_data['ship_to_city'])
            if project_data.get('ship_to_state'):
                addr_parts.append(project_data['ship_to_state'])
            if project_data.get('ship_to_zip'):
                addr_parts.append(project_data['ship_to_zip'])
            full_address = ', '.join(addr_parts) if addr_parts else 'N/A'

        # Create safe replacement dict with defaults
        # All fields now come from flattened structure in GetProjectDetailsTool
        replacement_dict = {
            'quantity': str(project_data.get('quantity')) if project_data.get('quantity') else 'N/A',
            'merch_item': project_data.get('merch_item') or 'item',
            'brand': project_data.get('brand') or 'N/A',
            'decoration_method': project_data.get('decoration_method') or 'N/A',
            'delivery_method': project_data.get('delivery_method') or 'N/A',
            'ship_to_name': project_data.get('ship_to_name') or 'N/A',
            'ship_to_address': full_address,
            'desired_due_date': project_data.get('desired_due_date') or 'TBD',
            'work_type': project_data.get('work_type') or 'work',
            'client_name': client_name,
            'sizes_breakdown': project_data.get('sizes_breakdown') or project_data.get('sizes') or 'N/A',
        }

        # Safe format - only replace placeholders that exist
        try:
            filled_text = template.format(**replacement_dict)
        except KeyError as e:
            # If placeholder not found, use template as-is
            # This allows templates to use optional placeholders
            filled_text = template

        # Convert to HTML format
        return self._convert_to_html(filled_text)

    def _convert_to_html(self, text: str) -> str:
        """
        Convert markdown-style text to HTML with proper tags.

        Handles:
        - **bold** -> <strong>bold</strong>
        - Bullet points (- item) -> <ul><li>item</li></ul>
        - Numbered lists (1. item) -> <ol><li>item</li></ol>
        - Sections separated by blank lines -> <p> paragraphs
        - Headers (e.g., **Section:**) -> <strong>Section:</strong>
        """
        if not text or not text.strip():
            return "<p></p>"

        lines = text.strip().split('\n')
        html_parts = []
        current_paragraph = []
        in_list = False
        list_type = None  # 'ul' or 'ol'
        list_items = []

        for line in lines:
            stripped = line.strip()

            # Check for bullet point
            if stripped.startswith('- '):
                if current_paragraph:
                    # Close any open paragraph
                    html_parts.append(f"<p>{' '.join(current_paragraph)}</p>")
                    current_paragraph = []

                if not in_list or list_type != 'ul':
                    # Close previous list if different type
                    if in_list and list_items:
                        html_parts.append(f"<{list_type}>{''.join(list_items)}</{list_type}>")
                        list_items = []
                    in_list = True
                    list_type = 'ul'

                item_text = stripped[2:].strip()
                item_text = self._format_inline_markdown(item_text)
                list_items.append(f"<li>{item_text}</li>")

            # Check for numbered list
            elif stripped and stripped[0].isdigit() and '. ' in stripped[:4]:
                if current_paragraph:
                    html_parts.append(f"<p>{' '.join(current_paragraph)}</p>")
                    current_paragraph = []

                if not in_list or list_type != 'ol':
                    if in_list and list_items:
                        html_parts.append(f"<{list_type}>{''.join(list_items)}</{list_type}>")
                        list_items = []
                    in_list = True
                    list_type = 'ol'

                item_text = stripped.split('. ', 1)[1] if '. ' in stripped else stripped
                item_text = self._format_inline_markdown(item_text)
                list_items.append(f"<li>{item_text}</li>")

            # Empty line - paragraph break
            elif not stripped:
                if in_list:
                    # Close list
                    if list_items:
                        html_parts.append(f"<{list_type}>{''.join(list_items)}</{list_type}>")
                    list_items = []
                    in_list = False
                    list_type = None
                elif current_paragraph:
                    # Close paragraph
                    html_parts.append(f"<p>{' '.join(current_paragraph)}</p>")
                    current_paragraph = []

            # Regular text line
            else:
                if in_list:
                    # Close list before starting paragraph
                    if list_items:
                        html_parts.append(f"<{list_type}>{''.join(list_items)}</{list_type}>")
                    list_items = []
                    in_list = False
                    list_type = None

                formatted_line = self._format_inline_markdown(stripped)
                current_paragraph.append(formatted_line)

        # Close any remaining open elements
        if in_list and list_items:
            html_parts.append(f"<{list_type}>{''.join(list_items)}</{list_type}>")
        elif current_paragraph:
            html_parts.append(f"<p>{' '.join(current_paragraph)}</p>")

        return ''.join(html_parts) if html_parts else "<p></p>"

    def _format_inline_markdown(self, text: str) -> str:
        """
        Format inline markdown elements like **bold**.

        Args:
            text: Text with markdown formatting

        Returns:
            Text with HTML formatting
        """
        import re

        # Replace **bold** with <strong>bold</strong>
        text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)

        # Replace *italic* with <em>italic</em>
        text = re.sub(r'\*(.+?)\*', r'<em>\1</em>', text)

        return text

    def to_dict(self) -> Dict[str, Any]:
        """Convert template to dictionary format."""
        return {
            'work_type': self.work_type,
            'description': self.description,
            'main_tasks': self.main_tasks
        }

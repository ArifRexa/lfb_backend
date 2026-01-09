"""
Utility functions for library app.
"""
import re


def sanitize_folder_name(name: str) -> str:
    """
    Sanitize folder name by removing special characters.

    Args:
        name: The folder name to sanitize

    Returns:
        Sanitized folder name safe for filesystem use
    """
    if not name:
        return ""
    # Replace spaces with underscores and remove special characters
    name = re.sub(r'[^\w\s-]', '', name)
    name = re.sub(r'[-\s]+', '_', name)
    return name.strip('_')


def build_hierarchical_path(
    base_folder: str,
    client=None,
    project=None,
    entity_code: str = "",
    vendor=None,
    filename: str = ""
) -> str:
    """
    Build hierarchical file path based on relationships.

    Hierarchy: base_folder → client → project → entity_code → filename
    Falls back gracefully if relationships don't exist.

    Args:
        base_folder: Base folder name (e.g., "bills", "purchase_orders")
        client: Client object with 'name' attribute
        project: Project object with 'code' attribute
        entity_code: Code/identifier for the entity (e.g., bill code, PO code)
        vendor: Vendor object with 'name' attribute (fallback if no client)
        filename: The filename to append

    Returns:
        Complete hierarchical path string
    """
    path_parts = ["assets", base_folder]

    # Add client name if exists
    if client:
        client_name = sanitize_folder_name(getattr(client, "name", "")) or "client"
        path_parts.append(client_name)

        # Add project code if exists
        if project:
            project_code = sanitize_folder_name(getattr(project, "code", "")) or "project"
            path_parts.append(project_code)

    # Fallback to vendor if no client (useful for purchase orders)
    elif vendor:
        vendor_name = sanitize_folder_name(getattr(vendor, "name", "")) or "vendor"
        path_parts.append(vendor_name)

    # Add entity code if provided
    if entity_code:
        path_parts.append(entity_code)

    # Add filename
    if filename:
        path_parts.append(filename)

    return "/".join(path_parts)


def get_client_from_object(obj) -> object:
    """
    Extract client from an object.

    Args:
        obj: Object that may have a 'client' attribute

    Returns:
        Client object or None
    """
    return getattr(obj, "client", None)


def get_project_from_object(obj) -> object:
    """
    Extract project from an object.

    Args:
        obj: Object that may have a 'project' attribute

    Returns:
        Project object or None
    """
    return getattr(obj, "project", None)


def get_vendor_from_object(obj) -> object:
    """
    Extract vendor from an object.

    Args:
        obj: Object that may have a 'vendor' attribute

    Returns:
        Vendor object or None
    """
    return getattr(obj, "vendor", None)

"""
Utility functions for library app.
"""
import io
import os
import re
import zipfile
from typing import Any, Iterable, Iterator, Tuple, Union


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


def safe_filename(name: str, fallback: str = "download") -> str:
    """
    Build a filesystem/header safe filename from an arbitrary string.

    Args:
        name: The raw name to sanitize
        fallback: Value to return if sanitization leaves nothing usable

    Returns:
        A safe filename containing only ``A-Za-z0-9._-``
    """
    name = os.path.basename(name or "").strip()
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    return name.strip("_") or fallback


class ZipBuffer(io.RawIOBase):
    """A writable buffer that hands out (and clears) whatever has been written."""

    def __init__(self):
        self._chunk = b""

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self._chunk += data
        return len(data)

    def take(self) -> bytes:
        data, self._chunk = self._chunk, b""
        return data


# A source can be a Django FieldFile-like object (has ``name`` and ``open``)
# or an explicit ``(arcname, file)`` tuple.
ZipSource = Union[Any, Tuple[str, Any]]


def stream_files_as_zip(
    files: Iterable[ZipSource],
    compression: int = zipfile.ZIP_DEFLATED,
) -> Iterator[bytes]:
    """
    Stream an iterable of files as a zip archive without buffering everything
    in memory.

    Each item may be either:
      * a Django ``FieldFile``-like object (exposing ``name`` and ``open``), or
      * a ``(arcname, file)`` tuple to control the name used inside the archive.

    Duplicate names inside the archive are de-duplicated (``name.pdf``,
    ``name_1.pdf``, ...).

    Args:
        files: Iterable of file sources to add to the archive
        compression: zipfile compression constant (defaults to ``ZIP_DEFLATED``)

    Yields:
        Chunks of the resulting zip archive as ``bytes``.
    """
    buffer = ZipBuffer()
    used_names: dict[str, int] = {}
    with zipfile.ZipFile(buffer, "w", compression) as zip_file:
        for item in files:
            if isinstance(item, tuple):
                raw_name, file = item
            else:
                file, raw_name = item, getattr(item, "name", "")

            arc_name = unique_arcname(raw_name, used_names)
            with file.open("rb") as source, zip_file.open(arc_name, "w") as dest:
                for chunk in iter(lambda: source.read(64 * 1024), b""):
                    dest.write(chunk)
                    data = buffer.take()
                    if data:
                        yield data
            data = buffer.take()
            if data:
                yield data
    data = buffer.take()
    if data:
        yield data


def unique_arcname(raw_name: str, used_names: dict) -> str:
    base = safe_filename(os.path.basename(raw_name or ""), fallback="file")
    if base not in used_names:
        used_names[base] = 0
        return base
    used_names[base] += 1
    root, ext = os.path.splitext(base)
    return f"{root}_{used_names[base]}{ext}"

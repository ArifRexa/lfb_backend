import datetime
import os
from pydantic import BaseModel, field_validator, model_validator
from math import sqrt
from colorthief import ColorThief
import webcolors
import tempfile
import magic

from library.ai.types import FileData
from library.constants import FileTypeChoices
from django.template.defaultfilters import filesizeformat
from .image import generate_description as generate_image_description


def closest_css3_name(rgb):
    """
    Return (exact_name_or_None, closest_name) for a given RGB tuple.
    rgb: (r, g, b) with 0–255 ints
    """
    r, g, b = rgb
    try:
        exact = webcolors.rgb_to_name(rgb, spec="css3")
        return exact
    except ValueError:
        exact = None
    css3_names = webcolors.names("css3")  # returns a list of names
    name_to_hex = {
        name: webcolors.name_to_hex(name, spec="css3") for name in css3_names
    }

    min_dist, closest_name = float("inf"), None
    for name, hex_value in name_to_hex.items():
        cr, cg, cb = webcolors.hex_to_rgb(hex_value)
        dist = sqrt((r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2)
        if dist < min_dist:
            min_dist, closest_name = dist, name

    return closest_name


def analyze_image(file_path):
    top_colors = ColorThief(file_path).get_palette(color_count=2)
    tags = []
    description = generate_image_description(file_path)
    for color in top_colors:
        tags.append(webcolors.rgb_to_hex(color))
    return tags, description


def get_file_type(file_path):
    mime = magic.from_file(file_path, mime=True)
    return mime


def analyze_asset(asset) -> FileData:
    file_name, extension = os.path.splitext(asset.file.name)

    project = asset.project

    file_data = FileData(
        id=asset.pk,
        name=file_name,
        project_id=asset.project_id,
        client_id=project.client_id if project else None,
        project_name=project.name if project else "",
        client_name=project.client.name if project else "",
        created_at=asset.created_at,
        updated_at=asset.updated_at,
        file=asset.file.url,
        file_size=filesizeformat(asset.file.size),
        asset_type=asset.asset_type,
    )
    file_bytes = asset.file.read()
    tags = []
    description = ""
    file_type = ""
    with tempfile.NamedTemporaryFile(delete=True, suffix=extension) as tmp:
        tmp.write(file_bytes)
        tmp.flush()  # ensure data is written
        mime = get_file_type(tmp.name)

        if mime.startswith("image/"):
            tags, description = analyze_image(tmp.name)
            file_type = FileTypeChoices.IMAGE

    file_data.tags = tags
    file_data.description = description
    file_data.file_type = file_type
    return file_data

from __future__ import annotations

from typing import Any

from django.core.management.base import CommandError
from django.db import transaction

from project.models.catalog import (
    DecorationMethod,
    DeliveryMethod,
    MerchItem,
    WorkType,
)

MERCH_WORK_TYPES: dict[str, tuple[str, WorkType.Category]] = {
    "logo": ("Logo Design", WorkType.Category.DESIGN),
    "print": ("Print Design", WorkType.Category.DESIGN),
    "social": ("Social Graphics", WorkType.Category.DESIGN),
    "webasset": ("Web Assets", WorkType.Category.DESIGN),
    "apparel": ("Apparel", WorkType.Category.MERCHANDISE),
    "signage": ("Signage", WorkType.Category.MERCHANDISE),
    "swag": ("Promotional Items", WorkType.Category.MERCHANDISE),
    "packaging": ("Packaging", WorkType.Category.MERCHANDISE),
    "website": ("Website", WorkType.Category.DIGITAL),
    "email": ("Email Template", WorkType.Category.DIGITAL),
    "presentation": ("Presentation", WorkType.Category.DIGITAL),
}

MERCH_ITEMS: list[dict[str, Any]] = [
    {
        "name": "T-Shirts",
        "work_type": "apparel",
        "order": 1,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "Hats",
        "work_type": "apparel",
        "order": 2,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "Fleece/Outerwear",
        "work_type": "apparel",
        "order": 3,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "Polos/Knits",
        "work_type": "apparel",
        "order": 4,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "Uniforms/Workwear",
        "work_type": "apparel",
        "order": 5,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "Bags",
        "work_type": "apparel",
        "order": 6,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "Accessories",
        "work_type": "apparel",
        "order": 7,
        "allow_brand_input": True,
        "allow_size_input": True,
    },
    {
        "name": "I'm not sure - looking for ideas",
        "work_type": "apparel",
        "order": 8,
        "allow_brand_input": True,
        "allow_size_input": True,
        "requires_single_item": True,
    },
    {"name": "Tote Bags", "work_type": "swag", "order": 1},
    {"name": "Backpacks & Duffels", "work_type": "swag", "order": 2},
    {"name": "Lanyards", "work_type": "swag", "order": 3},
    {"name": "Wristbands", "work_type": "swag", "order": 4},
    {"name": "Keychains", "work_type": "swag", "order": 5},
    {"name": "Mugs", "work_type": "swag", "order": 6},
    {"name": "Water Bottles", "work_type": "swag", "order": 7},
    {"name": "Tumblers", "work_type": "swag", "order": 8},
    {"name": "Pens & Stationery", "work_type": "swag", "order": 9},
    {"name": "Tech Accessories", "work_type": "swag", "order": 10},
    {"name": "Calendars", "work_type": "print", "order": 1},
    {"name": "Umbrellas", "work_type": "swag", "order": 11},
    {"name": "Badges & Pins", "work_type": "swag", "order": 12},
    {"name": "Stickers", "work_type": "swag", "order": 13},
    {"name": "Towels", "work_type": "swag", "order": 14},
    {"name": "Blankets", "work_type": "swag", "order": 15},
]

DECORATION_METHODS: dict[str, tuple[str, str]] = {
    "screen_print": (
        "Screen Printing",
        "Best for bulk orders and bold graphics.",
    ),
    "dtg": ("DTG (Direct to Garment)", "Full-color prints on cotton shirts."),
    "heat_transfer": (
        "Heat Transfer",
        "Flexible for small runs with multi-color designs.",
    ),
    "heat_transfer_vinyl": (
        "Heat Transfer Vinyl",
        "Great for polos and small batches.",
    ),
    "embroidery": ("Embroidery", "Adds a premium textured finish."),
    "chenille_patch": (
        "Chenille Patch",
        "Retro textured decoration used on hoodies/jackets.",
    ),
    "woven_patch": ("Woven Patch", "Fine detail patches for headwear or bags."),
    "three_d_puff": (
        "3D Puff Embroidery",
        "Raised embroidery ideal for structured caps.",
    ),
    "laser_engraving": ("Laser Engraving", "Ideal for metal or glass items."),
    "reflective_heat_transfer": (
        "Reflective Heat Transfer",
        "Adds visibility on workwear or safety apparel.",
    ),
    "dye_sublimation": (
        "Dye Sublimation",
        "Edge-to-edge color for polyester, lanyards, and accessories.",
    ),
    "sublimation": (
        "Sublimation",
        "Used for mugs, blankets, towels, and polyester apparel.",
    ),
    "uv_printing": (
        "UV Printing",
        "Full-color, high-resolution surface prints.",
    ),
    "pad_printing": ("Pad Printing", "Pens, stationery, and small tech items."),
    "offset_printing": ("Offset Printing", "Bulk paper goods such as calendars."),
    "digital_printing": ("Digital Printing", "Short-run paper/sticker work."),
    "full_color_print": ("Full-Color Print", "Vivid multi-color decoration."),
    "die_cast": ("Die-Cast", "Metal badges and pins."),
    "enamel_fill": ("Enamel Fill", "Color-fill pins and badges."),
    "debossed": ("Debossed", "Recessed marks on silicone or leather goods."),
    "embossed": ("Embossed", "Raised marks on silicone or leather goods."),
    "kiss_cut": ("Kiss Cut", "Sticker contour cuts."),
    "die_cut": ("Die Cut", "Custom sticker silhouettes."),
    "digital_transfer": (
        "Digital Transfer",
        "Umbrellas or odd shapes needing flexible prints.",
    ),
    "woven_logo": ("Woven Logo", "Woven decoration for lanyards or fabric."),
}

DELIVERY_METHODS: dict[str, tuple[str, bool]] = {
    "pickup": ("I will pickup", False),
    "ship": ("Deliver to Me", True),
}

MERCH_WORK_TYPE_DELIVERY_METHODS: dict[str, tuple[str, ...]] = {
    "apparel": ("pickup", "ship"),
    "signage": ("pickup", "ship"),
    "swag": ("pickup", "ship"),
    "packaging": ("pickup", "ship"),
}


def _ensure_fields(instance, **fields: Any) -> None:
    updated_fields: list[str] = []
    for attr, value in fields.items():
        if getattr(instance, attr) != value:
            setattr(instance, attr, value)
            updated_fields.append(attr)
    if updated_fields:
        instance.save(update_fields=updated_fields)


def seed_catalog() -> dict[str, int]:
    stats = {
        "work_types_created": 0,
        "decorations_created": 0,
        "delivery_methods_created": 0,
        "merch_items_created": 0,
    }
    with transaction.atomic():
        work_type_objs: dict[str, WorkType] = {}
        for key, (name, category) in MERCH_WORK_TYPES.items():
            obj, created = WorkType.objects.get_or_create(
                name=name,
                defaults={"category": category, "description": name},
            )
            _ensure_fields(obj, category=category, description=name)
            work_type_objs[key] = obj
            stats["work_types_created"] += int(created)

        for _, (display_name, best_for) in DECORATION_METHODS.items():
            obj, created = DecorationMethod.objects.get_or_create(
                name=display_name,
                defaults={"description": display_name, "best_for": best_for},
            )
            _ensure_fields(obj, description=display_name, best_for=best_for)
            stats["decorations_created"] += int(created)

        delivery_method_objs: dict[str, DeliveryMethod] = {}
        for key, (name, requires_address) in DELIVERY_METHODS.items():
            obj, created = DeliveryMethod.objects.get_or_create(
                name=name,
                defaults={"requires_address": requires_address},
            )
            _ensure_fields(obj, requires_address=requires_address)
            delivery_method_objs[key] = obj
            stats["delivery_methods_created"] += int(created)

        for item in MERCH_ITEMS:
            work_type_key = item["work_type"]
            work_type = work_type_objs.get(work_type_key)
            if work_type is None:
                raise CommandError(
                    f"Unknown work_type '{work_type_key}' for merch item '{item['name']}'."
                )
            sizes = item.get("sizes", [])
            sizing_notes = ", ".join(size[0] for size in sizes)
            allow_brand_input = item.get("allow_brand_input", True)
            allow_size_input = item.get("allow_size_input", bool(sizes))
            requires_single_item = item.get("requires_single_item", False)
            order = item.get("order", 0)

            merch_item, created = MerchItem.objects.get_or_create(
                name=item["name"],
                defaults={
                    "work_type": work_type,
                    "sizing_notes": sizing_notes,
                    "allow_brand_input": allow_brand_input,
                    "allow_size_input": allow_size_input,
                    "requires_single_item": requires_single_item,
                    "order": order,
                },
            )
            _ensure_fields(
                merch_item,
                work_type=work_type,
                sizing_notes=sizing_notes,
                allow_brand_input=allow_brand_input,
                allow_size_input=allow_size_input,
                requires_single_item=requires_single_item,
                order=order,
            )
            stats["merch_items_created"] += int(created)

        for work_type_key, work_type in work_type_objs.items():
            delivery_keys = MERCH_WORK_TYPE_DELIVERY_METHODS.get(work_type_key, ())
            if not delivery_keys:
                continue

            try:
                methods = [delivery_method_objs[key] for key in delivery_keys]
            except KeyError as exc:
                raise CommandError(
                    f"Unknown delivery method key '{exc.args[0]}' "
                    f"for work type '{work_type_key}'."
                ) from exc

            work_type.delivery_methods.set(methods)

    return stats

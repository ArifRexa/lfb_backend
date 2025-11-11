from django.db import models, transaction
from app.utils.mixins.models import NameModelMixin


class WorkType(NameModelMixin):
    class Category(models.TextChoices):
        DESIGN = "design", "Design"
        MERCHANDISE = "merchandise", "Merchandise"
        DIGITAL = "digital", "Digital"

    category = models.CharField(max_length=32, choices=Category.choices)
    description = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["name"]


class DecorationMethod(NameModelMixin):
    description = models.TextField(blank=True, default="")
    best_for = models.TextField(blank=True, default="")  # glossary text

    class Meta:
        ordering = ["name"]


class DeliveryMethod(NameModelMixin):
    transit_days = models.PositiveSmallIntegerField(default=0)
    is_default = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]


class MerchCategory(NameModelMixin):
    work_type = models.ForeignKey(
        WorkType,
        on_delete=models.PROTECT,
        related_name="merch_categories",
    )
    description = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["name"]


class MerchItem(NameModelMixin):
    category = models.ForeignKey(
        MerchCategory, related_name="items", on_delete=models.CASCADE
    )
    default_work_type = models.ForeignKey(
        WorkType, on_delete=models.PROTECT, related_name="items"
    )
    default_delivery_method = models.ForeignKey(
        DeliveryMethod, on_delete=models.PROTECT, null=True, blank=True
    )
    sizing_notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["name"]


class MerchSizeOption(models.Model):
    item = models.ForeignKey(
        MerchItem, related_name="sizes", on_delete=models.CASCADE
    )
    label = models.CharField(max_length=50)  # e.g. "XS–5XL"
    cut = models.CharField(max_length=32, blank=True)  # "Unisex", "Ladies"
    youth = models.BooleanField(default=False)
    minimum_order_quantity = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["label"]
        unique_together = ("item", "label", "cut", "youth")


class MerchItemDecoration(models.Model):
    item = models.ForeignKey(
        MerchItem, related_name="decorations", on_delete=models.CASCADE
    )
    decoration_method = models.ForeignKey(
        DecorationMethod, related_name="item_links", on_delete=models.CASCADE
    )
    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["item", "decoration_method"]
        unique_together = ("item", "decoration_method")


def create_default_merch_instances():
    """
    Populate WorkType, DecorationMethod, DeliveryMethod, MerchCategory, MerchItem,
    MerchSizeOption, and MerchItemDecoration using the catalog document.
    Safe to call multiple times (uses get_or_create throughout).
    """

    work_types_data = {
        "design_logo": ("Logo Design", WorkType.Category.DESIGN),
        "design_print": ("Print Design", WorkType.Category.DESIGN),
        "design_social": ("Social Graphics", WorkType.Category.DESIGN),
        "design_webasset": ("Web Assets", WorkType.Category.DESIGN),
        "merch_apparel": ("Apparel", WorkType.Category.MERCHANDISE),
        "merch_signage": ("Signage", WorkType.Category.MERCHANDISE),
        "merch_swag": ("Promotional Items", WorkType.Category.MERCHANDISE),
        "merch_packaging": ("Packaging", WorkType.Category.MERCHANDISE),
        "digital_website": ("Website", WorkType.Category.DIGITAL),
        "digital_email": ("Email Template", WorkType.Category.DIGITAL),
        "digital_presentation": ("Presentation", WorkType.Category.DIGITAL),
    }

    decoration_methods = {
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

    delivery_methods = {
        "pickup": ("Pickup", 0, True),
        "courier": ("Courier", 3, False),
    }

    categories = {
        "apparel": ("Apparel", "merch_apparel"),
        "accessories": ("Accessories", "merch_swag"),
        "drinkware": ("Drinkware", "merch_swag"),
        "office_tech": ("Office & Tech", "merch_swag"),
        "lifestyle": ("Lifestyle / Miscellaneous", "merch_swag"),
    }

    items = [
        {
            "name": "T-Shirts",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [
                ("XS-5XL", "Unisex", False, 24),
                ("S-3XL", "Ladies", False, 24),
                ("Youth sizes", "", True, 12),
            ],
            "decorations": [
                "screen_print",
                "dtg",
                "heat_transfer",
                "embroidery",
            ],
        },
        {
            "name": "Polo Shirts",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [("XS–4XL", "Unisex/Ladies", False, 12)],
            "decorations": [
                "embroidery",
                "heat_transfer_vinyl",
                "screen_print",
            ],
        },
        {
            "name": "Hoodies & Sweatshirts",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [
                ("XS–5XL", "Unisex", False, 24),
                ("S–3XL", "Ladies", False, 24),
                ("Youth sizes", "", True, 12),
            ],
            "decorations": [
                "screen_print",
                "embroidery",
                "dtg",
                "chenille_patch",
            ],
        },
        {
            "name": "Jackets",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [
                ("XS–4XL", "Unisex", False, 12),
                ("S–3XL", "Ladies", False, 12),
            ],
            "decorations": ["embroidery", "woven_patch", "heat_transfer"],
        },
        {
            "name": "Caps & Hats",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [
                ("Adjustable", "One size", False, 48),
                ("S/M/L", "Fitted", False, 48),
            ],
            "decorations": [
                "embroidery",
                "woven_patch",
                "three_d_puff",
                "screen_print",
            ],
        },
        {
            "name": "Pants & Shorts",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [("XS–3XL", "Unisex", False, 24)],
            "decorations": ["embroidery", "heat_transfer"],
        },
        {
            "name": "Workwear",
            "category": "apparel",
            "work_type": "merch_apparel",
            "sizes": [("S–5XL", "Unisex", False, 24)],
            "decorations": [
                "embroidery",
                "screen_print",
                "reflective_heat_transfer",
            ],
        },
        {
            "name": "Tote Bags",
            "category": "accessories",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 50)],
            "decorations": ["screen_print", "heat_transfer", "embroidery"],
        },
        {
            "name": "Backpacks & Duffels",
            "category": "accessories",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 25)],
            "decorations": ["embroidery", "woven_patch", "screen_print"],
        },
        {
            "name": "Lanyards",
            "category": "accessories",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 100)],
            "decorations": [
                "dye_sublimation",
                "screen_print",
                "woven_logo",
            ],
        },
        {
            "name": "Wristbands",
            "category": "accessories",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 200)],
            "decorations": ["debossed", "embossed", "screen_print"],
        },
        {
            "name": "Keychains",
            "category": "accessories",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 200)],
            "decorations": [
                "laser_engraving",
                "full_color_print",
                "embossed",
            ],
        },
        {
            "name": "Mugs",
            "category": "drinkware",
            "work_type": "merch_swag",
            "sizes": [
                ("11oz", "", False, 36),
                ("15oz", "", False, 36),
                ("20oz", "", False, 36),
            ],
            "decorations": ["screen_print", "sublimation", "laser_engraving"],
        },
        {
            "name": "Water Bottles",
            "category": "drinkware",
            "work_type": "merch_swag",
            "sizes": [
                ("500ml", "", False, 48),
                ("750ml", "", False, 48),
                ("1L", "", False, 48),
            ],
            "decorations": ["laser_engraving", "screen_print", "uv_printing"],
        },
        {
            "name": "Tumblers",
            "category": "drinkware",
            "work_type": "merch_swag",
            "sizes": [
                ("16oz", "", False, 48),
                ("20oz", "", False, 48),
                ("30oz", "", False, 48),
            ],
            "decorations": ["laser_engraving", "uv_printing", "pad_printing"],
        },
        {
            "name": "Pens & Stationery",
            "category": "office_tech",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 250)],
            "decorations": ["pad_printing", "laser_engraving", "screen_print"],
        },
        {
            "name": "Tech Accessories",
            "category": "office_tech",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 100)],
            "decorations": ["uv_printing", "laser_engraving", "sublimation"],
        },
        {
            "name": "Calendars",
            "category": "office_tech",
            "work_type": "design_print",
            "sizes": [("A3", "", False, 100), ("A4", "", False, 100)],
            "decorations": ["offset_printing", "digital_printing"],
        },
        {
            "name": "Umbrellas",
            "category": "lifestyle",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 50)],
            "decorations": ["screen_print", "digital_transfer"],
        },
        {
            "name": "Badges & Pins",
            "category": "lifestyle",
            "work_type": "merch_swag",
            "sizes": [("One size", "", False, 100)],
            "decorations": ["die_cast", "full_color_print", "enamel_fill"],
        },
        {
            "name": "Stickers",
            "category": "lifestyle",
            "work_type": "merch_swag",
            "sizes": [("Custom dimensions", "", False, 250)],
            "decorations": ["digital_printing", "kiss_cut", "die_cut"],
        },
        {
            "name": "Towels",
            "category": "lifestyle",
            "work_type": "merch_swag",
            "sizes": [
                ("S", "", False, 50),
                ("M", "", False, 50),
                ("L", "", False, 50),
            ],
            "decorations": ["embroidery", "screen_print"],
        },
        {
            "name": "Blankets",
            "category": "lifestyle",
            "work_type": "merch_swag",
            "sizes": [
                ('50"x60"', "", False, 25),
                ('60"x80"', "", False, 25),
            ],
            "decorations": ["embroidery", "sublimation"],
        },
    ]

    with transaction.atomic():
        work_type_objs = {}
        for key, (name, category) in work_types_data.items():
            work_type_objs[key], _ = WorkType.objects.get_or_create(
                name=name,
                defaults={"category": category, "description": name},
            )

        decoration_objs = {}
        for key, (name, best_for) in decoration_methods.items():
            decoration_objs[key], _ = DecorationMethod.objects.get_or_create(
                name=name,
                defaults={
                    "description": name,
                    "best_for": best_for,
                },
            )

        delivery_objs = {}
        for key, (name, transit_days, is_default) in delivery_methods.items():
            delivery_objs[key], _ = DeliveryMethod.objects.get_or_create(
                name=name,
                defaults={
                    "transit_days": transit_days,
                    "is_default": is_default,
                },
            )

        category_objs = {}
        for key, (name, work_type_key) in categories.items():
            category_objs[key], _ = MerchCategory.objects.get_or_create(
                name=name,
                defaults={
                    "work_type": work_type_objs[work_type_key],
                    "description": name,
                },
            )

        default_delivery = delivery_objs.get("courier") or next(
            iter(delivery_objs.values())
        )

        for item in items:
            category = category_objs[item["category"]]
            work_type = work_type_objs[item["work_type"]]
            merch_item, _ = MerchItem.objects.get_or_create(
                name=item["name"],
                defaults={
                    "category": category,
                    "default_work_type": work_type,
                    "default_delivery_method": default_delivery,
                    "sizing_notes": ", ".join(size[0] for size in item["sizes"]),
                },
            )

            for size in item["sizes"]:
                if len(size) == 4:
                    label, cut, youth, moq = size
                else:
                    label, cut, youth = size
                    moq = 0
                size_obj, created = MerchSizeOption.objects.get_or_create(
                    item=merch_item,
                    label=label,
                    cut=cut,
                    youth=youth,
                    defaults={"minimum_order_quantity": moq},
                )
                if not created and moq and (
                    size_obj.minimum_order_quantity != moq
                ):
                    size_obj.minimum_order_quantity = moq
                    size_obj.save(update_fields=["minimum_order_quantity"])

            for deco_key in item["decorations"]:
                MerchItemDecoration.objects.get_or_create(
                    item=merch_item,
                    decoration_method=decoration_objs[deco_key],
                )

    return {
        "work_types": len(work_type_objs),
        "decorations": len(decoration_objs),
        "delivery_methods": len(delivery_objs),
        "categories": len(category_objs),
        "items": len(items),
    }

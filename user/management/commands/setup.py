from __future__ import annotations

from typing import Any

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from project.models.catalog import (
    DecorationMethod,
    DeliveryMethod,
    MerchCategory,
    MerchItem,
    MerchItemDecoration,
    MerchSizeOption,
    WorkType,
)
from user.constants import UserRoleChoices
from user.models import User

USER_HIERARCHY: list[dict[str, Any]] = [
    {
        "email": "jacqueline@wearelfb.com",
        "name": "Jacqueline Carpenter",
        "role": UserRoleChoices.OWNER,
        "password": "Password123",
    },
    {
        "email": "michael@wearelfb.com",
        "name": "Michael Carpenter",
        "role": UserRoleChoices.OWNER,
        "password": "Password123",
    },
    {
        "email": "kate@wearelfb.com",
        "name": "Kate Boucek",
        "role": UserRoleChoices.PROJECT_MANAGER,
        "password": "Password123",
    },
    {
        "email": "jana@wearelfb.com",
        "name": "Jana Misener",
        "role": UserRoleChoices.PRODUCTION_LEAD,
        "password": "Password123",
        "reports_to": "kate@wearelfb.com",
    },
    {
        "email": "mariel@wearelfb.com",
        "name": "Mariel Ramsey",
        "role": UserRoleChoices.DESIGN_LEAD,
        "password": "Password123",
        "reports_to": "kate@wearelfb.com",
    },
    {
        "email": "zach@wearelfb.com",
        "name": "Zach Shappley",
        "role": UserRoleChoices.PHOTOGRAPHER_LEAD,
        "password": "Password123",
        "reports_to": "kate@wearelfb.com",
    },
    {
        "email": "marcos@wearelfb.com",
        "name": "Marcos David",
        "role": UserRoleChoices.JR_DESIGNER,
        "password": "Password123",
    },
    {
        "email": "katie@wearelfb.com",
        "name": "Katie Brock",
        "role": UserRoleChoices.JR_DESIGNER,
        "password": "Password123",
    },
    {
        "email": "carter@wearelfb.com",
        "name": "Carter Lane",
        "role": UserRoleChoices.JR_PHOTOGRAPHER,
        "password": "Password123",
        "reports_to": "carter@wearelfb.com",
    },
    {
        "email": "will@wearelfb.com",
        "name": "Will Moss",
        "role": UserRoleChoices.OTHER,
        "password": "Password123",
    },
    {
        "email": "caroline@wearelfb.com",
        "name": "Caroline Robinson",
        "role": UserRoleChoices.OTHER,
        "password": "Password123",
    },
    {
        "email": "samantha@wearelfb.com",
        "name": "Samantha Roberson",
        "role": UserRoleChoices.OTHER,
        "password": "Password123",
    },
    {
        "email": "client@wearelfb.com",
        "name": "Test Client",
        "role": UserRoleChoices.CLIENT,
        "password": "Password123",
    },
]

MERCH_WORK_TYPES: dict[str, tuple[str, WorkType.Category]] = {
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

DELIVERY_METHODS: dict[str, tuple[str, int, bool]] = {
    "pickup": ("Pickup", 0, True),
    "courier": ("Courier", 3, False),
}

MERCH_CATEGORIES: dict[str, tuple[str, str]] = {
    "apparel": ("Apparel", "merch_apparel"),
    "accessories": ("Accessories", "merch_swag"),
    "drinkware": ("Drinkware", "merch_swag"),
    "office_tech": ("Office & Tech", "merch_swag"),
    "lifestyle": ("Lifestyle / Miscellaneous", "merch_swag"),
}

MERCH_ITEMS: list[dict[str, Any]] = [
    {
        "name": "T-Shirts",
        "category": "apparel",
        "work_type": "merch_apparel",
        "sizes": [
            ("XS-5XL", "Unisex", 24),
            ("S-3XL", "Ladies", 24),
            ("Youth sizes", "", 12),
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
        "sizes": [("XS-4XL", "Unisex/Ladies", 12)],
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
            ("XS–5XL", "Unisex", 24),
            ("S–3XL", "Ladies", 24),
            ("Youth sizes", "", 12),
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
            ("XS–4XL", "Unisex", 12),
            ("S–3XL", "Ladies", 12),
        ],
        "decorations": ["embroidery", "woven_patch", "heat_transfer"],
    },
    {
        "name": "Caps & Hats",
        "category": "apparel",
        "work_type": "merch_apparel",
        "sizes": [
            ("Adjustable", "One size", 48),
            ("S/M/L", "Fitted", 48),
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
        "sizes": [("XS–3XL", "Unisex", 24)],
        "decorations": ["embroidery", "heat_transfer"],
    },
    {
        "name": "Workwear",
        "category": "apparel",
        "work_type": "merch_apparel",
        "sizes": [("S-5XL", "Unisex", 24)],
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
        "sizes": [("One size", "", 50)],
        "decorations": ["screen_print", "heat_transfer", "embroidery"],
    },
    {
        "name": "Backpacks & Duffels",
        "category": "accessories",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 25)],
        "decorations": ["embroidery", "woven_patch", "screen_print"],
    },
    {
        "name": "Lanyards",
        "category": "accessories",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 100)],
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
        "sizes": [("One size", "", 200)],
        "decorations": ["debossed", "embossed", "screen_print"],
    },
    {
        "name": "Keychains",
        "category": "accessories",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 200)],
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
            ("11oz", "", 36),
            ("15oz", "", 36),
            ("20oz", "", 36),
        ],
        "decorations": ["screen_print", "sublimation", "laser_engraving"],
    },
    {
        "name": "Water Bottles",
        "category": "drinkware",
        "work_type": "merch_swag",
        "sizes": [
            ("500ml", "", 48),
            ("750ml", "", 48),
            ("1L", "", 48),
        ],
        "decorations": ["laser_engraving", "screen_print", "uv_printing"],
    },
    {
        "name": "Tumblers",
        "category": "drinkware",
        "work_type": "merch_swag",
        "sizes": [
            ("16oz", "", 48),
            ("20oz", "", 48),
            ("30oz", "", 48),
        ],
        "decorations": ["laser_engraving", "uv_printing", "pad_printing"],
    },
    {
        "name": "Pens & Stationery",
        "category": "office_tech",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 250)],
        "decorations": ["pad_printing", "laser_engraving", "screen_print"],
    },
    {
        "name": "Tech Accessories",
        "category": "office_tech",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 100)],
        "decorations": ["uv_printing", "laser_engraving", "sublimation"],
    },
    {
        "name": "Calendars",
        "category": "office_tech",
        "work_type": "design_print",
        "sizes": [("A3", "", 100), ("A4", "", 100)],
        "decorations": ["offset_printing", "digital_printing"],
    },
    {
        "name": "Umbrellas",
        "category": "lifestyle",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 50)],
        "decorations": ["screen_print", "digital_transfer"],
    },
    {
        "name": "Badges & Pins",
        "category": "lifestyle",
        "work_type": "merch_swag",
        "sizes": [("One size", "", 100)],
        "decorations": ["die_cast", "full_color_print", "enamel_fill"],
    },
    {
        "name": "Stickers",
        "category": "lifestyle",
        "work_type": "merch_swag",
        "sizes": [("Custom dimensions", "", 250)],
        "decorations": ["digital_printing", "kiss_cut", "die_cut"],
    },
    {
        "name": "Towels",
        "category": "lifestyle",
        "work_type": "merch_swag",
        "sizes": [
            ("S", "", 50),
            ("M", "", 50),
            ("L", "", 50),
        ],
        "decorations": ["embroidery", "screen_print"],
    },
    {
        "name": "Blankets",
        "category": "lifestyle",
        "work_type": "merch_swag",
        "sizes": [
            ('50"x60"', "", 25),
            ('60"x80"', "", 25),
        ],
        "decorations": ["embroidery", "sublimation"],
    },
]


def _ensure_fields(instance, **fields):
    updated_fields: list[str] = []
    for attr, value in fields.items():
        if getattr(instance, attr) != value:
            setattr(instance, attr, value)
            updated_fields.append(attr)
    if updated_fields:
        instance.save(update_fields=updated_fields)


def seed_merch_catalog() -> dict[str, int]:
    with transaction.atomic():
        work_type_objs: dict[str, WorkType] = {}
        for key, (name, category) in MERCH_WORK_TYPES.items():
            obj, _ = WorkType.objects.get_or_create(
                name=name,
                defaults={"category": category, "description": name},
            )
            _ensure_fields(obj, category=category, description=name)
            work_type_objs[key] = obj

        decoration_objs: dict[str, DecorationMethod] = {}
        for key, (name, best_for) in DECORATION_METHODS.items():
            obj, _ = DecorationMethod.objects.get_or_create(
                name=name,
                defaults={"description": name, "best_for": best_for},
            )
            _ensure_fields(obj, description=name, best_for=best_for)
            decoration_objs[key] = obj

        delivery_objs: dict[str, DeliveryMethod] = {}
        for key, (name, transit_days, is_default) in DELIVERY_METHODS.items():
            requires_address = key != "pickup"
            obj, _ = DeliveryMethod.objects.get_or_create(
                name=name,
                defaults={
                    "transit_days": transit_days,
                    "is_default": is_default,
                    "requires_address": requires_address,
                },
            )
            _ensure_fields(
                obj,
                transit_days=transit_days,
                is_default=is_default,
                requires_address=requires_address,
            )
            delivery_objs[key] = obj

        category_objs: dict[str, MerchCategory] = {}
        for key, (name, work_type_key) in MERCH_CATEGORIES.items():
            obj, _ = MerchCategory.objects.get_or_create(
                name=name,
                defaults={
                    "work_type": work_type_objs[work_type_key],
                    "description": name,
                },
            )
            _ensure_fields(
                obj,
                work_type=work_type_objs[work_type_key],
                description=name,
            )
            category_objs[key] = obj

        default_delivery = delivery_objs.get("courier") or next(
            iter(delivery_objs.values())
        )

        for item in MERCH_ITEMS:
            category = category_objs[item["category"]]
            work_type = work_type_objs[item["work_type"]]
            sizing_notes = ", ".join(size[0] for size in item["sizes"])

            merch_item, _ = MerchItem.objects.get_or_create(
                name=item["name"],
                defaults={
                    "category": category,
                    "default_work_type": work_type,
                    "default_delivery_method": default_delivery,
                    "sizing_notes": sizing_notes,
                },
            )
            _ensure_fields(
                merch_item,
                category=category,
                default_work_type=work_type,
                default_delivery_method=default_delivery,
                sizing_notes=sizing_notes,
            )

            for size in item["sizes"]:
                label, cut, moq = size
                size_obj, _ = MerchSizeOption.objects.get_or_create(
                    item=merch_item,
                    label=label,
                    cut=cut,
                    defaults={"minimum_order_quantity": moq},
                )
                if moq and size_obj.minimum_order_quantity != moq:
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
        "items": len(MERCH_ITEMS),
    }


class Command(BaseCommand):
    help = "Create the default user hierarchy and merch catalog used by LFB."

    def handle(self, *args, **options):
        user_stats = self._seed_users()
        # merch_stats = seed_merch_catalog()

        self.stdout.write(
            self.style.SUCCESS(
                "Setup complete.\n"
                f"- Users: {user_stats['created']} created, {user_stats['updated']} updated\n"
                # f"- Merch catalog: {merch_stats['work_types']} work types, "
                # f"{merch_stats['decorations']} decoration methods, "
                # f"{merch_stats['delivery_methods']} delivery methods, "
                # f"{merch_stats['categories']} categories, "
                # f"{merch_stats['items']} items"
            )
        )

    def _seed_users(self) -> dict[str, int]:
        stats = {"created": 0, "updated": 0}
        payload_by_email: dict[str, dict[str, Any]] = {}
        for entry in USER_HIERARCHY:
            email = entry["email"].lower()
            payload_by_email[email] = {**entry, "email": email}

        created_users: dict[str, User] = {}
        resolving: set[str] = set()

        def ensure_user(email: str) -> User:
            if email in created_users:
                return created_users[email]
            if email in resolving:
                raise CommandError(
                    f"Circular reports_to detected while resolving {email}."
                )
            payload = payload_by_email.get(email)
            if not payload:
                raise CommandError(
                    f"User hierarchy references unknown email '{email}'."
                )

            resolving.add(email)
            reports_to = payload.get("reports_to")
            superior: User | None = None
            if reports_to:
                manager_email = reports_to.lower()
                if manager_email != email:
                    manager = created_users.get(manager_email)
                    if manager is None:
                        manager_payload = payload_by_email.get(manager_email)
                        if manager_payload is None:
                            raise CommandError(
                                f"User '{email}' reports to unknown email '{reports_to}'."
                            )
                        manager = ensure_user(manager_email)
                    superior = manager

            user = self._create_or_update_user(payload, superior, stats)
            created_users[email] = user
            resolving.remove(email)
            return user

        for user_email in payload_by_email:
            ensure_user(user_email)

        return stats

    def _create_or_update_user(
        self, payload: dict[str, Any], superior: User | None, stats: dict[str, int]
    ) -> User:
        email = payload["email"].lower()
        password = payload.get("password")
        hashed_password = make_password(password or User.objects.make_random_password())
        defaults = {
            "username": email,
            "name": payload["name"],
            "role": payload["role"],
            "superior": superior,
            "password": hashed_password,
        }

        user, created = User.objects.get_or_create(email=email, defaults=defaults)

        updated = False
        if not created:
            for field, value in defaults.items():
                if getattr(user, field) != value:
                    setattr(user, field, value)
                    updated = True

        if password and not user.check_password(password):
            user.set_password(password)
            updated = True

        if created or updated:
            user.save()
            stats["created" if created else "updated"] += 1

        return user

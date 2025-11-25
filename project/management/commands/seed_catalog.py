from __future__ import annotations

from typing import Any, Dict, Iterable, Iterator, Tuple

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from project.constants import ShippingMethodChoices
from project.models.catalog import (
    DecorationMethod,
    MerchItem,
    MerchItemBrandSuggestion,
    WorkType,
)

CATALOG_DATA: list[dict[str, Any]] = [
    {
        "category": "Digital",
        "merch_categories": [
            {"name": "Presentation"},
            {"name": "Email Template"},
            {"name": "Website"},
        ],
    },
    {
        "work_type": "Merchandise",
        "merch_categories": [
            {
                "name": "Packaging",
                "decoration_methods": [
                    "Screen Printing",
                    "DTG (Direct to Garment)",
                    "Heat Transfer",
                    "Heat Transfer Vinyl",
                    "Embroidery",
                    "Chenille Patch",
                    "Woven Patch",
                    "3D Puff Embroidery",
                    "Laser Engraving",
                    "Reflective Heat Transfer",
                    "Dye Sublimation",
                    "Sublimation",
                    "UV Printing",
                    "Pad Printing",
                    "Offset Printing",
                    "Digital Printing",
                    "Full-Color Print",
                    "Die-Cast",
                    "Enamel Fill",
                    "Debossed",
                    "Embossed",
                    "Kiss Cut",
                    "Die Cut",
                    "Digital Transfer",
                    "Woven Logo",
                ],
            },
            {
                "name": "Promotional Items",
                "decoration_methods": [
                    "Screen Printing",
                    "DTG (Direct to Garment)",
                    "Heat Transfer",
                    "Heat Transfer Vinyl",
                    "Embroidery",
                    "Chenille Patch",
                    "Woven Patch",
                    "3D Puff Embroidery",
                    "Laser Engraving",
                    "Reflective Heat Transfer",
                    "Dye Sublimation",
                    "Sublimation",
                    "UV Printing",
                    "Pad Printing",
                    "Offset Printing",
                    "Digital Printing",
                    "Full-Color Print",
                    "Die-Cast",
                    "Enamel Fill",
                    "Debossed",
                    "Embossed",
                    "Kiss Cut",
                    "Die Cut",
                    "Digital Transfer",
                    "Woven Logo",
                ],
            },
            {
                "name": "Signage",
                "decoration_methods": [
                    "Screen Printing",
                    "DTG (Direct to Garment)",
                    "Heat Transfer",
                    "Heat Transfer Vinyl",
                    "Embroidery",
                    "Chenille Patch",
                    "Woven Patch",
                    "3D Puff Embroidery",
                    "Laser Engraving",
                    "Reflective Heat Transfer",
                    "Dye Sublimation",
                    "Sublimation",
                    "UV Printing",
                    "Pad Printing",
                    "Offset Printing",
                    "Digital Printing",
                    "Full-Color Print",
                    "Die-Cast",
                    "Enamel Fill",
                    "Debossed",
                    "Embossed",
                    "Kiss Cut",
                    "Die Cut",
                    "Digital Transfer",
                    "Woven Logo",
                ],
            },
            {
                "name": "Apparel",
                "delivery_methods": [
                    {
                        "name": "I want to pick up",
                        "value": ShippingMethodChoices.PICKUP,
                        "is_require_address": False,
                    },
                    {
                        "name": "Ship to me",
                        "value": ShippingMethodChoices.COURIER,
                        "is_require_address": True,
                    },
                ],
                "merch_types": [
                    {
                        "name": "T-Shirts",
                        "brands": [
                            {"name": "ABC"},
                            {"name": "Others"},
                        ],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                        "is_custom_input": False,
                    },
                    {
                        "name": "Hats",
                        "brands": [],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                    },
                    {
                        "name": "Fleece/Outwear",
                        "brands": [],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                    },
                    {
                        "name": "Polos/Knits",
                        "brands": [],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                    },
                    {
                        "name": "Uniforms",
                        "brands": [],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                    },
                    {
                        "name": "Bags",
                        "brands": [],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                    },
                    {
                        "name": "Accessories",
                        "brands": [],
                        "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                    },
                ],
            },
        ],
    },
    {
        "work_type": "Design",
        "merch_categories": [
            {"name": "Web Assets"},
            {"name": "Social Graphics"},
            {"name": "Print Design"},
        ],
    },
]


def seed_catalog_from_definition(
    catalog_definition: Iterable[dict[str, Any]] | None = None,
) -> Dict[str, int]:
    """Seed work types, merch items, decoration methods, and brand suggestions."""

    definition = list(catalog_definition or CATALOG_DATA)
    stats = {
        "work_types_created": 0,
        "merch_items_created": 0,
        "decoration_methods_created": 0,
        "brand_suggestions_created": 0,
    }

    decoration_cache: Dict[str, DecorationMethod] = {}

    with transaction.atomic():
        for work_type_payload in definition:
            work_type_obj, work_type_created = WorkType.objects.get_or_create(
                name=work_type_payload["work_type"],
                defaults={
                    "category": _normalize_work_type_category(
                        work_type_payload["work_type"]
                    ),
                    "description": work_type_payload.get(
                        "description", work_type_payload["work_type"]
                    ),
                },
            )
            stats["work_types_created"] += int(work_type_created)

            _ensure_fields(
                work_type_obj,
                category=_normalize_work_type_category(work_type_payload["work_type"]),
                description=work_type_payload.get(
                    "description", work_type_payload["work_type"]
                ),
            )

            for category_payload, merch_payload in _iter_merch_payloads(
                work_type_payload
            ):
                merch_item, merch_created = MerchItem.objects.get_or_create(
                    name=merch_payload["name"],
                    work_type=work_type_obj,
                    defaults={
                        "sizing_notes": _get_sizing_notes(
                            category_payload, merch_payload
                        )
                    },
                )
                stats["merch_items_created"] += int(merch_created)

                _ensure_fields(
                    merch_item,
                    sizing_notes=_get_sizing_notes(category_payload, merch_payload),
                )

                decoration_names = _get_decoration_names(
                    category_payload, merch_payload
                )
                decoration_objs = []
                for method_name in decoration_names:
                    if not method_name:
                        continue
                    method = decoration_cache.get(method_name)
                    if method is None:
                        method, created = DecorationMethod.objects.get_or_create(
                            name=method_name,
                            defaults={"description": method_name, "best_for": ""},
                        )
                        decoration_cache[method_name] = method
                        stats["decoration_methods_created"] += int(created)
                    decoration_objs.append(method)

                if decoration_objs:
                    merch_item.decoration_methods.set(decoration_objs)
                else:
                    merch_item.decoration_methods.clear()

                for brand_payload in merch_payload.get("brands", []):
                    brand_name = brand_payload.get("name", "").strip()
                    if not brand_name:
                        continue
                    brand_obj, brand_created = (
                        MerchItemBrandSuggestion.objects.get_or_create(
                            merch_item=merch_item,
                            name=brand_name,
                            defaults={"url": brand_payload.get("url", "")},
                        )
                    )
                    stats["brand_suggestions_created"] += int(brand_created)
                    url = brand_payload.get("url", "")
                    if url and brand_obj.url != url:
                        brand_obj.url = url
                        brand_obj.save(update_fields=["url"])

    return stats


def _normalize_work_type_category(work_type_name: str) -> str:
    normalized = work_type_name.strip().lower()
    for choice in WorkType.Category:
        if normalized in (choice.label.lower(), choice.value):
            return choice.value
    raise CommandError(f"Unknown work type category for '{work_type_name}'.")


def _iter_merch_payloads(
    work_type_payload: dict[str, Any],
) -> Iterator[Tuple[dict[str, Any], dict[str, Any]]]:
    for category in work_type_payload.get("merch_categories", []):
        merch_types = category.get("merch_types")
        if merch_types:
            for merch_type in merch_types:
                yield category, merch_type
        else:
            yield category, category


def _get_decoration_names(
    category_payload: dict[str, Any],
    merch_payload: dict[str, Any],
) -> list[str]:
    if "decoration_methods" in merch_payload:
        return merch_payload.get("decoration_methods", []) or []
    return category_payload.get("decoration_methods", []) or []


def _get_sizing_notes(
    category_payload: dict[str, Any],
    merch_payload: dict[str, Any],
) -> str:
    return (
        merch_payload.get("size_placeholder")
        or category_payload.get("size_placeholder")
        or ""
    )


def _ensure_fields(instance, **fields):
    dirty_fields = []
    for name, value in fields.items():
        if getattr(instance, name) != value:
            setattr(instance, name, value)
            dirty_fields.append(name)
    if dirty_fields:
        instance.save(update_fields=dirty_fields)


class Command(BaseCommand):
    help = "Create WorkType, MerchItem, DecorationMethod, and brand suggestion records from the default catalog definition."

    def handle(self, *args, **options):
        stats = seed_catalog_from_definition()
        self.stdout.write(
            self.style.SUCCESS(
                "Catalog seed complete: "
                f"{stats['work_types_created']} work types, "
                f"{stats['merch_items_created']} merch items, "
                f"{stats['decoration_methods_created']} decoration methods, "
                f"{stats['brand_suggestions_created']} brand suggestions"
            )
        )

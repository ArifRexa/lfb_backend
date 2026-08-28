"""
Import S&S Activewear products and variants from a JSON catalog.

USAGE:
    python manage.py import_ss_products ss_products.json
    python manage.py import_ss_products ss_products.json --dry-run

Existing SKUs are skipped; missing SKUs are imported under S&S Activewear.
"""

import json
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from inventory.models import Product
from purchase_order.models import Vendor


class Command(BaseCommand):
    help = "Import S&S Activewear products and variants from a JSON catalog."

    def add_arguments(self, parser):
        parser.add_argument(
            "json_file",
            nargs="?",
            default="ss_products.json",
            help="Path to the S&S Activewear JSON catalog.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Preview what would be imported without saving",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        json_file = options["json_file"]
        dry_run = options["dry_run"]

        try:
            with open(json_file, encoding="utf-8") as catalog_file:
                rows = json.load(catalog_file)
        except FileNotFoundError:
            raise CommandError(f"JSON file not found: {json_file}")
        except json.JSONDecodeError as error:
            raise CommandError(f"Invalid JSON in {json_file}: {error}")

        if not isinstance(rows, list):
            raise CommandError("The JSON catalog must contain an array of products.")

        if not rows:
            raise CommandError("JSON file is empty")

        vendor, _ = Vendor.objects.get_or_create(
            name="S&S Activewear",
            defaults={"integration_code": "ssactivewear"},
        )

        self.stdout.write(f"Importing catalog for vendor: {vendor.name}")

        existing_skus = set(
            Product.objects.exclude(sku="").values_list("sku", flat=True)
        )
        parent_cache = {}
        stats = {"products": 0, "created": 0, "skipped": 0, "errors": 0}

        for i, row in enumerate(rows, 1):
            try:
                if not isinstance(row, dict):
                    stats["errors"] += 1
                    continue

                sku = str(row.get("sku") or "").strip()
                style_id = str(row.get("styleID") or "").strip()
                style_name = str(row.get("styleName") or "").strip()
                if not sku or not style_id or not style_name:
                    self.stderr.write(f"Row {i}: missing sku/style data, skipping")
                    stats["errors"] += 1
                    continue

                if sku in existing_skus:
                    stats["skipped"] += 1
                    continue

                parent_key = (style_id, str(row.get("brandName") or "").strip())
                if parent_key not in parent_cache:
                    parent = Product.objects.filter(
                        parent__isnull=True,
                        supplier=vendor,
                        additional_info__ss_style_id=style_id,
                    ).first()
                    if parent is None:
                        parent = Product(
                            name=style_name,
                            display_name=style_name,
                            supplier=vendor,
                            brand=str(row.get("brandName") or "").strip(),
                            category=str(row.get("baseCategoryID") or "").strip(),
                            additional_info={"ss_style_id": style_id},
                        )
                        if not dry_run:
                            parent.save()
                        stats["products"] += 1
                    parent_cache[parent_key] = parent

                parent = parent_cache[parent_key]

                unit_cost = self._decimal(row.get("casePrice"))
                unit_price = self._decimal(row.get("customerPrice"))
                unit_weight = self._decimal(row.get("unitWeight"))
                if unit_weight is not None:
                    unit_weight = round(unit_weight, 3)

                if not dry_run:
                    Product.objects.create(
                        name=str(row.get("sizeName") or sku).strip(),
                        display_name=" / ".join(
                            value
                            for value in (
                                str(row.get("colorName") or "").strip(),
                                str(row.get("sizeName") or "").strip(),
                            )
                            if value
                        ),
                        parent=parent,
                        supplier=vendor,
                        sku=sku,
                        color=str(row.get("colorName") or "").strip(),
                        colors=[str(row["colorName"]).strip()]
                        if row.get("colorName")
                        else [],
                        unit_cost=unit_cost,
                        unit_price=unit_price,
                        unit_weight=unit_weight,
                        category=str(row.get("baseCategoryID") or "").strip(),
                        brand=str(row.get("brandName") or "").strip(),
                        additional_info={
                            "ss_style_id": style_id,
                            "gtin": row.get("gtin") or "",
                            "color_code": row.get("colorCode") or "",
                            "size_code": row.get("sizeCode") or "",
                            "case_qty": row.get("caseQty") or 0,
                            "country_of_origin": row.get("countryOfOrigin") or "",
                        },
                    )

                existing_skus.add(sku)
                stats["created"] += 1

            except (InvalidOperation, Exception) as error:
                self.stderr.write(f"Row {i}: Error - {error}")
                stats["errors"] += 1

        prefix = "[DRY RUN] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"\n{prefix}Import complete for {vendor.name}:\n"
                f"  Products: {stats['products']}\n"
                f"  Created:  {stats['created']}\n"
                f"  Skipped:  {stats['skipped']}\n"
                f"  Errors:   {stats['errors']}"
            )
        )

        if dry_run:
            transaction.set_rollback(True)

    @staticmethod
    def _decimal(value):
        if value in (None, ""):
            return None
        return Decimal(str(value))

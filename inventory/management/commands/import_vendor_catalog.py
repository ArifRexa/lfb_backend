"""
Management command: Import vendor product catalog from CSV.

USAGE:
    python manage.py import_vendor_catalog <vendor_id> <csv_file> [--update-existing] [--dry-run]

CSV FORMAT (minimum required columns):
    sku, name, color, size, unit_cost, category

OPTIONAL COLUMNS:
    brand, unit_price (baseline/retail price), alert_on_quantity

This handles vendors that don't have API integrations (Bluff City, ThinkThreads).
S&S has API integration already (purchase_order.integrations.s_and_s_activewear).

For vendors with CSV catalogs, this command:
1. Reads the CSV
2. Creates/updates Product records (parent + variant hierarchy)
3. Links products to the Vendor
4. Sets unit_cost (vendor price) and unit_price (baseline/retail)

ADD TO: inventory/management/commands/import_vendor_catalog.py
"""

import csv
import logging
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from inventory.models import Product
from purchase_order.models import Vendor
from user.models import ClientUser

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Import vendor product catalog from CSV file"

    def add_arguments(self, parser):
        parser.add_argument("vendor_id", type=int, help="Vendor ID to link products to")
        parser.add_argument("csv_file", type=str, help="Path to CSV file")
        parser.add_argument(
            "--update-existing",
            action="store_true",
            default=False,
            help="Update existing products (matched by SKU + vendor)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Preview what would be imported without saving",
        )
        parser.add_argument(
            "--client-id",
            type=int,
            default=None,
            help="Optional: link products to a specific client",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        vendor_id = options["vendor_id"]
        csv_file = options["csv_file"]
        update_existing = options["update_existing"]
        dry_run = options["dry_run"]
        client_id = options.get("client_id")

        # Validate vendor
        try:
            vendor = Vendor.objects.get(pk=vendor_id)
        except Vendor.DoesNotExist:
            raise CommandError(f"Vendor with ID {vendor_id} not found")

        client = None
        if client_id:
            try:
                client = ClientUser.objects.get(pk=client_id)
            except ClientUser.DoesNotExist:
                raise CommandError(f"Client with ID {client_id} not found")

        self.stdout.write(f"Importing catalog for vendor: {vendor.name}")

        # Read CSV
        try:
            with open(csv_file, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
        except FileNotFoundError:
            raise CommandError(f"CSV file not found: {csv_file}")

        if not rows:
            raise CommandError("CSV file is empty")

        # Validate required columns
        required = {"sku", "name", "unit_cost"}
        headers = set(rows[0].keys())
        missing = required - headers
        if missing:
            raise CommandError(f"Missing required CSV columns: {missing}")

        # Group by parent product name (rows with same base name are variants)
        # Convention: "name" column contains the variant name (e.g. "S", "M", "L")
        # "parent_name" or "style" column contains the parent product name
        # If no parent_name column, group by brand+category or treat each as standalone
        parent_col = None
        for candidate in ["parent_name", "style", "style_name", "product_name"]:
            if candidate in headers:
                parent_col = candidate
                break

        stats = {"created": 0, "updated": 0, "skipped": 0, "errors": 0}
        parent_cache = {}

        for i, row in enumerate(rows, 1):
            try:
                sku = row["sku"].strip()
                name = row["name"].strip()
                unit_cost = row["unit_cost"].strip()

                if not sku or not name or not unit_cost:
                    self.stderr.write(f"Row {i}: Missing required data, skipping")
                    stats["skipped"] += 1
                    continue

                unit_cost = float(unit_cost.replace("$", "").replace(",", ""))

                # Optional fields
                color = row.get("color", "").strip()
                size = row.get("size", "").strip()
                category = row.get("category", "apparel").strip()
                brand = row.get("brand", "").strip()
                unit_price = row.get("unit_price", "").strip()
                alert_qty = row.get("alert_on_quantity", "").strip()

                unit_price = (
                    float(unit_price.replace("$", "").replace(",", ""))
                    if unit_price
                    else None
                )
                alert_qty = int(alert_qty) if alert_qty else None

                # Determine parent product name
                parent_name = (
                    row.get(parent_col, "").strip() if parent_col else name
                )
                if not parent_name:
                    parent_name = name

                # Get or create parent product
                if parent_name not in parent_cache:
                    parent, _ = Product.objects.get_or_create(
                        name=parent_name,
                        parent=None,
                        supplier=vendor,
                        defaults={
                            "category": category,
                            "brand": brand,
                            "client": client,
                        },
                    )
                    parent_cache[parent_name] = parent

                parent_product = parent_cache[parent_name]

                # Check for existing variant
                existing = Product.objects.filter(
                    sku=sku, supplier=vendor, parent=parent_product
                ).first()

                if existing:
                    if update_existing:
                        existing.unit_cost = unit_cost
                        if unit_price:
                            existing.unit_price = unit_price
                        if alert_qty:
                            existing.alert_on_quantity = alert_qty
                        existing.colors = [color] if color else existing.colors
                        existing.brand = brand or existing.brand
                        existing.category = category or existing.category
                        if not dry_run:
                            existing.save()
                        stats["updated"] += 1
                    else:
                        stats["skipped"] += 1
                    continue

                # Create variant product
                if not dry_run:
                    Product.objects.create(
                        name=name,
                        parent=parent_product,
                        supplier=vendor,
                        client=client,
                        sku=sku,
                        unit_cost=unit_cost,
                        unit_price=unit_price,
                        category=category,
                        brand=brand,
                        colors=[color] if color else [],
                        alert_on_quantity=alert_qty,
                    )
                stats["created"] += 1

            except Exception as e:
                self.stderr.write(f"Row {i}: Error - {e}")
                stats["errors"] += 1

        prefix = "[DRY RUN] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"\n{prefix}Import complete for {vendor.name}:\n"
                f"  Created: {stats['created']}\n"
                f"  Updated: {stats['updated']}\n"
                f"  Skipped: {stats['skipped']}\n"
                f"  Errors:  {stats['errors']}"
            )
        )

        if dry_run:
            transaction.set_rollback(True)

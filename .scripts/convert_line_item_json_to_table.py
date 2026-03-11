#!/usr/bin/env python3
import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


@dataclass
class Stats:
    invoices_seen: int = 0
    invoices_converted: int = 0
    invoices_skipped_existing: int = 0
    invoices_failed: int = 0
    product_rows_created: int = 0
    vendor_service_rows_created: int = 0
    project_tracking_rows_created: int = 0
    additional_fee_rows_created: int = 0
    warnings: list[str] = field(default_factory=list)


def to_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in {"1", "true", "yes", "on"}:
            return True
        if v in {"0", "false", "no", "off"}:
            return False
    return default


def to_int(value: Any, default: int = 0, min_value: int | None = None) -> int:
    try:
        if value is None or value == "":
            num = default
        else:
            num = int(float(value))
    except (TypeError, ValueError):
        num = default
    if min_value is not None and num < min_value:
        return min_value
    return num


def to_float(value: Any, default: float = 0.0, min_value: float | None = None) -> float:
    try:
        if value is None or value == "":
            num = default
        else:
            num = float(value)
    except (TypeError, ValueError):
        num = default
    if min_value is not None and num < min_value:
        return min_value
    return num


def to_decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    try:
        if value is None or value == "":
            return default
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


def parse_line_items(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}

    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Handles CSV-like escaped JSON values e.g. {""products"": ...}
            try:
                data = json.loads(text.replace('""', '"'))
            except json.JSONDecodeError:
                return {}

    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            return {}

    if isinstance(data, list):
        return {"products": data}
    if isinstance(data, dict):
        return data
    return {}


def get_list(data: dict[str, Any], *keys: str) -> list[dict[str, Any]]:
    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def get_existing_checker(model):
    cache: dict[int, bool] = {}

    def exists(pk: int | None) -> bool:
        if not pk:
            return False
        if pk in cache:
            return cache[pk]
        found = model.objects.filter(pk=pk).exists()
        cache[pk] = found
        return found

    return exists


def convert_invoice(invoice, models: dict[str, Any], overwrite: bool, dry_run: bool, stats: Stats) -> None:
    has_existing_rows = any(
        [
            invoice.product_lines.exists(),
            invoice.vendor_service_lines.exists(),
            invoice.project_tracker_lines.exists(),
            invoice.additional_fee_lines.exists(),
        ]
    )
    if has_existing_rows and not overwrite:
        stats.invoices_skipped_existing += 1
        return

    payload = parse_line_items(invoice.line_items)
    products = get_list(payload, "products", "product")
    vendor_services = get_list(payload, "vendor_services", "vendor_service")
    project_trackings = get_list(payload, "project_trackings", "project_tracking")
    additional_services = get_list(
        payload, "additional_services", "additional_service", "additional_fees"
    )

    if dry_run:
        stats.invoices_converted += 1
        stats.product_rows_created += len(products)
        stats.vendor_service_rows_created += len(vendor_services)
        stats.project_tracking_rows_created += len(project_trackings)
        stats.additional_fee_rows_created += len(additional_services)
        return

    product_exists = get_existing_checker(models["Product"])
    vendor_service_exists = get_existing_checker(models["VendorService"])
    project_exists = get_existing_checker(models["Project"])
    order_item_exists = get_existing_checker(models["ClientOrderItem"])
    order_vendor_service_exists = get_existing_checker(models["OrderVendorService"])
    project_additional_fee_exists = get_existing_checker(models["ProjectAdditionalFee"])

    with models["transaction"].atomic():
        if overwrite and has_existing_rows:
            invoice.product_lines.all().delete()
            invoice.vendor_service_lines.all().delete()
            invoice.project_tracker_lines.all().delete()
            invoice.additional_fee_lines.all().delete()

        for row in products:
            product_id = to_int(row.get("variant_id")) or to_int(row.get("product_id"))
            if not product_exists(product_id):
                stats.warnings.append(
                    f"Invoice #{invoice.id}: skipped product row, product id not found ({product_id})"
                )
                continue

            ref_co_item_id = (
                to_int(row.get("ref_co_item"))
                or to_int(row.get("order_item_id"))
                or to_int(row.get("co_item_id"))
            )
            if not ref_co_item_id and isinstance(row.get("po_item_ids"), list):
                ref_co_item_id = to_int((row.get("po_item_ids") or [None])[0])
            if not order_item_exists(ref_co_item_id):
                ref_co_item_id = None

            models["InvoiceProductLineItem"].objects.create(
                invoice=invoice,
                product_id=product_id,
                description=(row.get("description") or row.get("note") or ""),
                is_taxable=to_bool(row.get("is_taxable"), default=False),
                quantity=to_int(row.get("quantity"), default=1, min_value=1),
                unit_price=to_decimal(
                    row.get("unit_price", row.get("rate", row.get("amount", 0)))
                ),
                ref_co_item_id=ref_co_item_id,
            )
            stats.product_rows_created += 1

        for row in vendor_services:
            vendor_service_id = (
                to_int(row.get("vendor_service_id"))
                or to_int(row.get("service_id"))
                or to_int(row.get("id"))
            )
            if not vendor_service_exists(vendor_service_id):
                stats.warnings.append(
                    f"Invoice #{invoice.id}: skipped vendor service row, service id not found ({vendor_service_id})"
                )
                continue

            quantity = to_int(row.get("quantity"), default=1, min_value=1)
            rate = to_decimal(row.get("rate", row.get("unit_price")))
            amount = to_decimal(row.get("amount"))
            if rate == Decimal("0") and quantity:
                rate = amount / Decimal(quantity) if amount else Decimal("0")
            if amount == Decimal("0"):
                amount = rate * Decimal(quantity)

            ref_po_vendor_service_id = (
                to_int(row.get("ref_po_vendor_service"))
                or to_int(row.get("order_service_id"))
            )
            if not order_vendor_service_exists(ref_po_vendor_service_id):
                ref_po_vendor_service_id = None

            models["InvoiceVendorServiceLine"].objects.create(
                invoice=invoice,
                vendor_service_id=vendor_service_id,
                description=(row.get("description") or row.get("note") or ""),
                rate=rate,
                quantity=quantity,
                amount=amount,
                is_taxable=to_bool(row.get("is_taxable"), default=False),
                ref_po_vendor_service_id=ref_po_vendor_service_id,
            )
            stats.vendor_service_rows_created += 1

        for row in project_trackings:
            project_id = to_int(row.get("project")) or to_int(row.get("project_id"))
            if not project_exists(project_id):
                stats.warnings.append(
                    f"Invoice #{invoice.id}: skipped project tracking row, project id not found ({project_id})"
                )
                continue

            models["ProjectTimeTrackerLine"].objects.create(
                invoice=invoice,
                project_id=project_id,
                elapsed_hour=to_float(row.get("elapsed_hour"), default=0.0, min_value=0.0),
                hourly_rate=to_decimal(row.get("hourly_rate", row.get("rate", 0))),
                is_taxable=to_bool(row.get("is_taxable"), default=False),
            )
            stats.project_tracking_rows_created += 1

        for row in additional_services:
            ref_project_additional_service_id = (
                to_int(row.get("ref_project_additional_service"))
                or to_int(row.get("project_additional_service_id"))
            )
            if not project_additional_fee_exists(ref_project_additional_service_id):
                ref_project_additional_service_id = None

            models["InvoiceAdditionalFeeLine"].objects.create(
                invoice=invoice,
                name=(row.get("name") or row.get("title") or "Additional Fee"),
                description=(row.get("description") or row.get("note") or ""),
                quantity=to_int(row.get("quantity"), default=1, min_value=1),
                unit_price=to_decimal(
                    row.get("unit_price", row.get("rate", row.get("amount", 0)))
                ),
                is_taxable=to_bool(row.get("is_taxable"), default=False),
                ref_project_additional_service_id=ref_project_additional_service_id,
            )
            stats.additional_fee_rows_created += 1

    stats.invoices_converted += 1


def setup_django() -> dict[str, Any]:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")
    import django

    django.setup()

    from django.db import transaction
    from billing.models import (
        Invoice,
        InvoiceAdditionalFeeLine,
        InvoiceProductLineItem,
        InvoiceVendorServiceLine,
        ProjectTimeTrackerLine,
    )
    from client.models import OrderItem as ClientOrderItem
    from inventory.models import Product
    from project.models.project import Project, ProjectAdditionalFee
    from purchase_order.models import OrderVendorService
    from purchase_order.models.vendor import VendorService

    return {
        "transaction": transaction,
        "Invoice": Invoice,
        "InvoiceAdditionalFeeLine": InvoiceAdditionalFeeLine,
        "InvoiceProductLineItem": InvoiceProductLineItem,
        "InvoiceVendorServiceLine": InvoiceVendorServiceLine,
        "ProjectTimeTrackerLine": ProjectTimeTrackerLine,
        "ClientOrderItem": ClientOrderItem,
        "Product": Product,
        "Project": Project,
        "ProjectAdditionalFee": ProjectAdditionalFee,
        "OrderVendorService": OrderVendorService,
        "VendorService": VendorService,
    }


def run(
    models: dict[str, Any], invoice_ids: list[int], dry_run: bool, overwrite: bool, limit: int | None
) -> Stats:
    stats = Stats()

    queryset = models["Invoice"].objects.all().order_by("id")
    if invoice_ids:
        queryset = queryset.filter(id__in=invoice_ids)
    if limit:
        queryset = queryset[:limit]

    for invoice in queryset.iterator(chunk_size=200):
        stats.invoices_seen += 1
        try:
            convert_invoice(
                invoice=invoice,
                models=models,
                overwrite=overwrite,
                dry_run=dry_run,
                stats=stats,
            )
        except Exception as exc:
            stats.invoices_failed += 1
            stats.warnings.append(f"Invoice #{invoice.id}: failed with error: {exc}")

    return stats


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert Bill.line_items JSON into normalized invoice line tables."
    )
    parser.add_argument(
        "--invoice-id",
        dest="invoice_ids",
        action="append",
        type=int,
        default=[],
        help="Invoice ID to convert. Can be used multiple times.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Delete existing normalized line rows before conversion.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and count only. Does not write to database.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum invoices to process.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    models = setup_django()
    stats = run(
        models=models,
        invoice_ids=args.invoice_ids,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
        limit=args.limit,
    )

    print("\nConversion Summary")
    print("------------------")
    print(f"invoices_seen: {stats.invoices_seen}")
    print(f"invoices_converted: {stats.invoices_converted}")
    print(f"invoices_skipped_existing: {stats.invoices_skipped_existing}")
    print(f"invoices_failed: {stats.invoices_failed}")
    print(f"product_rows_created: {stats.product_rows_created}")
    print(f"vendor_service_rows_created: {stats.vendor_service_rows_created}")
    print(f"project_tracking_rows_created: {stats.project_tracking_rows_created}")
    print(f"additional_fee_rows_created: {stats.additional_fee_rows_created}")

    if stats.warnings:
        print("\nWarnings")
        print("--------")
        for warning in stats.warnings[:100]:
            print(f"- {warning}")
        if len(stats.warnings) > 100:
            print(f"... and {len(stats.warnings) - 100} more")

    return 0 if stats.invoices_failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

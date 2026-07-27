from __future__ import annotations

import csv
import io
import re
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4
from zipfile import BadZipFile

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.db.models import Q
from django.utils.text import get_valid_filename
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from client.models import AdditionalStoreInfo, RestockSuggestion
from client.serializers.order import OrderItemSerializer
from client.services.sales_report_email import send_sales_report_restock_emails
from inventory.models import Product
from user.constants import UserRoleChoices
from user.models import User

STORE_MAP = OrderedDict(
    [
        ("1", "Midtown"),
        ("2", "Charlotte"),
        ("3", "Birmingham"),
        ("4", "Melrose"),
        ("5", "Atlanta East"),
        ("6", "Memphis"),
        ("7", "Lower Broad"),
        ("8", "Atlanta West"),
        ("10", "Franklin"),
        ("11", "Austin"),
        ("12", "Dallas"),
        ("13", "Huntsville"),
        ("14", "Austin - Domain"),
        ("15", "Chicago - Wrigleyville"),
        ("16", "East Nashville"),
        ("17", "Plano"),
        ("18", "Auburn")
    ]
)

WEEKLY_SHEET_PATTERN = re.compile(r"^[A-Za-z]+ \d{4} W\d+$")
DATE_SHEET_PATTERN = re.compile(r"^\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{4}$")
ISO_DATE_PATTERN = re.compile(r"(20\d{2})[-_](\d{1,2})[-_](\d{1,2})")
US_DATE_PATTERN = re.compile(r"(\d{1,2})\s*-\s*(\d{1,2})\s*-\s*(20\d{2})")


class SalesReportFormatError(ValueError):
    """Raised when a workbook does not match the expected sales report format."""


def is_weekly_sheet(sheet_name: str) -> bool:
    return bool(WEEKLY_SHEET_PATTERN.match(sheet_name))


def is_date_sheet(sheet_name: str) -> bool:
    return bool(DATE_SHEET_PATTERN.match(sheet_name))


def normalize_week_name(sheet_name: str) -> str:
    return sheet_name.lower().replace(" w", "w")


def find_latest_week_and_date_sheets(
    sheet_names: list[str],
) -> tuple[str | None, str | None]:
    """Mirror the notebook: use the first weekly sheet after Summary and its date sheet."""
    summary_index = next(
        (
            index
            for index, name in enumerate(sheet_names)
            if name.strip().lower() == "summary"
        ),
        -1,
    )

    week_index = next(
        (
            index
            for index, sheet_name in enumerate(
                sheet_names[summary_index + 1 :], start=summary_index + 1
            )
            if is_weekly_sheet(sheet_name)
        ),
        None,
    )
    if week_index is None:
        return None, None

    for sheet_name in sheet_names[week_index + 1 :]:
        if is_date_sheet(sheet_name):
            return sheet_names[week_index], sheet_name
        if is_weekly_sheet(sheet_name):
            break

    return sheet_names[week_index], None


def extract_sales_report(file_object: BinaryIO) -> dict:
    """Extract sales report data from supported XLSX or CSV uploads."""
    file_name = getattr(file_object, "name", "")
    if Path(file_name).suffix.lower() == ".csv":
        return _extract_csv_sales_report(file_object)

    return _extract_xlsx_sales_report(file_object)


def _extract_xlsx_sales_report(file_object: BinaryIO) -> dict:
    """Extract the same week/store/item structure produced by pg.ipynb cell 11."""
    try:
        workbook = load_workbook(file_object, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise SalesReportFormatError(
            "The uploaded file is not a valid Excel workbook."
        ) from exc

    try:
        weekly_sheet_name, date_sheet_name = find_latest_week_and_date_sheets(
            workbook.sheetnames
        )
        if weekly_sheet_name is None or date_sheet_name is None:
            raise SalesReportFormatError(
                "Could not find the first weekly sheet after Summary with a date sheet after it."
            )

        worksheet = workbook[date_sheet_name]
        rows = worksheet.iter_rows(values_only=True)
        headers = list(next(rows, ()))

        store_items = _extract_store_items_from_rows(
            headers,
            rows,
            source_name=f"Sheet '{date_sheet_name}'",
        )
        return _build_extracted_payload(weekly_sheet_name, date_sheet_name, store_items)
    finally:
        workbook.close()


def _extract_csv_sales_report(file_object: BinaryIO) -> dict:
    csv_text = _read_uploaded_text(file_object)
    if not csv_text.strip():
        raise SalesReportFormatError("The uploaded CSV file is empty.")

    delimiter = _detect_csv_delimiter(csv_text)
    try:
        parsed_rows = list(csv.reader(io.StringIO(csv_text), delimiter=delimiter))
    except csv.Error as exc:
        raise SalesReportFormatError(
            "The uploaded file is not a valid CSV file."
        ) from exc

    header_index = next(
        (
            index
            for index, row in enumerate(parsed_rows)
            if any(str(cell).strip() == "ItemName" for cell in row)
        ),
        None,
    )
    if header_index is None:
        raise SalesReportFormatError("The CSV file must contain an ItemName column.")

    headers = parsed_rows[header_index]
    rows = parsed_rows[header_index + 1 :]
    source_name = f"CSV '{Path(getattr(file_object, 'name', 'sales-report.csv')).name}'"
    store_items = _extract_store_items_from_rows(headers, rows, source_name=source_name)
    weekly_sheet_name, date_sheet_name = _csv_report_period(
        getattr(file_object, "name", "")
    )
    return _build_extracted_payload(weekly_sheet_name, date_sheet_name, store_items)


def save_sales_report(uploaded_file) -> dict[str, str]:
    """Persist an uploaded report locally; this storage boundary can later become S3."""
    upload_root = Path(
        getattr(
            settings,
            "SALES_REPORT_UPLOAD_ROOT",
            settings.BASE_DIR / "media" / "sales_reports",
        )
    )
    upload_url = getattr(
        settings,
        "SALES_REPORT_UPLOAD_URL",
        f"{settings.MEDIA_URL.rstrip('/')}/sales_reports/",
    )
    storage = FileSystemStorage(location=upload_root, base_url=upload_url)

    original_name = Path(uploaded_file.name).name
    safe_name = get_valid_filename(original_name) or "sales-report.xlsx"
    stored_name = storage.save(f"{uuid4().hex}_{safe_name}", uploaded_file)

    return {
        "original_name": original_name,
        "stored_name": stored_name,
        "path": f"sales_reports/{stored_name}",
        "url": storage.url(stored_name),
    }


@transaction.atomic
def persist_sales_report(extracted: dict) -> dict:
    """Save every Excel store mapped by a client's Toast identifier."""
    week_data = extracted["data"][0]
    week_key, stores = next(iter(week_data.items()))
    date_sheet = extracted["date_sheet"]

    excel_stores = {
        store_name.strip().casefold(): (store_name, items)
        for store_name, items in stores.items()
    }
    clients_by_store = {}
    for client in User.objects.filter(
        role=UserRoleChoices.CLIENT,
        additional_info__toast_store_identifier__isnull=False,
    ).only("id", "email", "name", "additional_info"):
        additional_info = client.additional_info or {}
        identifier = additional_info.get("toast_store_identifier")
        if not isinstance(identifier, str) or not identifier.strip():
            continue

        normalized_identifier = identifier.strip().casefold()
        if normalized_identifier not in excel_stores:
            continue
        if normalized_identifier in clients_by_store:
            other_client = clients_by_store[normalized_identifier]
            raise SalesReportFormatError(
                "Toast store identifier "
                f"'{identifier.strip()}' is assigned to multiple clients "
                f"({other_client.email} and {client.email})."
            )
        clients_by_store[normalized_identifier] = client

    updated_stores = []
    email_contexts = []
    matched_excel_names = set()
    for normalized_store_name, (excel_store_name, items) in excel_stores.items():
        client = clients_by_store.get(normalized_store_name)
        if client is None:
            continue

        store_info, created = (
            AdditionalStoreInfo.objects.select_for_update().get_or_create(
                client=client,
                defaults={
                    "store_name": excel_store_name,
                    "last_week_sells_info": {},
                },
            )
        )
        history = normalize_sales_history(store_info.last_week_sells_info)
        history[week_key] = {
            "date": date_sheet,
            "items": items,
        }
        store_info.store_name = excel_store_name
        store_info.last_week_sells_info = history
        store_info.save(
            update_fields=["store_name", "last_week_sells_info", "updated_at"]
        )

        restock_suggestion = RestockSuggestion.objects.create(
            client=client,
            items=_build_restock_items(client, items),
        )

        matched_excel_names.add(excel_store_name)
        updated_stores.append(
            {
                "store_id": store_info.id,
                "store_name": excel_store_name,
                "client_id": client.id,
                "client_email": client.email,
                "toast_store_identifier": client.additional_info[
                    "toast_store_identifier"
                ],
                "additional_store_info_created": created,
                "restock_suggestion_id": restock_suggestion.id,
            }
        )
        email_contexts.append(
            {
                "client": client,
                "store_name": excel_store_name,
                "week_key": week_key,
                "items": items,
                "restock_suggestion": restock_suggestion,
            }
        )

    # Auto-send muted: restocks are still created; send via
    # POST /api/v1/client/restock-suggestions/{id}/send-email/ instead.
    # transaction.on_commit(
    #     lambda contexts=email_contexts: send_sales_report_restock_emails(contexts)
    # )

    return {
        "week_key": week_key,
        "date_sheet": date_sheet,
        "updated_records": len(updated_stores),
        "emails_scheduled": len(email_contexts),
        "updated_stores": updated_stores,
        "unmapped_stores": [
            store_name for store_name in stores if store_name not in matched_excel_names
        ],
    }


def _build_restock_items(client: User, items: dict) -> list[dict]:
    products_by_toast_identifier = {}
    products = (
        Product.objects.filter(
            Q(client_id=client.id) | Q(company__users=client.id),
            additional_info__toast_product_identifier__isnull=False,
        )
        .only("id", "name", "additional_info", "minimum_order_quantity")
        .distinct()
    )
    for product in products:
        additional_info = product.additional_info or {}
        toast_identifier = additional_info.get("toast_product_identifier")
        if not isinstance(toast_identifier, str) or not toast_identifier.strip():
            continue
        products_by_toast_identifier[toast_identifier.strip().casefold()] = (
            product,
            toast_identifier.strip(),
        )

    restock_items = []
    for product_name, quantity in items.items():
        product_name = str(product_name).strip()
        match = products_by_toast_identifier.get(product_name.casefold())
        suggested_quantity = (
            OrderItemSerializer.quantity_at_or_above_moq(match[0], quantity)
            if match
            else quantity
        )
        restock_item = {
            "product_name": product_name,
            "product_id": match[0].id if match else None,
            "quantity_sold": quantity,
            "quantity_suggested": suggested_quantity,
            "quantity_accepted": suggested_quantity,
        }
        if match:
            restock_item["toast_product_identifier"] = match[1]
        restock_items.append(restock_item)

    return restock_items


def normalize_sales_history(value) -> dict:
    """Keep keyed history and migrate the notebook's older flat payload shape."""
    if not isinstance(value, dict):
        return {}

    if value.get("week") and isinstance(value.get("items"), dict):
        return {
            value["week"]: {
                "date": value.get("date"),
                "items": value["items"],
            }
        }

    return dict(value)


def _extract_store_items_from_rows(headers, rows, source_name: str) -> OrderedDict:
    normalized_headers = [
        "" if header is None else str(header).strip() for header in headers
    ]

    if "ItemName" not in normalized_headers:
        raise SalesReportFormatError(f"{source_name} must contain an ItemName column.")

    item_name_index = normalized_headers.index("ItemName")
    quantity_columns = {
        store_name: normalized_headers.index(f"{store_id}_Qty")
        for store_id, store_name in STORE_MAP.items()
        if f"{store_id}_Qty" in normalized_headers
    }
    if not quantity_columns:
        raise SalesReportFormatError(
            f"{source_name} does not contain any supported store quantity columns."
        )

    store_items = OrderedDict(
        (store_name, OrderedDict()) for store_name in quantity_columns
    )
    for row in rows:
        item_name = _cell_value(row, item_name_index)
        if item_name is None or str(item_name).strip() == "":
            continue

        for store_name, quantity_index in quantity_columns.items():
            quantity = _normalize_quantity(_cell_value(row, quantity_index))
            if quantity is None or quantity <= 0:
                continue
            store_items[store_name][str(item_name).strip()] = quantity

    return store_items


def _build_extracted_payload(
    weekly_sheet_name: str,
    date_sheet_name: str,
    store_items: OrderedDict,
) -> dict:
    week_key = normalize_week_name(weekly_sheet_name)
    result = OrderedDict(
        [
            (
                week_key,
                OrderedDict(
                    (store_name, items)
                    for store_name, items in store_items.items()
                    if items
                ),
            )
        ]
    )
    return {
        "week_sheet": weekly_sheet_name,
        "date_sheet": date_sheet_name,
        "data": [result],
    }


def _read_uploaded_text(file_object: BinaryIO) -> str:
    try:
        file_object.seek(0)
    except (AttributeError, OSError):
        pass

    content = file_object.read()
    if isinstance(content, str):
        return content

    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue

    raise SalesReportFormatError("The uploaded CSV file could not be decoded.")


def _detect_csv_delimiter(csv_text: str) -> str:
    sample = csv_text[:2048]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;").delimiter
    except csv.Error:
        return "\t" if "\t" in sample.splitlines()[0] else ","


def _csv_report_period(file_name: str) -> tuple[str, str]:
    report_date = _extract_date_from_text(file_name)
    if report_date is None:
        return "CSV Upload", "CSV Upload"

    week_number = ((report_date.day - 1) // 7) + 1
    week_sheet_name = f"{report_date.strftime('%B')} {report_date.year} W{week_number}"
    date_sheet_name = f"{report_date.month} - {report_date.day} - {report_date.year}"
    return week_sheet_name, date_sheet_name


def _extract_date_from_text(text: str) -> date | None:
    iso_match = ISO_DATE_PATTERN.search(text)
    if iso_match:
        year, month, day = map(int, iso_match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None

    us_match = US_DATE_PATTERN.search(text)
    if us_match:
        month, day, year = map(int, us_match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None

    return None


def _cell_value(row: tuple, index: int):
    return row[index] if index < len(row) else None


def _normalize_quantity(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "")
        if value == "":
            return None
        try:
            value = float(value)
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value

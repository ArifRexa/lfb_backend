from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4
from zipfile import BadZipFile

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.text import get_valid_filename
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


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
    ]
)

WEEKLY_SHEET_PATTERN = re.compile(r"^[A-Za-z]+ \d{4} W\d+$")
DATE_SHEET_PATTERN = re.compile(r"^\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{4}$")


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

        if "ItemName" not in headers:
            raise SalesReportFormatError(
                f"Sheet '{date_sheet_name}' must contain an ItemName column."
            )

        item_name_index = headers.index("ItemName")
        quantity_columns = {
            store_name: headers.index(f"{store_id}_Qty")
            for store_id, store_name in STORE_MAP.items()
            if f"{store_id}_Qty" in headers
        }
        if not quantity_columns:
            raise SalesReportFormatError(
                f"Sheet '{date_sheet_name}' does not contain any supported store quantity columns."
            )

        store_items = {store_name: OrderedDict() for store_name in quantity_columns}
        for row in rows:
            item_name = _cell_value(row, item_name_index)
            if item_name is None or str(item_name).strip() == "":
                continue

            for store_name, quantity_index in quantity_columns.items():
                quantity = _normalize_quantity(_cell_value(row, quantity_index))
                if quantity is None or quantity <= 0:
                    continue
                store_items[store_name][str(item_name)] = quantity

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
    finally:
        workbook.close()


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


def _cell_value(row: tuple, index: int):
    return row[index] if index < len(row) else None


def _normalize_quantity(value):
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value

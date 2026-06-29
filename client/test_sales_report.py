import tempfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings
from django.urls import resolve
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook
from rest_framework.test import APIRequestFactory, force_authenticate

from client.services.sales_report_extractor import (
    SalesReportFormatError,
    extract_sales_report,
)


def make_sales_report() -> bytes:
    workbook = Workbook()
    workbook.active.title = "Summary"
    workbook.create_sheet("May 2026 W2")
    daily_sheet = workbook.create_sheet("05-11-2026")
    daily_sheet.append(["ItemName", "1_Qty", "2_Qty", "9_Qty"])
    daily_sheet.append(["Hat", 3.0, 0, 99])
    daily_sheet.append(["Shirt", None, 2, 99])
    daily_sheet.append(["Sticker", -1, "not a number", 99])
    workbook.create_sheet("Apr 2026 W4")
    workbook.create_sheet("04-28-2026")

    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


class SalesReportExtractorTests(SimpleTestCase):
    def test_extracts_notebook_shaped_latest_day_output(self):
        result = extract_sales_report(BytesIO(make_sales_report()))

        self.assertEqual(result["week_sheet"], "May 2026 W2")
        self.assertEqual(result["date_sheet"], "05-11-2026")
        self.assertEqual(
            result["data"],
            [{"may 2026w2": {"Midtown": {"Hat": 3}, "Charlotte": {"Shirt": 2}}}],
        )

    def test_rejects_workbook_without_expected_sheet_structure(self):
        workbook = Workbook()
        output = BytesIO()
        workbook.save(output)
        workbook.close()
        output.seek(0)

        with self.assertRaisesRegex(SalesReportFormatError, "weekly sheet"):
            extract_sales_report(output)

    def test_rejects_invalid_xlsx_content(self):
        with self.assertRaisesRegex(SalesReportFormatError, "valid Excel workbook"):
            extract_sales_report(BytesIO(b"not an Excel file"))

    def test_route_is_mounted_under_client_api(self):
        url = "/api/v1/client/sales-reports/extract/"

        self.assertEqual(
            resolve(url).func.view_class.__name__, "SalesReportExtractView"
        )

    def test_upload_api_saves_file_and_returns_extracted_data(self):
        with tempfile.TemporaryDirectory() as upload_root:
            with override_settings(
                SALES_REPORT_UPLOAD_ROOT=upload_root,
                SALES_REPORT_UPLOAD_URL="/media/sales_reports/",
            ):
                upload = SimpleUploadedFile(
                    "sales report.xlsx",
                    make_sales_report(),
                    content_type=(
                        "application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet"
                    ),
                )
                request = APIRequestFactory().post(
                    "/api/v1/client/sales-reports/extract/",
                    {"file": upload},
                    format="multipart",
                )
                force_authenticate(
                    request,
                    user=SimpleNamespace(is_authenticated=True),
                )

                response = resolve("/api/v1/client/sales-reports/extract/").func(
                    request
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data["date_sheet"], "05-11-2026")
                self.assertTrue(response.data["file"]["url"].startswith("/media/"))
                self.assertTrue(
                    (Path(upload_root) / response.data["file"]["stored_name"]).exists()
                )

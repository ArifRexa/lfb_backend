from rest_framework import status
from rest_framework.test import APITestCase

from billing.models import Invoice
from project.models import Project, Task
from purchase_order.models import Vendor
from purchase_order.models.vendor import VendorService
from user.constants import UserRoleChoices
from user.models import ClientUser, User


class InvoiceCreateAPITests(APITestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staff-invoice@example.com",
            email="staff-invoice@example.com",
            name="Staff User",
            role=UserRoleChoices.ADMIN,
            password="test-pass",
        )
        self.client_user = ClientUser.objects.create_user(
            username="client-invoice@example.com",
            email="client-invoice@example.com",
            name="Invoice Client",
            password="test-pass",
        )
        self.url = "/api/v1/billing/invoices/"
        self.client.force_authenticate(user=self.staff_user)

    def test_create_invoice_with_minimal_payload(self):
        payload = {
            "client": self.client_user.id,
            "subtotal": "100.00",
            "tax_type": "percentage",
            "tax_value": "10.00",
            "tax_total": "10.00",
            "discount_type": "amount",
            "discount_value": "0.00",
            "discount_total": "0.00",
            "total_amount": "110.00",
            "line_items": {"products": []},
        }

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Invoice.objects.count(), 1)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.client_id, self.client_user.id)
        self.assertEqual(str(invoice.total_amount), "110.00")
        self.assertTrue(invoice.code.startswith("INV-"))

    def test_create_invoice_requires_authentication(self):
        self.client.force_authenticate(user=None)
        payload = {
            "client": self.client_user.id,
            "subtotal": "100.00",
            "tax_type": "percentage",
            "tax_value": "10.00",
            "tax_total": "10.00",
            "discount_type": "amount",
            "discount_value": "0.00",
            "discount_total": "0.00",
            "total_amount": "110.00",
            "line_items": {"products": []},
        }

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(response.data["success"])
        self.assertEqual(response.data["type"], "client_error")

    def test_create_invoice_requires_client(self):
        payload = {
            "subtotal": "100.00",
            "tax_type": "percentage",
            "tax_value": "10.00",
            "tax_total": "10.00",
            "discount_type": "amount",
            "discount_value": "0.00",
            "discount_total": "0.00",
            "total_amount": "110.00",
            "line_items": {"products": []},
        }

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(response.data["success"])
        self.assertEqual(response.data["type"], "validation_error")
        self.assertIn("client", str(response.data["field"]))

    def test_create_invoice_with_other_line_items(self):
        project = Project.objects.create(
            client=self.client_user,
            name="Billing Project",
        )
        task = Task.objects.create(
            project=project,
            name="Billable Task",
        )
        vendor = Vendor.objects.create(name="Vendor A")
        vendor_service = VendorService.objects.create(
            vendor=vendor,
            name="Embroidery",
            description="Embroidery service",
        )

        payload = {
            "client": self.client_user.id,
            "subtotal": "300.00",
            "tax_type": "percentage",
            "tax_value": "0.00",
            "tax_total": "0.00",
            "discount_type": "amount",
            "discount_value": "0.00",
            "discount_total": "0.00",
            "total_amount": "300.00",
            "line_items": {"products": [], "services": []},
            "vendor_service_lines": [
                {
                    "vendor_service": vendor_service.id,
                    "description": "Embroidery for front logo",
                    "rate": "50.00",
                    "quantity": 2,
                    "amount": "100.00",
                    "is_taxable": True,
                }
            ],
            "additional_fee_lines": [
                {
                    "name": "Rush Fee",
                    "description": "Priority turnaround",
                    "quantity": 1,
                    "unit_price": "25.00",
                    "is_taxable": False,
                }
            ],
            "project_tracker_lines": [
                {
                    "project": project.id,
                    "elapsed_hour": 3,
                    "hourly_rate": "40.00",
                    "is_taxable": False,
                }
            ],
            "task_lines": [
                {
                    "task": task.id,
                    "description": "Design and prep work",
                    "amount": "55.00",
                    "is_taxable": True,
                }
            ],
        }

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        invoice = Invoice.objects.get(id=response.data["id"])
        self.assertEqual(invoice.vendor_service_lines.count(), 1)
        self.assertEqual(invoice.additional_fee_lines.count(), 1)
        self.assertEqual(invoice.project_tracker_lines.count(), 1)
        self.assertEqual(invoice.task_lines.count(), 1)

"""Tests for the finished-product service chain API."""

import uuid
from decimal import Decimal

from rest_framework import status
from rest_framework.test import APITestCase

import project.serializers  # noqa: F401
from client.models import Company
from inventory.constants import VariantTypeChoices
from inventory.models import FinishedProduct, FinishedProductService, Product
from purchase_order.models import Vendor, VendorService
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _user(role, *, company=None):
    uid = _uid()
    return User.objects.create_user(
        email=f"{role}{uid}@example.com",
        username=f"{role}{uid}",
        name=f"{role} {uid}",
        password="testpass",
        role=role,
        company=company,
    )


def _product(client, *, name=None, company=None):
    return FinishedProduct.objects.create(
        name=name or f"Product {_uid()}",
        client=client,
        company=company,
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
        unit_price=Decimal("10"),
        unit_cost=Decimal("4"),
    )


class FinishedProductServiceApiTests(APITestCase):
    url = "/api/v1/inventory/finished-product-services/"

    def setUp(self):
        self.company = Company.objects.create(name=f"Company {_uid()}")
        self.staff = _user(UserRoleChoices.ADMIN)
        self.client_user = _user(UserRoleChoices.CLIENT, company=self.company)
        self.product = _product(self.client_user, name="Hot Pocket Tee")
        self.vendor = Vendor.objects.create(name=f"Vendor {_uid()}")
        self.print_service = VendorService.objects.create(
            vendor=self.vendor, name="Screen Print"
        )
        self.embroidery = VendorService.objects.create(
            vendor=self.vendor, name="Embroidery"
        )

    def _detail_url(self, pk):
        return f"{self.url}{pk}/"

    def _link(self, product, service, ordering=0):
        return FinishedProductService.objects.create(
            product=product, service=service, ordering=ordering
        )

    def test_staff_creates_link(self):
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {
                "product": self.product.pk,
                "service": self.print_service.pk,
                "ordering": 1,
            },
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["ordering"], 1)
        self.assertEqual(response.data["product"]["id"], self.product.pk)
        self.assertEqual(response.data["service"]["id"], self.print_service.pk)
        link = FinishedProductService.objects.get(pk=response.data["id"])
        self.assertEqual(link.service_id, self.print_service.pk)

    def test_list_for_one_product_comes_back_in_order(self):
        self._link(self.product, self.embroidery, ordering=2)
        self._link(self.product, self.print_service, ordering=1)
        other_product = _product(self.client_user, name="Unrelated Tee")
        self._link(other_product, self.print_service, ordering=1)

        self.client.force_authenticate(user=self.staff)
        response = self.client.get(self.url, {"product": self.product.pk})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.data["results"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row["service"]["id"] for row in rows],
            [self.print_service.pk, self.embroidery.pk],
        )

    def test_staff_updates_and_deletes_link(self):
        link = self._link(self.product, self.print_service, ordering=1)
        self.client.force_authenticate(user=self.staff)

        response = self.client.patch(self._detail_url(link.pk), {"ordering": 5})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        link.refresh_from_db()
        self.assertEqual(link.ordering, 5)

        response = self.client.delete(self._detail_url(link.pk))
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(FinishedProductService.objects.filter(pk=link.pk).exists())

    def test_client_can_read_but_not_write(self):
        link = self._link(self.product, self.print_service, ordering=1)
        self.client.force_authenticate(user=self.client_user)

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row["id"] for row in response.data["results"]], [link.pk]
        )

        response = self.client.post(
            self.url,
            {"product": self.product.pk, "service": self.embroidery.pk},
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        response = self.client.patch(self._detail_url(link.pk), {"ordering": 9})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        response = self.client.delete(self._detail_url(link.pk))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(FinishedProductService.objects.filter(pk=link.pk).exists())

    def test_client_does_not_see_another_clients_rows(self):
        self._link(self.product, self.print_service, ordering=1)
        other_client = _user(UserRoleChoices.CLIENT)
        other_product = _product(other_client, name="Other Client Tee")
        other_link = self._link(other_product, self.embroidery, ordering=1)

        self.client.force_authenticate(user=self.client_user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = [row["id"] for row in response.data["results"]]
        self.assertNotIn(other_link.pk, ids)

        response = self.client.get(self._detail_url(other_link.pk))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_duplicate_pair_is_rejected(self):
        self._link(self.product, self.print_service, ordering=1)
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {
                "product": self.product.pk,
                "service": self.print_service.pk,
                "ordering": 2,
            },
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(FinishedProductService.objects.count(), 1)

    def test_non_finished_product_is_rejected(self):
        blank = Product.objects.create(
            name=f"Blank {_uid()}",
            client=self.client_user,
            company=self.company,
            is_active=True,
        )
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {"product": blank.pk, "service": self.print_service.pk, "ordering": 0},
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(FinishedProductService.objects.exists())

"""Tests for the product substitute chain API."""

import uuid
from decimal import Decimal

from rest_framework import status
from rest_framework.test import APITestCase

import project.serializers  # noqa: F401
from client.models import Company, ProductSubstitute
from inventory.constants import VariantTypeChoices
from inventory.models import FinishedProduct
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


class ProductSubstituteApiTests(APITestCase):
    url = "/api/v1/client/product-substitutes/"

    def setUp(self):
        self.company = Company.objects.create(name=f"Company {_uid()}")
        self.staff = _user(UserRoleChoices.ADMIN)
        self.client_user = _user(UserRoleChoices.CLIENT, company=self.company)
        self.product = _product(self.client_user, name="Original Tee")
        self.first_choice = _product(self.client_user, name="First Choice Tee")
        self.second_choice = _product(self.client_user, name="Second Choice Tee")

    def _detail_url(self, pk):
        return f"{self.url}{pk}/"

    def _link(self, product, substitute, ordering=0):
        return ProductSubstitute.objects.create(
            product=product, substitute=substitute, ordering=ordering
        )

    def test_staff_creates_link(self):
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {
                "product": self.product.pk,
                "substitute": self.first_choice.pk,
                "ordering": 1,
            },
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["ordering"], 1)
        self.assertEqual(response.data["product"]["id"], self.product.pk)
        self.assertEqual(response.data["substitute"]["id"], self.first_choice.pk)
        link = ProductSubstitute.objects.get(pk=response.data["id"])
        self.assertEqual(link.substitute_id, self.first_choice.pk)

    def test_list_for_one_product_comes_back_in_chain_order(self):
        self._link(self.product, self.second_choice, ordering=2)
        self._link(self.product, self.first_choice, ordering=1)
        other_product = _product(self.client_user, name="Unrelated Tee")
        self._link(other_product, self.first_choice, ordering=1)

        self.client.force_authenticate(user=self.staff)
        response = self.client.get(self.url, {"product": self.product.pk})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.data["results"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row["substitute"]["id"] for row in rows],
            [self.first_choice.pk, self.second_choice.pk],
        )

    def test_staff_updates_and_deletes_link(self):
        link = self._link(self.product, self.first_choice, ordering=1)
        self.client.force_authenticate(user=self.staff)

        response = self.client.patch(self._detail_url(link.pk), {"ordering": 5})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        link.refresh_from_db()
        self.assertEqual(link.ordering, 5)

        response = self.client.delete(self._detail_url(link.pk))
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(ProductSubstitute.objects.filter(pk=link.pk).exists())

    def test_client_can_read_but_not_write(self):
        link = self._link(self.product, self.first_choice, ordering=1)
        self.client.force_authenticate(user=self.client_user)

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [row["id"] for row in response.data["results"]], [link.pk]
        )

        response = self.client.post(
            self.url,
            {"product": self.product.pk, "substitute": self.second_choice.pk},
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        response = self.client.patch(self._detail_url(link.pk), {"ordering": 9})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        response = self.client.delete(self._detail_url(link.pk))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(ProductSubstitute.objects.filter(pk=link.pk).exists())

    def test_client_does_not_see_another_clients_chain(self):
        self._link(self.product, self.first_choice, ordering=1)
        other_client = _user(UserRoleChoices.CLIENT)
        other_product = _product(other_client, name="Other Client Tee")
        other_link = self._link(
            other_product, _product(other_client, name="Other Sub"), ordering=1
        )

        self.client.force_authenticate(user=self.client_user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = [row["id"] for row in response.data["results"]]
        self.assertNotIn(other_link.pk, ids)

        response = self.client.get(self._detail_url(other_link.pk))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_self_substitute_is_rejected(self):
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {"product": self.product.pk, "substitute": self.product.pk},
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ProductSubstitute.objects.exists())

    def test_duplicate_pair_is_rejected(self):
        self._link(self.product, self.first_choice, ordering=1)
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {
                "product": self.product.pk,
                "substitute": self.first_choice.pk,
                "ordering": 2,
            },
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(ProductSubstitute.objects.count(), 1)

    def test_cross_tenant_substitute_is_rejected(self):
        other_client = _user(UserRoleChoices.CLIENT)
        foreign_product = _product(other_client, name="Foreign Tee")
        self.client.force_authenticate(user=self.staff)

        response = self.client.post(
            self.url,
            {"product": self.product.pk, "substitute": foreign_product.pk},
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ProductSubstitute.objects.exists())

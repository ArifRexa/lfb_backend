"""Tests for the read-only ShopifyLocation API and its sync action."""

import uuid
from unittest.mock import patch

from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from client.models import Company
from inventory.integration.shopify.schemas import (
    ShopifyInventoryLocationData,
    ShopifyLocationRef,
)
from inventory.models import ShopifyLocation
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _user(role, company=None, shopify_store_code=""):
    uid = _uid()
    return User.objects.create_user(
        email=f"{role}{uid}@example.com",
        username=f"{role}{uid}",
        name=f"{role} {uid}",
        password="testpass",
        role=role,
        company=company,
        shopify_store_code=shopify_store_code,
    )


def _company(store_code):
    return Company.objects.create(name=f"Co {_uid()}", shopify_store_code=store_code)


def _shopify_location(company, name, shopify_id=None, *, is_active=True):
    return ShopifyLocation.objects.create(
        company=company,
        shopify_location_id=shopify_id or f"gid://shopify/Location/{_uid()}",
        name=name,
        is_active=is_active,
        last_sync_at=timezone.now(),
    )


class ShopifyLocationViewSetTests(APITestCase):
    url = "/api/v1/inventory/shopify-locations/"

    def setUp(self):
        self.store_a = f"store-a-{_uid()}"
        self.store_b = f"store-b-{_uid()}"
        self.company_a = _company(self.store_a)
        self.company_b = _company(self.store_b)
        self.loc_a1 = _shopify_location(
            self.company_a, "Shop location", "gid://shopify/Location/1001"
        )
        self.loc_a2 = _shopify_location(
            self.company_a, "Warehouse A", "gid://shopify/Location/1002"
        )
        self.loc_b1 = _shopify_location(
            self.company_b, "Warehouse B", "gid://shopify/Location/2001"
        )
        self.staff = _user(UserRoleChoices.ADMIN)
        self.client.force_authenticate(user=self.staff)

    def _ids(self, response):
        return {row["id"] for row in response.data["results"]}

    def test_staff_sees_all(self):
        response = self.client.get(self.url, {"paginate": "false"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            {self.loc_a1.pk, self.loc_a2.pk, self.loc_b1.pk} <= self._ids(response)
        )

    def test_filter_by_company(self):
        response = self.client.get(self.url, {"company": self.company_a.pk})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), {self.loc_a1.pk, self.loc_a2.pk})

    def test_filter_by_name_icontains(self):
        response = self.client.get(self.url, {"name": "warehouse"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), {self.loc_a2.pk, self.loc_b1.pk})

    def test_filter_by_shopify_location_id(self):
        response = self.client.get(
            self.url, {"shopify_location_id": "GID://shopify/Location/2001"}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), {self.loc_b1.pk})

    def test_filter_by_store_code(self):
        response = self.client.get(self.url, {"store_code": self.store_b.upper()})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), {self.loc_b1.pk})

    def test_company_admin_scoped_to_own_company(self):
        company_admin = _user(UserRoleChoices.COMPANY_ADMIN, company=self.company_a)
        self.client.force_authenticate(user=company_admin)

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self._ids(response), {self.loc_a1.pk, self.loc_a2.pk})

        other = self.client.get(f"{self.url}{self.loc_b1.pk}/")
        self.assertEqual(other.status_code, status.HTTP_404_NOT_FOUND)

    def test_create_not_allowed(self):
        response = self.client.post(
            self.url,
            {
                "company": self.company_a.pk,
                "shopify_location_id": "gid://shopify/Location/9999",
                "name": "Nope",
                "last_sync_at": timezone.now().isoformat(),
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertFalse(
            ShopifyLocation.objects.filter(
                shopify_location_id="gid://shopify/Location/9999"
            ).exists()
        )

    def test_write_methods_not_routed(self):
        detail = f"{self.url}{self.loc_a1.pk}/"
        for method in ("patch", "put", "delete"):
            response = getattr(self.client, method)(detail, {}, format="json")
            self.assertEqual(
                response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED, method
            )

    def test_list_excludes_inactive(self):
        inactive = _shopify_location(
            self.company_a,
            "Closed shop",
            "gid://shopify/Location/1099",
            is_active=False,
        )
        response = self.client.get(self.url, {"paginate": "false"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = self._ids(response)
        self.assertIn(self.loc_a1.pk, ids)
        self.assertNotIn(inactive.pk, ids)

        detail = self.client.get(f"{self.url}{inactive.pk}/")
        self.assertEqual(detail.status_code, status.HTTP_404_NOT_FOUND)


class ShopifyLocationSyncActionTests(APITestCase):
    url = "/api/v1/inventory/shopify-locations/sync/"

    def setUp(self):
        self.store_a = f"store-a-{_uid()}"
        self.store_b = f"store-b-{_uid()}"
        self.company_a = _company(self.store_a)
        self.company_b = _company(self.store_b)
        # Pre-existing row that the sync should rename.
        self.existing = _shopify_location(
            self.company_a, "Old name", "gid://shopify/Location/1001"
        )
        self.remote = ShopifyInventoryLocationData(
            locations=[
                ShopifyLocationRef(id="gid://shopify/Location/1001", name="Renamed"),
                ShopifyLocationRef(id="gid://shopify/Location/1003", name="New spot"),
            ]
        )

    def _patch_remote(self):
        return patch(
            "inventory.integration.shopify.services.list_shopify_locations",
            return_value=self.remote,
        )

    def test_staff_sync_upserts_and_returns_store_rows(self):
        self.client.force_authenticate(user=_user(UserRoleChoices.ADMIN))
        with self._patch_remote() as remote:
            response = self.client.post(
                self.url, {"store_code": self.store_a.upper()}, format="json"
            )
        remote.assert_called_once_with(self.store_a)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payload = (
            response.data["results"]
            if isinstance(response.data, dict)
            else response.data
        )
        rows = {row["shopify_location_id"]: row for row in payload}
        self.assertEqual(
            set(rows), {"gid://shopify/Location/1001", "gid://shopify/Location/1003"}
        )
        self.assertEqual(rows["gid://shopify/Location/1001"]["name"], "Renamed")
        self.assertTrue(all(r["company"] == self.company_a.pk for r in rows.values()))
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.name, "Renamed")

    def test_sync_persists_inactive_and_omits_from_payload(self):
        self.client.force_authenticate(user=_user(UserRoleChoices.ADMIN))
        self.remote = ShopifyInventoryLocationData(
            locations=[
                ShopifyLocationRef(id="gid://shopify/Location/1001", name="Renamed"),
                ShopifyLocationRef(
                    id="gid://shopify/Location/1004",
                    name="Closed",
                    is_active=False,
                ),
            ]
        )
        with self._patch_remote():
            response = self.client.post(
                self.url, {"company": self.company_a.pk}, format="json"
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.data["results"] if isinstance(response.data, dict) else response.data
        returned_ids = {row["shopify_location_id"] for row in rows}
        self.assertIn("gid://shopify/Location/1001", returned_ids)
        self.assertNotIn("gid://shopify/Location/1004", returned_ids)

        closed = ShopifyLocation.objects.get(
            shopify_location_id="gid://shopify/Location/1004"
        )
        self.assertFalse(closed.is_active)
        self.assertEqual(closed.name, "Closed")
        self.existing.refresh_from_db()
        self.assertTrue(self.existing.is_active)

    def test_client_role_store_code_is_pinned_to_own_company(self):
        company_admin = _user(UserRoleChoices.COMPANY_ADMIN, company=self.company_a)
        self.client.force_authenticate(user=company_admin)
        with self._patch_remote() as remote:
            response = self.client.post(
                self.url, {"store_code": self.store_b}, format="json"
            )
        remote.assert_called_once_with(self.store_a)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(
            ShopifyLocation.objects.filter(company=self.company_b).exists()
        )

    def test_missing_store_code_is_rejected(self):
        self.client.force_authenticate(user=_user(UserRoleChoices.ADMIN))
        with self._patch_remote() as remote:
            response = self.client.post(self.url, {}, format="json")
        remote.assert_not_called()
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unknown_store_code_is_rejected(self):
        self.client.force_authenticate(user=_user(UserRoleChoices.ADMIN))
        with self._patch_remote():
            response = self.client.post(
                self.url, {"store_code": f"unknown-{_uid()}"}, format="json"
            )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

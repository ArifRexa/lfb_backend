import logging
import os

from app.utils.views import BaseModelViewSet
from inventory.models import Product
from inventory.serializers import ProductSerializer
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from inventory.integration.shopify import (
    fetch_product_for_inventory_item,
    sync_product_with_variants,
)

logger = logging.getLogger(__name__)


class ProductViewSet(BaseModelViewSet):
    queryset = Product.objects.filter(parent__isnull=True).prefetch_related("variants")
    serializer_class = ProductSerializer


class ShopifyInventoryWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        payload = request.data or {}
        inventory_item_id = payload.get("inventory_item_id")
        store_domain = request.headers.get("X-Shopify-Shop-Domain", "")
        store_code = store_domain.split(".")[0] if store_domain else ""

        if not inventory_item_id or not store_code:
            logger.warning("Missing inventory_item_id or store_code in Shopify webhook.")
            return Response(
                {"detail": "Missing inventory_item_id or store_code"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        access_token = self._resolve_access_token(store_code)
        if not access_token:
            logger.error("Missing access token for Shopify store %s", store_code)
            return Response(
                {"detail": "Missing access token"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        try:
            shopify_product = fetch_product_for_inventory_item(
                store_code,
                access_token,
                inventory_item_id,
            )
            parent, variants = sync_product_with_variants(shopify_product, store_code)
            return Response(
                {
                    "status": "ok",
                    "product_id": parent.id if parent else None,
                    "variants_updated": [v.id for v in variants],
                }
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to process Shopify inventory webhook: %s", exc)
            return Response(
                {"detail": "Error processing webhook"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @staticmethod
    def _resolve_access_token(store_code: str) -> str | None:
        env_key = f"SHOPIFY_ACCESS_TOKEN_{store_code.replace('-', '_').upper()}"
        return os.getenv(env_key) or os.getenv("SHOPIFY_ACCESS_TOKEN")

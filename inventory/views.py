import logging

from django.contrib.postgres.aggregates import JSONBAgg
from django.core.cache import cache
from django.db import transaction
from django.db.models import Case, F, IntegerField, Prefetch, Q, Sum, Value, When
from django.db.models.aggregates import Count
from django.db.models.functions import Coalesce, JSONObject
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import decorators, parsers, response, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from urllib3 import util

from app.utils.filters import client_company_audience_lookups
from app.utils.pagination import (
    ProductVariantCursorPagination,
    StandardCursorPagination,
    StandardPagination,
)
from app.utils.views import BaseModelViewSet, ExportMixin
from inventory.constants import (
    shirt_size_order_case,
    shirt_size_order_whens,
    shirt_size_stripped_name,
)
from inventory.filters import (
    FinishedProductFilterSet,
    FinishedProductServiceFilterSet,
    InventoryLocationFilterSet,
    InventoryReservationFilterSet,
    ProductFilterSet,
    ProductVariantFilterSet,
    ShopifyLocationFilterSet,
)
from inventory.integration.shopify import (
    fetch_product_for_inventory_item,
    get_access_token,
    list_shopify_locations,
    sync_product_with_variants,
)
from inventory.integration.shopify.services import ShopifyInventoryService
from inventory.models import (
    FinishedProduct,
    FinishedProductService,
    InventoryLocation,
    InventoryReservation,
    Location,
    Product,
    ShopifyLocation,
)
from inventory.permissions import FinishedProductServicePermission
from inventory.serializers import (
    FinishedProductSerializer,
    FinishedProductServiceSerializer,
    IncomingReservationAcceptSerializer,
    InventoryLocationSerializer,
    InventoryReservationSerializer,
    ListFinishedProductSerializer,
    ListProductSerializer,
    LocationSerializer,
    ProductImageUploadSerializer,
    ProductSerializer,
    ProductVariantOrderRowSerializer,
    ProductVariantSerializer,
    ShopifyLocationSerializer,
    ShopifyLocationSyncSerializer,
)
from inventory.services import reservation as reservation_service
from purchase_order.integrations.ssactivewear import (
    get_product_info_from_url as get_sns_product_info_from_url,
)
from user.constants import UserRoleChoices
from user.models import ClientUser

logger = logging.getLogger(__name__)


class ProductViewSet(BaseModelViewSet):
    queryset = (
        Product.objects.with_mismatch_annotations()
        .annotate(count_children=Count("variants", distinct=True))
        .select_related("client")
        .prefetch_related(
            Prefetch(
                "variants",
                queryset=(
                    Product.objects.annotate(size_rank=shirt_size_order_case())
                    .order_by("size_rank", "name", "id")
                    .prefetch_related("inventory_locations")
                ),
            ),
            "inventory_locations",
            "variants__inventory_locations",
        )
    )
    serializer_class = ProductSerializer
    filterset_class = ProductFilterSet
    search_fields = [
        "id",
        "name",
        "display_name",
        "sku",
        "brand",
        "category",
        "color",
        "supplier__name",
        "variants__id",
        "variants__sku",
        "variants__name",
        "variants__color",
        "variants__display_name",
        "variants__variants__name",
        "variants__variants__display_name",
        "variants__variants__sku",
    ]
    action_serializers = {
        "list": ListProductSerializer,
        "list_mini": ListProductSerializer,
        "list_variants": ProductVariantSerializer,
        "upload_image": ProductImageUploadSerializer,
    }
    ordering_fields = [
        "name",
        "brand",
        "category",
        "color",
        "unit_cost",
        "unit_price",
        "created_at",
        "updated_at",
        "total_quantity",
        "reserved_quantity",
        "count_children",
    ]
    ordering_field_map = {
        "total_quantity": "aggregated_total_quantity",
    }
    action_querysets = {
        "list": Product.objects.with_parent_list_annotations()
        .filter(parent__isnull=True)
        .annotate(count_children=F("count_variant"))
        .select_related("client", "supplier"),
    }

    @decorators.action(
        methods=["put"],
        detail=True,
        url_name="upload_image",
        url_path="upload-image",
        parser_classes=[parsers.MultiPartParser],
    )
    def upload_image(self, request, pk):
        product = self.get_object()
        serializer = self.get_serializer(
            data={"image": request.data.get("image")},
            context={**self.get_serializer_context(), "target_product": product},
        )
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        return response.Response(serializer.to_representation(instance))

    @decorators.action(
        methods=["delete"],
        detail=True,
        url_name="delete_image",
        url_path="delete-image",
    )
    def delete_image(self, request, pk):
        product = self.get_object()
        if product.image:
            product.image.delete(save=False)
        product.image = None
        product.save()
        return response.Response(
            {"product": product.id, "image": None},
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="list-mini",
        pagination_class=StandardCursorPagination,
    )
    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="pagination_type",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                description="Pagination type. Use `standard` for page number pagination; default uses cursor pagination.",
            )
        ]
    )
    def list_mini(self, request: Request, *args, **kwargs) -> Response:
        queryset = self.filter_queryset(
            Product.objects.with_parent_list_annotations()
            .filter(parent__isnull=True)
            .select_related("supplier")
        )
        pagination_type = request.query_params.get("pagination_type", "").lower()
        paginator = (
            StandardPagination()
            if pagination_type == "page_number"
            else StandardCursorPagination()
        )
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = self.get_serializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @decorators.action(
        methods=["get", "patch"],
        detail=True,
        url_path="variants",
        pagination_class=ProductVariantCursorPagination,
    )
    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="pagination_type",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                description="Pagination type. Use `standard` for page number pagination; default uses cursor pagination.",
            )
        ]
    )
    @extend_schema(
        methods=["PATCH"],
        request=ProductVariantOrderRowSerializer(many=True),
        responses={200: ProductVariantSerializer(many=True)},
    )
    def list_variants(self, request: Request, pk) -> Response:
        if request.method == "PATCH":
            parent_qs = self.filter_queryset(
                Product.objects.filter(pk=pk, parent__isnull=True)
            )
            if not parent_qs.exists():
                return Response(
                    {"detail": "Parent product not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            row_serializer = ProductVariantOrderRowSerializer(
                data=request.data, many=True
            )
            row_serializer.is_valid(raise_exception=True)
            rows = row_serializer.validated_data
            variant_ids = [row["id"] for row in rows]
            if len(variant_ids) != len(set(variant_ids)):
                return Response(
                    {"detail": "Duplicate variant ids in payload."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            variants = list(
                self.filter_queryset(Product.objects.filter(parent_id=pk))
                .filter(id__in=variant_ids)
                .only("id", "order")
            )
            if len(variants) != len(variant_ids):
                return Response(
                    {"detail": "One or more variants do not belong to this product."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            order_by_id = {row["id"]: row["order"] for row in rows}
            for variant in variants:
                variant.order = order_by_id[variant.id]
            with transaction.atomic():
                Product.objects.bulk_update(variants, ["order"])
            updated = (
                self.filter_queryset(
                    Product.objects.with_mismatch_annotations()
                    .select_related("client")
                    .prefetch_related("inventory_locations")
                )
                .filter(id__in=variant_ids)
                .annotate(size_rank=shirt_size_order_case())
                .order_by("size_rank", "name", "id")
            )
            out = ProductVariantSerializer(updated, many=True)
            return Response(out.data, status=status.HTTP_200_OK)

        queryset = ProductVariantFilterSet(
            data=request.query_params,
            queryset=self.filter_queryset(
                Product.objects.with_mismatch_annotations()
                .select_related("client")
                .prefetch_related("variants", "inventory_locations")
                .annotate(
                    count_children=Count("variants", distinct=True),
                    size_rank=shirt_size_order_case(),
                )
                .filter(parent_id=pk)
                .order_by("size_rank", "color", "id")
            ),
            request=request,
        ).qs
        queryset = queryset.annotate(size_rank=shirt_size_order_case()).order_by(
            "size_rank", "color", "name", "id"
        )
        pagination_type = request.query_params.get("pagination_type", "").lower()
        paginator = (
            StandardPagination()
            if pagination_type == "page_number"
            else ProductVariantCursorPagination()
        )
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = self.get_serializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(cache_page(60 * 60 * 24))
    @decorators.action(methods=["get"], detail=False, url_path="brands")
    def get_brands(self, request, *args, **kwargs):
        search_param = self.request.query_params.get("search", None)
        q = Q()
        if search_param:
            q = Q(brand__icontains=search_param)
        data = (
            Product.objects.exclude(brand="")
            .filter(q)
            .annotate(
                value=F("brand"),
            )
            .values("value")
            .order_by("value")
            .distinct()
        )
        page = self.paginate_queryset(data)
        return self.get_paginated_response(page)

    @method_decorator(cache_page(60 * 60 * 24))
    @decorators.action(methods=["get"], detail=False, url_path="categories")
    def get_categories(self, request, *args, **kwargs):
        search_param = self.request.query_params.get("search", None)
        q = Q()
        if search_param:
            q = Q(category__icontains=search_param)
        data = (
            Product.objects.exclude(category="")
            .filter(q)
            .annotate(
                value=F("category"),
            )
            .values("value")
            .order_by("value")
            .distinct()
        )
        page = self.paginate_queryset(data)
        return self.get_paginated_response(page)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="client",
                description="client id",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            )
        ]
    )
    @decorators.action(methods=["get"], detail=False, url_path="summary")
    def product_summary(self, request, *args, **kwargs):
        client_id = request.query_params.get("client", None)
        data = (
            Product.objects.filter(client_id=client_id)
            .annotate(
                total_sku_qty=Coalesce(
                    Sum("variants__inventory_locations__quantity"),
                    Value(0),
                    output_field=IntegerField(),
                )
            )
            .aggregate(
                count_total=Count("id", filter=Q(parent__isnull=True), distinct=True),
                count_total_sku=Count("variants"),
                total_qty=Sum("variants__inventory_locations__quantity", default=0),
                count_low_qty_sku=Count(
                    "id",
                    filter=Q(total_sku_qty__lt=F("alert_on_quantity")),
                ),
            )
        )
        return response.Response(data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="product_url",
                description="store front product url",
                required=True,
                type=OpenApiTypes.URI,
                location=OpenApiParameter.QUERY,
            )
        ]
    )
    @decorators.action(methods=["get"], detail=False, url_path="load-product-from-url")
    def load_product_data_from_url(self, request, *args, **kwargs):
        url = request.query_params.get("product_url")
        host = util.parse_url(url).host or ""
        data = {}
        if "ssactivewear.com" in host:
            data = get_sns_product_info_from_url(url)
        return response.Response(data)

    @extend_schema(
        request={
            "application/json": {
                "type": "object",
                "properties": {
                    "client": {
                        "type": "integer",
                        "description": "Client user ID",
                    }
                },
                "required": ["client"],
            }
        },
        responses={200: OpenApiTypes.OBJECT},
    )
    @decorators.action(
        methods=["post"], detail=False, url_path="sync-client-shopify-inventory"
    )
    def sync_shopify_inventory(self, request, *args, **kwargs):
        user_id = request.data.get("client")
        client = ClientUser.objects.get(id=user_id)
        try:
            Product.sync_shopify_inventory_for_client(
                client,
                register_webhook=True,
            )
        except Exception as e:
            return response.Response(
                data={"message": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )
        return response.Response(data={"message": "Success"})

    # New addition to inventory app:
    @action(detail=False, methods=["get"])
    def low_stock_report(self, request):
        """
        GET /api/v1/inventory/products/low_stock_report/

        Returns all products currently at or below their alert threshold.
        """
        from inventory.services.reorder import ReorderService

        service = ReorderService()
        alerts = service.check_all_stock_levels()
        return Response(alerts)

    @action(detail=True, methods=["get"])
    def reorder_recommendation(self, request, pk=None):
        """
        GET /api/v1/inventory/products/{id}/reorder_recommendation/

        Returns reorder recommendation for a specific product.
        """
        from inventory.services.reorder import ReorderService

        product = self.get_object()
        service = ReorderService()
        recommendation = service.generate_reorder_recommendation(product)
        return Response(recommendation)

    @action(detail=False, methods=["post"])
    def trigger_stock_check(self, request):
        """
        POST /api/v1/inventory/products/trigger_stock_check/

        Manually trigger a stock level check (creates alerts for low stock).
        Normally runs on schedule via Celery beat.
        """
        from inventory.services.reorder import ReorderService

        service = ReorderService()
        alerts = service.check_all_stock_levels()
        created = service.create_restock_alerts(alerts) if alerts else 0
        return Response(
            {
                "alerts_found": len(alerts),
                "alerts_created": created,
            }
        )

    @action(detail=True, methods=["get"], url_path="colors")
    def get_product_colors(self, request, pk, *args, **kwargs):
        "grouped by color"
        qs = (
            (
                Product.objects.filter(parent_id=pk)
                .values("color")
                .annotate(
                    count_variants=Count("id"),
                    variants=JSONBAgg(
                        JSONObject(
                            id=F("id"),
                            name=F("name"),
                            color=F("color"),
                            image=F("image"),
                            sku=F("sku"),
                            unit_price=F("unit_price"),
                            unit_cost=F("unit_cost"),
                            category=F("category"),
                            brand=F("brand"),
                            minimum_order_quantity=F("minimum_order_quantity"),
                        ),
                        ordering=(shirt_size_order_case(), "name", "id"),
                    ),
                )
            )
            .values("color", "count_variants", "variants")
            .order_by("color")
        )
        return Response(qs)

    @action(detail=True, methods=["get"], url_path="color-list")
    def get_product_color_list(self, request, pk, *args, **kwargs):
        "list of distinct colors"
        qs = (
            Product.objects.filter(parent_id=pk)
            .exclude(color="")
            .order_by("color")
            .values_list("color", flat=True)
            .distinct()
        )
        return Response(list(qs))

    @action(detail=True, methods=["get"], url_path="list-variant-names")
    def get_product_variant_names(self, request, pk, *args, **kwargs):
        "list of distinct variant names"
        qs = (
            Product.objects.filter(parent_id=pk)
            .exclude(name="")
            .order_by("name")
            .values_list("name", flat=True)
            .distinct()
        )
        return Response(list(qs))


# New addition to inventory app FOR STORE REORDER EMAIL GENERATION:
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def generate_store_reorder(request):
    """
    POST /api/v1/inventory/generate-store-reorder/
    {"client_id": 123}

    Generates a structured reorder recommendation for a client store.
    Used for Hattie B's store reorder emails.
    """
    client_id = request.data.get("client_id")
    if not client_id:
        return Response(
            {"error": "client_id is required"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    from inventory.services.reorder import ReorderService
    from user.models import User

    try:
        client_user = User.objects.get(pk=client_id)
    except User.DoesNotExist:
        return Response(
            {"error": f"Client {client_id} not found"},
            status=status.HTTP_404_NOT_FOUND,
        )

    service = ReorderService()
    email_data = service.generate_store_reorder_email(client_user)
    return Response(email_data)


class InventoryLocationViewSet(BaseModelViewSet):
    serializer_class = InventoryLocationSerializer
    queryset = InventoryLocation.objects.all()
    filterset_class = InventoryLocationFilterSet
    action_serializers = {
        "lfb_locations": LocationSerializer,
    }

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="search",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            )
        ]
    )
    @decorators.action(
        methods=["get", "post", "patch", "delete"],
        detail=False,
        url_path="lfb-locations",
    )
    def lfb_locations(self, request, *args, **kwargs):
        if request.method == "POST":
            return super().create(request, *args, **kwargs)
        elif request.method == "PATCH":
            return super().partial_update(request, *args, **kwargs)
        elif request.method == "DELETE":
            return super().destroy(request, *args, **kwargs)
        queryset = Location.objects.all()
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="product",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Product id to put away.",
            ),
            OpenApiParameter(
                name="quantity",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Number of units to store.",
            ),
            OpenApiParameter(
                name="limit",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Max number of suggestions to return (default 5).",
            ),
        ],
        responses={200: OpenApiTypes.OBJECT},
        description=(
            "Suggest warehouse locations for storing received stock, ranked by "
            "consolidation, dimensional fit, and best-fit remaining capacity."
        ),
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="putaway-suggestions",
    )
    def putaway_suggestions(self, request, *args, **kwargs):
        from inventory.services.putaway import suggest_putaway_locations

        product_id = request.query_params.get("product")
        quantity = request.query_params.get("quantity")
        if not product_id or not quantity:
            return Response(
                {"detail": "product and quantity query params are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            quantity = int(quantity)
        except ValueError:
            return Response(
                {"detail": "quantity must be an integer"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if quantity <= 0:
            return Response(
                {"detail": "quantity must be positive"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        product = (
            Product.objects.filter(pk=product_id)
            .select_related("parent", "parent__parent")
            .first()
        )
        if product is None:
            return Response(
                {"detail": "Product not found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        limit = request.query_params.get("limit")
        payload = suggest_putaway_locations(
            product=product,
            quantity=quantity,
            limit=int(limit) if limit and limit.isdigit() else 5,
        )
        return Response(payload)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="store_code",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                description="Shopify store subdomain; falls back to the authenticated user's store_code if omitted.",
            )
        ],
        responses={200: OpenApiTypes.OBJECT},
        description="List Shopify locations for a store (cached).",
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="shopify-locations",
    )
    def get_shopify_locations(self, request, *args, **kwargs):
        store_code = (
            request.query_params.get("store_code")
            or getattr(getattr(request, "user", None), "shopify_store_code", "")
        ).strip()
        if not store_code:
            return Response(
                {"detail": "store_code is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cache_key = f"shopify_locations:{store_code.lower()}"
        cached_locations = cache.get(cache_key)
        if cached_locations is not None:
            return Response(cached_locations)

        locations = [
            location.model_dump(by_alias=True)
            for location in list_shopify_locations(store_code=store_code)
        ]
        cache.set(cache_key, locations, timeout=300)
        return Response(locations)


class InventoryReservationViewSet(BaseModelViewSet):
    """Ledger of location-level holds (restock / CO) and PO incoming.

    Rows are created and closed by the reservation service as suggestions,
    customer orders, and purchase orders move through their lifecycles.
    POST is limited to accept/reject of active incoming (PO) rows.
    """

    serializer_class = InventoryReservationSerializer
    queryset = InventoryReservation.objects.select_related(
        "inventory_location__location",
        "product",
        "restock_suggestion_item__restock_suggestion",
        "customer_order_item__order",
        "purchase_order_item__order",
    ).all()
    http_method_names = ["get", "post", "patch"]  # post is only for accept/reject
    filterset_class = InventoryReservationFilterSet
    search_fields = [
        "product__name",
        "product__sku",
        "product__display_name",
        "note",
        "inventory_location__location__name",
    ]
    ordering_fields = [
        "id",
        "quantity",
        "kind",
        "status",
        "created_at",
        "updated_at",
        "released_at",
    ]

    def create(self, request, *args, **kwargs):
        return self.http_method_not_allowed(request, *args, **kwargs)

    @extend_schema(
        request=IncomingReservationAcceptSerializer,
        responses={200: InventoryReservationSerializer},
        description=(
            "Accept an active incoming (PO) reservation: add the quantity to "
            "on-hand at the reserved location and mark it received on the PO line. "
            "Omit quantity to accept the full remaining amount."
        ),
    )
    @action(detail=True, methods=["post"], url_path="accept-incoming")
    def accept_incoming(self, request, *args, **kwargs):
        reservation = self.get_object()
        serializer = IncomingReservationAcceptSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        try:
            reservation = reservation_service.accept_incoming(
                reservation,
                quantity=serializer.validated_data.get("quantity"),
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(self.get_serializer(reservation).data)

    @extend_schema(
        request=None,
        responses={200: InventoryReservationSerializer},
        description=(
            "Reject an active incoming (PO) reservation. Deactivates the row "
            "without adding on-hand."
        ),
    )
    @action(detail=True, methods=["post"], url_path="reject-incoming    ")
    def reject_incoming(self, request, *args, **kwargs):
        reservation = self.get_object()
        try:
            reservation = reservation_service.reject_incoming(reservation)
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(self.get_serializer(reservation).data)


def _own_company_q(user) -> Q:
    return Q(company=user.company)


class ShopifyLocationViewSet(BaseModelViewSet):
    """Read-only mirror of Shopify locations; rows are maintained by the sync service."""

    serializer_class = ShopifyLocationSerializer
    queryset = ShopifyLocation.objects.select_related("company").filter(is_active=True)
    http_method_names = ["get", "post"]  # post is only for the ``sync`` action
    filterset_class = ShopifyLocationFilterSet
    search_fields = ["name", "shopify_location_id", "company__name"]
    ordering_fields = ["id", "name", "last_sync_at", "created_at", "updated_at"]
    audience_lookups = {
        UserRoleChoices.CLIENT: _own_company_q,
        UserRoleChoices.COMPANY_ADMIN: _own_company_q,
        UserRoleChoices.COMPANY_MANAGER: _own_company_q,
    }

    def create(self, request, *args, **kwargs):
        return self.http_method_not_allowed(request, *args, **kwargs)

    @extend_schema(
        request=ShopifyLocationSyncSerializer,
        responses={200: ShopifyLocationSerializer(many=True)},
        description=(
            "Pull locations from Shopify for a store and upsert them into "
            "ShopifyLocation. Returns the synced rows for that store."
        ),
    )
    @decorators.action(methods=["post"], detail=False, url_path="sync")
    def sync(self, request, *args, **kwargs):
        serializer = ShopifyLocationSyncSerializer(
            data=request.data, context=self.get_serializer_context()
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.sync(validated_data=serializer.validated_data)
        page = self.paginate_queryset(data)
        return self.get_paginated_response(page)


class ShopifyInventoryWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        payload = request.data or {}
        inventory_item_id = payload.get("inventory_item_id")
        store_domain = request.headers.get("X-Shopify-Shop-Domain", "")
        store_code = store_domain.split(".")[0] if store_domain else ""

        if not inventory_item_id or not store_code:
            logger.warning(
                "Missing inventory_item_id or store_code in Shopify webhook."
            )
            return Response(
                {"detail": "Missing inventory_item_id or store_code"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        access_token = self._resolve_access_token(store_code)
        if not access_token:
            logger.error("Missing access token for Shopify store %s", store_code)
            return Response(
                {"detail": "Missing access token for the store"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        client = (
            ClientUser.objects.filter(
                is_shopify_inventory=True,
                shopify_store_code__iexact=store_code,
            )
            .order_by("id")
            .first()
        )

        if not client:
            logger.error(
                "No client configured for Shopify store %s during webhook", store_code
            )
            return Response(
                {"detail": "No client configured for Shopify store"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            shopify_product = fetch_product_for_inventory_item(
                store_code,
                access_token,
                inventory_item_id,
            )
            parent, variants = sync_product_with_variants(
                shopify_product,
                store_code,
                client=client,
            )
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
        return get_access_token(store_code)


def _alias_finished_product_ordering(qs):
    return qs.alias(
        _name=Case(
            When(display_name=Value(""), then=F("name")),
            default=F("display_name"),
        ),
    ).alias(
        _sort_name=shirt_size_stripped_name("_name"),
        size_rank=Case(
            *shirt_size_order_whens("_name", match_suffix=True),
            *shirt_size_order_whens("parent__name"),
            default=Value(100),
            output_field=IntegerField(),
        ),
    )


class FinishedProductViewSet(BaseModelViewSet, ExportMixin):
    serializer_class = FinishedProductSerializer
    queryset = _alias_finished_product_ordering(
        FinishedProduct.objects.select_related("parent", "parent__parent").prefetch_related(
            "inventory_locations"
        )
    )
    action_querysets = {
        "list": _alias_finished_product_ordering(FinishedProduct.objects).only(
            "id",
            "name",
            "display_name",
            "sku",
            "image",
            "unit_weight",
            "color",
            "client",
            "company",
            "parent",
            "created_at",
            "updated_at",
            "unit_cost",
            "unit_price",
            "minimum_order_quantity",
            "reserved_quantity",
            "total_quantity",
        )
    }
    action_serializers = {
        "list": ListFinishedProductSerializer,
    }
    ordering = [
        "_sort_name",
        "size_rank",
    ]
    filterset_class = FinishedProductFilterSet
    search_fields = [
        "_name",
        "sku",
        "id",
        "additional_info__toast_product_identifier",
    ]
    ordering_fields = [
        "_name",
        "_sort_name",
        "unit_cost",
        "unit_price",
        "created_at",
        "updated_at",
        "total_quantity",
        "reserved_quantity",
        "company",
        "client",
    ]
    ordering_field_map = {
        "name": "_sort_name",
        "client": "client__name",
        "company": "company__name",
    }

    def get_queryset(self):
        qs = super().get_queryset()

        user = self.request.user

        # for client and company roles, we restrict the queryset to the client or company of the user

        if user and getattr(user, "role", None) in [
            UserRoleChoices.CLIENT,
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        ]:
            qs = qs.filter(Q(client=user) | Q(company=user.company))
        return qs

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        queryset = self.filter_queryset(self.get_queryset())
        return super().export_xlsx(
            request,
            queryset=queryset,
            columns=[
                "id",
                "name",
                "display_name",
                "sku",
                "color",
                "parent__name",
                "parent__sku",
                "client__name",
                "company__name",
                "unit_cost",
                "unit_price",
                "unit_weight",
                "minimum_order_quantity",
                "total_quantity",
                "reserved_quantity",
                "additional_info__toast_product_identifier",
                "is_active",
                "created_at",
                "updated_at",
            ],
            rename_columns={
                "id": "ID",
                "name": "Name",
                "display_name": "Display Name",
                "sku": "SKU",
                "color": "Color",
                "parent__name": "Variant/Size",
                "parent__sku": "Variant/Size SKU",
                "client__name": "Client",
                "company__name": "Company",
                "unit_cost": "Unit Cost",
                "unit_price": "Unit Price",
                "unit_weight": "Unit Weight",
                "minimum_order_quantity": "Minimum Order Quantity",
                "total_quantity": "Total Quantity",
                "reserved_quantity": "Reserved Quantity",
                "additional_info__toast_product_identifier": "Toast Product Identifier",
                "is_active": "Active",
                "created_at": "Created At",
                "updated_at": "Updated At",
            },
            ordered_column=[
                "id",
                "name",
                "display_name",
                "sku",
                "client__name",
            ],
            filename=f"Finished Products {timezone.now()}",
        )


class FinishedProductServiceViewSet(BaseModelViewSet):
    """Ordered vendor services attached to a finished product.

    Staff manage the links; clients and company roles get read-only access to
    services on their own products. Filtering by ``?product=123`` returns that
    product's services in ``ordering`` sequence.
    """

    queryset = FinishedProductService.objects.select_related(
        "product", "service", "service__vendor"
    ).order_by("product_id", "ordering", "id")
    serializer_class = FinishedProductServiceSerializer
    filterset_class = FinishedProductServiceFilterSet
    permission_classes = [IsAuthenticated, FinishedProductServicePermission]
    search_fields = [
        "product__name",
        "product__sku",
        "service__name",
        "service__vendor__name",
    ]
    ordering = ["product_id", "ordering", "id"]
    audience_lookups = client_company_audience_lookups("product__client")


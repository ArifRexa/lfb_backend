from __future__ import annotations

import os
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from environs import Env
from rest_framework.exceptions import ValidationError
from rest_framework_simplejwt.tokens import RefreshToken

from client.constants import RESTOCK_LINK_MAX_AGE_SECONDS
from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.models import RestockSuggestion
from inventory.models import Product
from project.models import Project, Task

# Keep the original salt so approval links from already-sent emails remain valid.
RESTOCK_ACTION_SALT = "client.restock-suggestion.approval"
RESTOCK_ACTION_MAX_AGE = RESTOCK_LINK_MAX_AGE_SECONDS

env = Env()
env.read_env()


def _get_frontend_url() -> str:
    frontend_url = (
        os.getenv("FRONTEND_URL")
        or os.getenv("FRONTENT_URL")
        or env.str("FRONTEND_URL", "")
        or env.str("FRONTENT_URL", "")
        or getattr(settings, "FRONTEND_URL", "")
        or "http://localhost:5173"
    ).strip()

    frontend_url = frontend_url.rstrip("/")
    if frontend_url and "://" not in frontend_url:
        frontend_url = f"https://{frontend_url}"
    return frontend_url


def build_restock_action_token(restock_suggestion, action: str) -> str:
    return signing.dumps(
        {
            "action": action,
            "restock_suggestion_id": restock_suggestion.id,
        },
        salt=RESTOCK_ACTION_SALT,
        compress=True,
    )


def build_restock_auth_tokens(restock_suggestion) -> tuple[str, str]:
    """Issue JWT access + refresh so email links can auto-login the client."""
    refresh = RefreshToken.for_user(restock_suggestion.client)
    return str(refresh.access_token), str(refresh)


def build_restock_action_url(restock_suggestion, action: str) -> str:
    frontend_url = _get_frontend_url()
    token = build_restock_action_token(restock_suggestion, action)
    access_token, refresh_token = build_restock_auth_tokens(restock_suggestion)
    query = urlencode(
        {
            "action": action,
            "token": token,
            "access_token": access_token,
            "refresh_token": refresh_token,
        }
    )
    return f"{frontend_url}/client/restock-suggestions/{restock_suggestion.id}/?{query}"


def build_restock_approval_url(restock_suggestion) -> str:
    return build_restock_action_url(restock_suggestion, "approve")


def build_restock_edit_url(restock_suggestion) -> str:
    return build_restock_action_url(restock_suggestion, "edit")


def build_restock_rejection_url(restock_suggestion) -> str:
    return build_restock_action_url(restock_suggestion, "reject")


def validate_restock_action_token(
    token: str,
    restock_suggestion_id: int,
    action: str,
) -> None:
    payload = signing.loads(
        token,
        salt=RESTOCK_ACTION_SALT,
        max_age=RESTOCK_ACTION_MAX_AGE,
    )
    if (
        payload.get("action") != action
        or payload.get("restock_suggestion_id") != restock_suggestion_id
    ):
        raise signing.BadSignature("Invalid restock action token payload")


def validate_restock_approval_token(token: str, restock_suggestion_id: int) -> None:
    validate_restock_action_token(token, restock_suggestion_id, "approve")


def validate_restock_edit_token(token: str, restock_suggestion_id: int) -> None:
    validate_restock_action_token(token, restock_suggestion_id, "edit")


def validate_restock_rejection_token(token: str, restock_suggestion_id: int) -> None:
    validate_restock_action_token(token, restock_suggestion_id, "reject")


ACTIVE_RESTOCK_STATUSES = {
    RestockSuggestion.RestockSuggestionStatusChoices.PENDING,
    RestockSuggestion.RestockSuggestionStatusChoices.EMAIL_SENT,
    RestockSuggestion.RestockSuggestionStatusChoices.REVIEW,
}


def _nonnegative_integer(value, field_name: str) -> int:
    """Normalize quantities stored in the suggestion JSON."""
    if isinstance(value, bool) or value is None:
        raise ValidationError(
            {"items": [f"{field_name} must be a non-negative integer."]}
        )
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError(
            {"items": [f"{field_name} must be a non-negative integer."]}
        ) from exc
    if (
        not decimal_value.is_finite()
        or decimal_value < 0
        or decimal_value != decimal_value.to_integral_value()
    ):
        raise ValidationError(
            {"items": [f"{field_name} must be a non-negative integer."]}
        )
    return int(decimal_value)


def _minimum_order_quantity_message(product: Product, quantity: int) -> str | None:
    minimum = int(product.minimum_order_quantity or 0)
    if minimum and quantity < minimum:
        return (
            f"Minimum order for {product.name} is {minimum} units. "
            f"Adjust quantity to {minimum} or more."
        )
    return None


def _client_product_ids(client_id: int, requested_ids: set[int]) -> set[int]:
    if not requested_ids:
        return set()
    return set(
        Product.objects.filter(pk__in=requested_ids)
        .filter(Q(client_id=client_id) | Q(company__users=client_id))
        .values_list("pk", flat=True)
        .distinct()
    )


def _resolve_restock_rows(
    restock_suggestion: RestockSuggestion,
    rows: list[dict] | None = None,
    *,
    lock_products: bool = False,
) -> tuple[list[tuple[int, dict, Product | None]], dict[int, Product]]:
    """Resolve item JSON to tenant-scoped products.

    Explicit product IDs and Toast identifiers use the same client/company
    boundary.  This is important because public suggestion links can edit the
    item JSON without an authenticated user.
    """
    rows = list(rows if rows is not None else restock_suggestion.items or [])
    requested_ids: set[int] = set()
    for row in rows:
        if not isinstance(row, dict) or not row.get("product_id"):
            continue
        try:
            requested_ids.add(int(row["product_id"]))
        except (TypeError, ValueError):
            continue

    scoped_ids = _client_product_ids(restock_suggestion.client_id, requested_ids)
    candidate_products = Product.objects.filter(
        Q(pk__in=scoped_ids)
        | Q(client_id=restock_suggestion.client_id)
        | Q(company__users=restock_suggestion.client_id)
    ).distinct()
    products_by_id = {product.pk: product for product in candidate_products}

    products_by_toast_id: dict[str, Product] = {}
    for product in products_by_id.values():
        additional_info = product.additional_info or {}
        identifier = additional_info.get("toast_product_identifier")
        if isinstance(identifier, str) and identifier.strip():
            products_by_toast_id[identifier.strip().casefold()] = product

    initially_resolved = []
    matched_ids = set()
    for index, raw_row in enumerate(rows):
        row = dict(raw_row) if isinstance(raw_row, dict) else {}
        product = None
        try:
            product_id = int(row.get("product_id")) if row.get("product_id") else None
        except (TypeError, ValueError):
            product_id = None
        if product_id in scoped_ids:
            product = products_by_id.get(product_id)
        if product is None:
            toast_id = row.get("toast_product_identifier")
            if isinstance(toast_id, str):
                product = products_by_toast_id.get(toast_id.strip().casefold())
        if product is not None:
            matched_ids.add(product.pk)
        initially_resolved.append((index, row, product))

    # PostgreSQL does not allow SELECT FOR UPDATE with DISTINCT. Resolve first,
    # then lock only the matched Product rows in a stable order.
    if lock_products and matched_ids:
        products_by_id = {
            product.pk: product
            for product in Product.objects.select_for_update()
            .filter(pk__in=matched_ids)
            .order_by("pk")
        }
        resolved = [
            (index, row, products_by_id.get(product.pk) if product else None)
            for index, row, product in initially_resolved
        ]
    else:
        resolved = initially_resolved
        products_by_id = {
            product_id: product
            for product_id, product in products_by_id.items()
            if product_id in matched_ids
        }
    return resolved, products_by_id


@transaction.atomic
def create_co_order_from_restock_suggestion(
    restock_suggestion: RestockSuggestion,
) -> COrder | None:
    """Convert one approved suggestion into a customer order."""
    client_model = restock_suggestion._meta.get_field("client").remote_field.model
    client = client_model.objects.select_for_update().get(
        pk=restock_suggestion.client_id
    )
    resolved, _ = _resolve_restock_rows(
        restock_suggestion,
        restock_suggestion.items,
        lock_products=True,
    )
    quantities_by_product: dict[int, int] = defaultdict(int)
    products_by_id: dict[int, Product] = {}
    for _, row, product in resolved:
        if product is None:
            continue
        accepted = _nonnegative_integer(
            row.get("quantity_accepted", row.get("quantity_suggested", 0)),
            "quantity_accepted",
        )
        if message := _minimum_order_quantity_message(product, accepted):
            raise ValidationError({"items": [message]})
        quantities_by_product[product.pk] += accepted
        products_by_id[product.pk] = product
    print("*** quantities_by_product:", quantities_by_product)  # Debugging line
    if not quantities_by_product:
        return None

    # restock_project = Project.objects.filter(
    #     client=client,
    #     name=f"Restock: {client.name}",
    # ).first()
    # if not restock_project:
    #     restock_project = Project.objects.create(
    #         client=client,
    #         name=f"Restock: {client.name}",
    #     )

    # task = Task.objects.create(
    #     project=restock_project,
    #     name=f"Restock: {client.name}-{restock_suggestion.date}",
    #     description="",
    #     assignee=client,
    # )

    corder = COrder(
        client=client,
        order_date=timezone.now(),
        # task=task,
    )
    co_items = []
    for product_id, quantity in quantities_by_product.items():
        co_item = COItem(
            order=corder,
            product=products_by_id[product_id],
            quantity=quantity,
        )
        co_items.append(co_item)

    corder.save()
    COItem.objects.bulk_create(co_items)
    return corder

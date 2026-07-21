from __future__ import annotations

import os
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.db.models import Q
from django.utils import timezone
from environs import Env

from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.models import RestockSuggestion
from client.serializers.order import OrderItemSerializer
from inventory.models import Product
from project.models import Project, Task

# Keep the original salt so approval links from already-sent emails remain valid.
RESTOCK_ACTION_SALT = "client.restock-suggestion.approval"
RESTOCK_ACTION_MAX_AGE = 60 * 60 * 24 * 7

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


def build_restock_action_url(restock_suggestion, action: str) -> str:
    frontend_url = _get_frontend_url()
    query = urlencode({"action": action})
    return f"{frontend_url}/client/restock-suggestions/{restock_suggestion.id}/?{query}"


def build_restock_approval_url(restock_suggestion) -> str:
    frontend_url = _get_frontend_url()
    query = urlencode({"action": "approved"})
    return f"{frontend_url}/client/restock-suggestions/{restock_suggestion.id}/?{query}"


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


def create_co_order_from_restock_suggestion(
    restock_suggestion: RestockSuggestion,
) -> COrder | None:
    # convert the restock suggestion to a co order

    rows = restock_suggestion.items
    product_ids = {row["product_id"] for row in rows if row.get("product_id")}
    toast_ids = {
        row["toast_product_identifier"]
        for row in rows
        if row.get("toast_product_identifier")
    }

    products_by_id = Product.objects.in_bulk(product_ids)
    products_by_toast_id = {
        product.additional_info["toast_product_identifier"]: product
        for product in Product.objects.filter(
            Q(client_id=restock_suggestion.client_id)
            | Q(company__users=restock_suggestion.client_id)
        ).filter(
            additional_info__toast_product_identifier__in=toast_ids,
        )
    }

    resolved = []  # [{'toast_product_identifier': 'Classic T-Shirt','product_id': 1,'quantity_sold': 12,'quantity_suggested': 12,'product': <Product: Clean Up Cap - 4700>}]
    for row in rows:
        product = None
        if row.get("product_id"):
            product = products_by_id.get(row["product_id"])
        if product is None and row.get("toast_product_identifier"):
            product = products_by_toast_id.get(row["toast_product_identifier"])
        if product is not None:
            resolved.append({**row, "product": product})

    if not resolved:
        return None

    # This path creates order items with bulk_create and therefore does not run
    # OrderItemSerializer validation. Validate every accepted quantity before
    # creating the project, task, or customer order so approval is atomic.
    moq_errors = [
        message
        for row in resolved
        if (
            message := OrderItemSerializer.minimum_order_quantity_message(
                row["product"], row.get("quantity_accepted", 0)
            )
        )
    ]
    if moq_errors:
        from rest_framework.exceptions import ValidationError

        raise ValidationError({"items": moq_errors})

    restock_project = Project.objects.filter(
        client=restock_suggestion.client,
        name=f"Restock: {restock_suggestion.client.name}",
    ).first()
    if not restock_project:
        restock_project = Project.objects.create(
            client=restock_suggestion.client,
            name=f"Restock: {restock_suggestion.client.name}",
        )

    task = Task.objects.create(
        project=restock_project,
        name=f"Restock: {restock_suggestion.client.name}-{restock_suggestion.date}",
        description="",
        assignee=restock_suggestion.client,
    )

    corder = COrder(
        client=restock_suggestion.client,
        order_date=timezone.now(),
        task=task,
    )
    co_items = []
    for i in resolved:
        co_item = COItem(
            order=corder,
            product=i["product"],
            quantity=i.get("quantity_accepted", 0),
        )
        co_items.append(co_item)

    corder.save()
    COItem.objects.bulk_create(co_items)
    return corder

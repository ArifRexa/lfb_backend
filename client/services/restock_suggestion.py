from __future__ import annotations
from inventory.models import Product
from client.models import RestockSuggestion
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.utils import timezone
from client.models import Order as COrder, OrderItem as COItem

# Keep the original salt so approval links from already-sent emails remain valid.
RESTOCK_ACTION_SALT = "client.restock-suggestion.approval"
RESTOCK_ACTION_MAX_AGE = 60 * 60 * 24 * 7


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
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    token = build_restock_action_token(restock_suggestion, action)
    query = urlencode({"action": action, "token": token})
    return f"{frontend_url}/client/restock-suggestions/?{query}"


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


def approve_restock_suggestion(restock_suggestion):
    accepted_items = []
    for entry in restock_suggestion.items:
        item = dict(entry)
        if item.get("quantity_accepted") is None:
            item["quantity_accepted"] = item.get("quantity_suggested")
        accepted_items.append(item)

    now = timezone.now()
    restock_suggestion.items = accepted_items
    restock_suggestion.status = (
        restock_suggestion.RestockSuggestionStatusChoices.APPROVED
    )
    restock_suggestion.review_at = now
    restock_suggestion.approved_at = now
    restock_suggestion.rejected_at = None
    restock_suggestion.save(
        update_fields=[
            "items",
            "status",
            "review_at",
            "approved_at",
            "rejected_at",
            "updated_at",
        ]
    )
    return restock_suggestion


def review_restock_suggestion(restock_suggestion):
    restock_suggestion.status = restock_suggestion.RestockSuggestionStatusChoices.REVIEW
    restock_suggestion.review_at = timezone.now()
    restock_suggestion.approved_at = None
    restock_suggestion.rejected_at = None
    restock_suggestion.save(
        update_fields=[
            "status",
            "review_at",
            "approved_at",
            "rejected_at",
            "updated_at",
        ]
    )
    return restock_suggestion


def reject_restock_suggestion(restock_suggestion):
    now = timezone.now()
    restock_suggestion.status = (
        restock_suggestion.RestockSuggestionStatusChoices.REJECTED
    )
    restock_suggestion.review_at = now
    restock_suggestion.approved_at = None
    restock_suggestion.rejected_at = now
    restock_suggestion.save(
        update_fields=[
            "status",
            "review_at",
            "approved_at",
            "rejected_at",
            "updated_at",
        ]
    )
    return restock_suggestion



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
            client_id=restock_suggestion.client_id, # type: ignore
            additional_info__toast_product_identifier__in=toast_ids,
        )
    }

    resolved = [] #[{'toast_product_identifier': 'Classic T-Shirt','product_id': 1,'quantity_sold': 12,'quantity_suggested': 12,'product': <Product: Clean Up Cap - 4700>}]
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

    #TODO: Should I create a project for the co order? or should I use the existing project?
    corder = COrder(
        client=restock_suggestion.client,
        order_date=timezone.now(),
    )
    co_items = []
    for i in resolved:
        co_item = COItem(
            order=corder,
            product=i["product"],
            quantity=i.get('quantity_accepted', 0),
        )
        co_items.append(co_item)


    corder.save()
    COItem.objects.bulk_create(co_items)
    return corder

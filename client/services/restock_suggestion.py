from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from html import escape
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from environs import Env
from rest_framework.exceptions import ValidationError
from rest_framework_simplejwt.tokens import RefreshToken

from client.constants import (
    RESTOCK_LINK_MAX_AGE_SECONDS,
    RestockSuggestionStatusChoices,
)
from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.models import RestockSuggestion
from client.schemas import CustomItemSchema
from client.services.packing_slip import create_packing_slip_file
from inventory.models import Product
from library.constants import AssetTypeChoices, FileTypeChoices
from library.models import Asset
from project.models import Project, Task, TaskAsset
from user.lookups import get_katie_user

env = Env()
env.read_env()

logger = logging.getLogger(__name__)

# Keep the original salt so approval links from already-sent emails remain valid.
RESTOCK_ACTION_SALT = "client.restock-suggestion.approval"
RESTOCK_ACTION_MAX_AGE = RESTOCK_LINK_MAX_AGE_SECONDS

ACTIVE_RESTOCK_STATUSES = {
    RestockSuggestionStatusChoices.PENDING,
    RestockSuggestionStatusChoices.EMAIL_SENT,
    RestockSuggestionStatusChoices.REVIEW,
    RestockSuggestionStatusChoices.CLIENT_APPROVED,
}


def _as_item_dict(item) -> dict:
    if isinstance(item, dict):
        return dict(item)
    if hasattr(item, "model_dump"):
        return item.model_dump()
    return dict(item)


def _item_product_id(row: dict) -> int | None:
    raw = row.get("product_id")
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _item_reserved_quantity(row: dict) -> int:
    raw = row.get("quantity_reserved")
    if raw in (None, "", False):
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _desired_reserved_quantity(row: dict) -> int:
    # Missing is_active matches RestockSuggestionItem default (True).
    if row.get("is_active") is False:
        return 0
    if row.get("quantity_accepted") is not None:
        try:
            return max(0, int(row["quantity_accepted"]))
        except (TypeError, ValueError):
            pass
    try:
        return max(0, int(row.get("quantity_suggested") or 0))
    except (TypeError, ValueError):
        return 0


@transaction.atomic
def _apply_reservation_deltas(deltas: dict[int, int]) -> None:
    """Apply signed deltas to Product.reserved_quantity (floored at 0).

    Must run inside a transaction because ``select_for_update`` requires one.
    Nested ``atomic`` (e.g. from serializer/model ``save``) is fine (savepoint).
    """
    if not deltas:
        return
    products = list(
        Product.objects.select_for_update().filter(pk__in=deltas.keys()).order_by("pk")
    )
    for product in products:
        product.reserved_quantity = max(
            0, int(product.reserved_quantity or 0) + deltas[product.pk]
        )
    Product.objects.bulk_update(products, ["reserved_quantity"])


def sync_restock_item_reservations(old_items, new_items) -> list[dict]:
    """Sync Product.reserved_quantity to match edited suggestion lines.

    Desired reserve per line is 0 when ``is_active`` is False, else
    ``quantity_accepted`` when set, else ``quantity_suggested``. Matched by
    ``product_id``. Returns new items with ``quantity_reserved`` rewritten to
    the desired amounts.
    """
    old_by_product: dict[int, int] = defaultdict(int)
    for item in old_items or []:
        row = _as_item_dict(item)
        product_id = _item_product_id(row)
        if product_id is None:
            continue
        old_by_product[product_id] += _item_reserved_quantity(row)

    normalized: list[dict] = []
    new_by_product: dict[int, int] = defaultdict(int)
    for item in new_items or []:
        row = _as_item_dict(item)
        product_id = _item_product_id(row)
        if product_id is None:
            normalized.append(row)
            continue
        desired = _desired_reserved_quantity(row)
        row["quantity_reserved"] = desired
        new_by_product[product_id] += desired
        normalized.append(row)

    deltas: dict[int, int] = {}
    for product_id in set(old_by_product) | set(new_by_product):
        delta = new_by_product.get(product_id, 0) - old_by_product.get(product_id, 0)
        if delta:
            deltas[product_id] = delta
    _apply_reservation_deltas(deltas)
    return normalized


def release_restock_item_reservations(items) -> list[dict]:
    """Release all line reservations from Product and zero ``quantity_reserved``.

    Safe to call repeatedly: lines with ``quantity_reserved`` already 0/None
    are skipped.
    """
    normalized: list[dict] = []
    deltas: dict[int, int] = defaultdict(int)
    for item in items or []:
        row = _as_item_dict(item)
        product_id = _item_product_id(row)
        reserved = _item_reserved_quantity(row)
        if product_id is not None and reserved:
            deltas[product_id] -= reserved
        if product_id is not None:
            row["quantity_reserved"] = 0
        normalized.append(row)
    _apply_reservation_deltas(dict(deltas))
    return normalized


# Statuses auto-rejected on the Thursday deadline. Intentionally narrower than
# ACTIVE_RESTOCK_STATUSES (which includes client_approved for reservation sync).
AUTO_REJECT_RESTOCK_STATUSES = {
    RestockSuggestionStatusChoices.PENDING,
    RestockSuggestionStatusChoices.EMAIL_SENT,
    RestockSuggestionStatusChoices.REVIEW,
}


def auto_reject_unapproved_restock_suggestions() -> dict:
    """Reject open restock suggestions that were not approved by the Thursday deadline.

    Targets suggestions still in pending / email_sent / review.
    Leaves approved, client_approved, and already-rejected suggestions unchanged.
    Releases Product.reserved_quantity for each suggestion's items, then uses
    per-row save() so rejected_at and reject notifications are applied.
    Sends a missed-restock email for email_sent / review rejections (not pending);
    email failures are logged and do not roll back the rejection.
    """
    from client.services.sales_report_email import (
        send_auto_reject_missed_restock_email,
    )

    rejected_ids: list[int] = []
    queryset = RestockSuggestion.objects.filter(
        status__in=AUTO_REJECT_RESTOCK_STATUSES
    ).order_by("id")

    for suggestion in queryset.iterator():
        prior_status = suggestion.status
        suggestion.items = release_restock_item_reservations(suggestion.items)
        suggestion.status = RestockSuggestionStatusChoices.REJECTED
        suggestion.save(update_fields=["status", "items"])
        rejected_ids.append(suggestion.pk)

        if prior_status == RestockSuggestionStatusChoices.PENDING:
            continue

        try:
            send_auto_reject_missed_restock_email(suggestion)
        except Exception:
            logger.exception(
                "Failed to send auto-reject missed-restock email for "
                "suggestion_id=%s client_id=%s",
                suggestion.pk,
                suggestion.client_id,
            )

    return {
        "rejected_count": len(rejected_ids),
        "rejected_ids": rejected_ids,
    }


def send_restock_suggestions_without_action_emails() -> dict:
    """Send Wednesday reminders for this week's unanswered restock emails.

    Targets suggestions still in email_sent whose Monday email went out this
    week (Central). Leaves approved, client_approved, rejected, pending, and
    review suggestions unchanged. Email failures are logged and do not stop
    the remaining sends.
    """
    from client.services.sales_report_email import send_restock_followup_email

    now = timezone.localtime()
    week_start = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    queryset = (
        RestockSuggestion.objects.filter(
            status=RestockSuggestionStatusChoices.EMAIL_SENT,
            email_sent_at__gte=week_start,
        )
        .select_related("client")
        .order_by("id")
    )

    sent_ids: list[int] = []
    for suggestion in queryset.iterator():
        try:
            send_restock_followup_email(suggestion)
            sent_ids.append(suggestion.pk)
        except Exception:
            logger.exception(
                "Failed to send restock follow-up email for "
                "suggestion_id=%s client_id=%s",
                suggestion.pk,
                suggestion.client_id,
            )

    return {
        "sent_count": len(sent_ids),
        "sent_ids": sent_ids,
    }


frontend_url = env.str("FRONTEND_URL", "http://localhost:5173")


def format_restock_week_label(value) -> str:
    """Format a date as week-of-month label, e.g. W4, Jul 26 '26."""
    if value is None:
        return ""
    date_value = (
        value.date() if hasattr(value, "date") and callable(value.date) else value
    )
    week_number = ((date_value.day - 1) // 7) + 1
    return (
        f"W{week_number}, {date_value.strftime('%b')} {date_value.day}"
        f" '{date_value.strftime('%y')}"
    )


def build_restock_action_token(restock_suggestion, action: str) -> str:
    return signing.dumps(
        {
            "action": action,
            "restock_suggestion_id": restock_suggestion.id,
        },
        salt=RESTOCK_ACTION_SALT,
        compress=True,
    )


def build_restock_auth_tokens(restock_suggestion) -> str:
    """Issue a JWT access token valid for 7 days."""
    refresh = RefreshToken.for_user(restock_suggestion.client)
    access = refresh.access_token

    # Override the default expiration
    access.set_exp(from_time=timezone.now(), lifetime=timedelta(days=7))

    return str(access)


def build_restock_action_url(restock_suggestion, action: str) -> str:
    # token = build_restock_action_token(restock_suggestion, action)
    access_token = build_restock_auth_tokens(restock_suggestion)
    return (
        f"{frontend_url}/client/restock-suggestions/{restock_suggestion.id}/"
        f"?action={action}&access_token={access_token}"
    )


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
    client = restock_suggestion.client
    resolved, _ = _resolve_restock_rows(
        restock_suggestion,
        restock_suggestion.items,
        lock_products=True,
    )
    quantities_by_product: dict[int, int] = defaultdict(int)
    products_by_id: dict[int, Product] = {}
    unmatched_items: list[dict] = []
    for _, row, product in resolved:
        if row.get("is_active") is False:
            continue
        accepted = _nonnegative_integer(
            row.get("quantity_accepted", row.get("quantity_suggested", 0)),
            "quantity_accepted",
        )
        if product is None:
            toast_id = row.get("toast_product_identifier")
            custom_item = CustomItemSchema(
                name=str(row.get("product_name") or toast_id),
                quantity=accepted,
            )
            unmatched_items.append(custom_item.model_dump(exclude_none=True))
            continue
        if message := _minimum_order_quantity_message(product, accepted):
            raise ValidationError({"items": [message]})
        quantities_by_product[product.pk] += accepted
        products_by_id[product.pk] = product
    if not quantities_by_product and not unmatched_items:
        return None

    restock_project = Project.objects.filter(
        client=client,
        name=f"Restock: {client.name}",
    ).first()
    if not restock_project:
        restock_project = Project.objects.create(
            client=client,
            name=f"Restock: {client.name}",
        )

    description_rows = [
        "<table>",
        "<tr><th>Product</th><th>SKU</th><th>Quantity</th></tr>",
    ]
    for product_id, quantity in quantities_by_product.items():
        product = products_by_id[product_id]
        description_rows.append(
            "<tr>"
            f"<td>{escape(product.name)}</td>"
            f"<td>{escape(product.sku or '')}</td>"
            f"<td>{quantity}</td>"
            "</tr>"
        )
    if unmatched_items:
        description_rows.append('<tr><td colspan="3">&nbsp;</td></tr>')
        description_rows.append(
            '<tr><td colspan="3"><em>These products are not in the system:</em></td></tr>'
        )
        for item in unmatched_items:
            description_rows.append(
                f"<tr><td>{escape(item['name'])}</td><td></td>"
                f"<td>{item['quantity']}</td></tr>"
            )
    description_rows.append("</table>")

    task = Task.objects.create(
        project=restock_project,
        name=f"{format_restock_week_label(restock_suggestion.date)}-{client.name}: Restock",
        description="".join(description_rows),
        assignee=get_katie_user(),  # Manually Assign to Katie
    )

    corder = COrder(
        client=client,
        order_date=timezone.localdate(),
        task=task,
        custom_items=unmatched_items,
        is_restock_order=True,
    )
    corder.save()
    Task.objects.filter(pk=task.pk).update(customer_order=corder)
    co_items = []
    for product_id, quantity in quantities_by_product.items():
        product = products_by_id[product_id]
        unit_price = product.unit_price or product.parent.unit_price
        unit_cost = product.unit_cost or product.parent.unit_cost
        co_items.append(
            COItem(
                order=corder,
                product=product,
                quantity=quantity,
                unit_price=unit_price,
                unit_cost=unit_cost,
            )
        )
    COItem.objects.bulk_create(co_items)

    packing_slip_file = create_packing_slip_file(corder)
    asset = Asset.objects.create(
        file=packing_slip_file,
        asset_type=AssetTypeChoices.TASK_ATTACHMENT,
        file_type=FileTypeChoices.DOCUMENT,
        content_type=ContentType.objects.get_for_model(task),
        object_id=task.pk,
        details=f"Packing slip for {corder.code}",
        tags=["packing_slip", corder.code],
    )
    TaskAsset.objects.create(task=task, asset=asset)

    return corder

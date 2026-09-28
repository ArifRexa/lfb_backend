from __future__ import annotations

import logging
import os
import re
from collections import defaultdict
from datetime import timedelta
from html import escape
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core import signing
from django.db import transaction
from django.db.models import Case, F, IntegerField, Q, Sum, Value, When
from django.utils import timezone
from environs import Env
from rest_framework.exceptions import ValidationError
from rest_framework_simplejwt.tokens import RefreshToken

from client.constants import (
    RESTOCK_LINK_MAX_AGE_SECONDS,
    RestockRejectReasonChoices,
    RestockSuggestionStatusChoices,
)
from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.models import RestockSuggestion, RestockSuggestionItem
from client.schemas import CustomItemListSchema, CustomItemSchema
from client.services.packing_slip import create_pick_list_file
from inventory.constants import shirt_size_order_whens, shirt_size_stripped_name
from inventory.models import Product
from library.constants import AssetTypeChoices, FileTypeChoices
from library.models import Asset
from project.constants import ProjectStatusChoices
from project.models import Project, Task, TaskAsset
from user.lookups import get_katie_user, get_will_user
from user.models import ClientUser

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

# Reasons a refresh may recompute: both come from stock / deficit numbers, so a
# rejected line can come back when those numbers change. Reasons decided by a
# person or by the catalog (client_rejected, lfb_rejected, discontinued,
# not_in_scout) are left alone.
REFRESHABLE_REJECT_REASONS = {
    RestockRejectReasonChoices.OUT_OF_STOCK,
    RestockRejectReasonChoices.OVERSTOCK,
}


ITEM_EDITABLE_FIELDS = (
    "toast_product_identifier",
    "product_name",
    "image",
    "quantity_sold",
    "quantity_suggested",
    "quantity_accepted",
    "minimum_order_quantity",
    "gross_amount",
    "is_active",
    "reject_reason",
)


def _row_product_id(row: dict) -> int | None:
    """Product PK from a payload row (``product`` instance or ``product_id``)."""
    product = row.get("product")
    if product is not None:
        return int(getattr(product, "pk", product))
    raw = row.get("product_id")
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@transaction.atomic
def upsert_restock_items(
    restock_suggestion: RestockSuggestion, rows: list[dict] | None
) -> list[RestockSuggestionItem]:
    """Replace the suggestion's lines with ``rows`` (the nested ``items`` payload).

    Rows carrying an ``id`` that belongs to this suggestion update that line;
    rows without one create a new line; existing lines absent from the payload
    are deleted (their holds go with them via FK cascade). Products are
    resolved within the client's tenant boundary (explicit ``product`` /
    ``product_id`` first, then the Toast identifier). When the suggestion is
    still open the location-level holds are re-synced per line. Lines that
    newly become inactive with ``reject_reason=out_of_stock`` then have their
    product's on-hand zeroed.
    Returns the ordered list of items.
    """
    from inventory.services.reservation import (
        set_on_hand_to_zero,
        sync_restock_item_reservations,
    )

    if rows is None:
        return list(restock_suggestion.items.order_by("ordering", "id"))

    existing = {
        item.pk: item
        for item in RestockSuggestionItem.objects.select_for_update(of=("self",))
        .filter(restock_suggestion_id=restock_suggestion.pk)
        .order_by("id")
    }
    resolved_products = _resolve_products_for_rows(restock_suggestion.client_id, rows)

    seen_ids: set[int] = set()
    to_create: list[RestockSuggestionItem] = []
    to_update: list[RestockSuggestionItem] = []
    ordered: list[RestockSuggestionItem] = []
    newly_oos_product_ids: set[int] = set()

    for index, (row, product) in enumerate(zip(rows, resolved_products)):
        raw_id = row.get("id")
        item = existing.get(int(raw_id)) if raw_id not in (None, "") else None
        was_oos = (
            item is not None
            and item.reject_reason == RestockRejectReasonChoices.OUT_OF_STOCK
        )
        if item is None:
            item = RestockSuggestionItem(restock_suggestion=restock_suggestion)
            payload = {
                field: row[field] for field in ITEM_EDITABLE_FIELDS if field in row
            }
            # if "quantity_accepted" not in payload:
            #     payload["quantity_accepted"] = int(
            #         payload.get("quantity_suggested") or 0
            #     )
            for field, value in payload.items():
                setattr(item, field, value)
            if product is not None:
                item.product = product
                if not item.product_name:
                    item.product_name = product.name
                if not item.minimum_order_quantity:
                    item.minimum_order_quantity = int(
                        product.minimum_order_quantity or 0
                    )
            # item.ordering = int(
            #     row.get("ordering") if row.get("ordering") is not None else index
            # )
            to_create.append(item)
        else:
            seen_ids.add(item.pk)
            for field in ITEM_EDITABLE_FIELDS:
                if field in row:
                    setattr(item, field, row[field])
            if (
                "product" in row
                or "product_id" in row
                or "toast_product_identifier" in row
            ):
                item.product = product
            # item.ordering = int(
            #     row.get("ordering") if row.get("ordering") is not None else index
            # )
            to_update.append(item)
        if item.reject_reason is None:
            item.reject_reason = ""
        if item.is_active is None:
            item.is_active = True
        if (
            not was_oos
            and not item.is_active
            and item.reject_reason == RestockRejectReasonChoices.OUT_OF_STOCK
            and item.product_id
        ):
            newly_oos_product_ids.add(int(item.product_id))
        ordered.append(item)

    removed_ids = set(existing) - seen_ids
    if removed_ids:
        # Per-row delete so InventoryReservation post_delete recomputes counters.
        for item in existing.values():
            if item.pk in removed_ids:
                item.delete()

    for item in to_update:
        item.save()
    for item in to_create:
        item.save()

    if restock_suggestion.status in ACTIVE_RESTOCK_STATUSES:
        for item in ordered:
            item.restock_suggestion = restock_suggestion
        sync_restock_item_reservations(ordered)

    set_on_hand_to_zero(newly_oos_product_ids)

    return ordered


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
    Uses per-row save() so the status hook releases each item's holds and
    rejected_at is applied.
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
        # on_status_rejected (via save) releases the items' location-level holds.
        suggestion.status = RestockSuggestionStatusChoices.REJECTED
        suggestion.save(update_fields=["status"])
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


def _client_products_by_toast_id(client_id: int) -> dict[str, Product]:
    products_by_toast_id: dict[str, Product] = {}
    candidates = Product.objects.filter(
        Q(client_id=client_id) | Q(company__users=client_id)
    ).distinct()
    for product in candidates:
        additional_info = product.additional_info or {}
        identifier = additional_info.get("toast_product_identifier")
        if isinstance(identifier, str) and identifier.strip():
            products_by_toast_id[identifier.strip().casefold()] = product
    return products_by_toast_id


def _resolve_products_for_rows(
    client_id: int, rows: list[dict]
) -> list[Product | None]:
    """Resolve payload rows to tenant-scoped products (one entry per row).

    Explicit product IDs and Toast identifiers use the same client/company
    boundary. This matters because public suggestion links can edit lines
    without an authenticated user.
    """
    requested_ids: set[int] = set()
    for row in rows:
        product_id = _row_product_id(row)
        if product_id is not None:
            requested_ids.add(product_id)

    scoped_ids = _client_product_ids(client_id, requested_ids)
    products_by_id = {
        product.pk: product for product in Product.objects.filter(pk__in=scoped_ids)
    }
    products_by_toast_id = _client_products_by_toast_id(client_id)
    for product in products_by_id.values():
        additional_info = product.additional_info or {}
        identifier = additional_info.get("toast_product_identifier")
        if isinstance(identifier, str) and identifier.strip():
            products_by_toast_id.setdefault(identifier.strip().casefold(), product)

    resolved: list[Product | None] = []
    for row in rows:
        product = None
        product_id = _row_product_id(row)
        if product_id in scoped_ids:
            product = products_by_id.get(product_id)
        if product is None:
            toast_id = row.get("toast_product_identifier")
            if isinstance(toast_id, str):
                product = products_by_toast_id.get(toast_id.strip().casefold())
        resolved.append(product)
    return resolved


def _get_restock_project(client: ClientUser) -> Project:
    restock_project = Project.objects.filter(
        client=client,
        name=f"Restock: {client.name}",
    ).first()
    if not restock_project:
        restock_project = Project.objects.create(
            client=client,
            name=f"Restock: {client.name}",
            status=ProjectStatusChoices.IN_PROGRESS,
        )
    return restock_project


def _build_restock_order_task_description(order: COrder) -> str:
    rows = [
        "<table id='order-products'>",
        "<tr><th>Product</th><th>SKU</th><th>Quantity</th></tr>",
    ]
    items = (
        COItem.objects.filter(order=order)
        .select_related("product")
        .alias(
            _name=Case(
                When(
                    product__display_name=Value(""),
                    then=F("product__name"),
                ),
                default=F("product__display_name"),
            ),
        )
        .annotate(
            _sort_name=shirt_size_stripped_name("_name"),
            size_rank=Case(
                *shirt_size_order_whens("_name", match_suffix=True),
                *shirt_size_order_whens("product__parent__name"),
                default=Value(100),
                output_field=IntegerField(),
            ),
        )
        .order_by("_sort_name", "size_rank")
    )
    for item in items:
        product = item.product
        rows.append(
            "<tr>"
            f"<td>{escape(product.display_name or product.name)}</td>"
            f"<td>{escape(product.sku or '')}</td>"
            f"<td>{item.quantity}</td>"
            "</tr>"
        )
    custom_items = order.custom_items or []
    if custom_items:
        parsed = CustomItemListSchema.model_validate(custom_items)
        rows.append('<tr><td colspan="3">&nbsp;</td></tr>')
        rows.append(
            '<tr><td colspan="3"><em>These products are not in the system:</em></td></tr>'
        )
        for item in parsed:
            rows.append(
                f"<tr><td>{escape(item.name)}</td><td></td>"
                f"<td>{item.quantity}</td></tr>"
            )
    rows.append(
        '<tr><td colspan="3"><em>Updating CO items updates this table.</em></td></tr>'
    )
    rows.append("</table>")
    return "".join(rows)


ORDER_PRODUCTS_TABLE_RE = re.compile(
    r"<table\s+id=['\"]order-products['\"][\s\S]*?</table>",
    re.IGNORECASE,
)


def sync_order_products_table(order: COrder) -> None:
    """Replace the order-products table on the linked task and matching subtasks."""
    if not order.task_id:
        return
    task = order.task
    table_html = _build_restock_order_task_description(order)
    for candidate in [task, *task.subtasks.all()]:
        description = candidate.description or ""
        if not ORDER_PRODUCTS_TABLE_RE.search(description):
            continue
        new_description = ORDER_PRODUCTS_TABLE_RE.sub(
            lambda _: table_html, description, count=1
        )
        if new_description == description:
            continue
        candidate.description = new_description
        candidate.save(update_fields=["description", "description_text"])


@transaction.atomic
def _create_restock_task_for_order(order: COrder, *, week_date) -> Task:
    if order.task_id:
        raise ValidationError("Order already has a task")

    restock_project = _get_restock_project(order.client)
    task = Task.objects.create(
        project=restock_project,
        name=(f"Restock: {format_restock_week_label(week_date)}-{order.client.name}"),
        description=_build_restock_order_task_description(order),
        assignee=get_katie_user(),  # Manually Assign to Katie
        customer_order=order,
    )
    Task.objects.create(
        project=restock_project,
        parent=task,
        name="Print Barcode Labels",
        description=task.description,
        assignee=get_will_user(),
        customer_order=order,
    )
    order.task = task
    order.project = restock_project
    order.save(update_fields=["task", "project"])
    return task


@transaction.atomic
def create_co_order_from_restock_suggestion(
    restock_suggestion: RestockSuggestion,
) -> COrder | None:
    """Convert one approved suggestion into a customer order."""
    client = restock_suggestion.client
    items = list(
        restock_suggestion.items.filter(is_active=True)
        .select_related("product", "product__parent")
        .order_by("ordering", "id")
    )
    # Lines saved before their product existed may resolve now via Toast id.
    products_by_toast_id: dict[str, Product] | None = None
    matched_ids: set[int] = set()
    resolved: list[tuple[RestockSuggestionItem, Product | None]] = []
    for item in items:
        product = item.product
        if product is None and item.toast_product_identifier:
            if products_by_toast_id is None:
                products_by_toast_id = _client_products_by_toast_id(client.pk)
            product = products_by_toast_id.get(
                item.toast_product_identifier.strip().casefold()
            )
        if product is not None:
            matched_ids.add(product.pk)
        resolved.append((item, product))

    # PostgreSQL does not allow SELECT FOR UPDATE with DISTINCT. Resolve first,
    # then lock only the matched Product rows in a stable order.
    locked: dict[int, Product] = {}
    if matched_ids:
        locked = {
            product.pk: product
            for product in Product.objects.select_for_update(of=("self",))
            .select_related("parent")
            .filter(pk__in=matched_ids)
            .order_by("pk")
        }

    quantities_by_product: dict[int, int] = defaultdict(int)
    products_by_id: dict[int, Product] = {}
    unmatched_items: list[dict] = []
    for item, product in resolved:
        accepted = int(item.quantity_accepted or 0)
        if product is None:
            custom_item = CustomItemSchema(
                name=str(item.product_name or item.toast_product_identifier),
                quantity=accepted,
            )
            unmatched_items.append(custom_item.model_dump(exclude_none=True))
            continue
        product = locked.get(product.pk, product)
        if message := _minimum_order_quantity_message(product, accepted):
            raise ValidationError({"items": [message]})
        quantities_by_product[product.pk] += accepted
        products_by_id[product.pk] = product
    if not quantities_by_product and not unmatched_items:
        return None

    corder = COrder(
        client=client,
        order_date=timezone.localdate(),
        custom_items=unmatched_items,
        is_restock_order=True,
    )
    corder.save()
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
    _create_restock_task_for_order(corder, week_date=restock_suggestion.date)
    return corder


def create_restock_order_task_from_co(order: COrder) -> Task:
    return _create_restock_task_for_order(order, week_date=order.order_date)


def _inventory_map_for_items(items: list[RestockSuggestionItem]) -> dict[int, dict]:
    """Current on-hand / reserved snapshot for the items' products.

    ``in_hands`` is the live sum of location quantities so a stock change is
    visible even if ``Product.total_quantity`` is stale. ``reserved`` is the
    product cache after this suggestion's holds have been released.
    """
    product_ids = {item.product_id for item in items if item.product_id}
    if not product_ids:
        return {}
    products = Product.objects.filter(pk__in=product_ids).annotate(
        in_hands_quantity=Sum("inventory_locations__quantity")
    )
    return {
        product.pk: {
            "id": product.pk,
            "minimum_order_quantity": product.minimum_order_quantity,
            "in_hands_quantity": int(product.in_hands_quantity or 0),
            "reserved_quantity": int(product.reserved_quantity or 0),
            "is_active": product.is_active,
        }
        for product in products
    }


@transaction.atomic
def refresh_restock_suggestion_items(restock_suggestion: RestockSuggestion):
    """Rerun quantity calc for a pending suggestion after inventory changes.

    Releases this suggestion's location-level holds first so the old
    reservation does not mask a stock drop, then reapplies
    ``_build_suggestion_quantity`` against current on-hand and re-reserves.
    Other suggestions' holds stay in place and still reduce available stock.

    The outstanding deficit from the client's other suggestions is added back on
    top of ``quantity_sold``, exactly as at creation time, so a line that was
    approved short before is topped up here too.
    """
    from client.services.hattie_b import (
        _build_suggestion_quantity,
        get_deficit_quantity_df_for_client,
        get_deficit_quantity_for_item,
    )
    from inventory.services.reservation import (
        release_for_restock_suggestion,
        sync_restock_item_reservations,
    )

    if restock_suggestion.status not in [RestockSuggestionStatusChoices.PENDING]:
        return

    items = list(
        RestockSuggestionItem.objects.select_for_update(of=("self",))
        .select_related("product")
        .filter(restock_suggestion_id=restock_suggestion.pk)
        .order_by("ordering", "id")
    )
    if not items:
        return items

    release_for_restock_suggestion(
        restock_suggestion, note="Released before restock refresh"
    )

    matched: list[RestockSuggestionItem] = []
    for item in items:
        if (
            not item.product_id
            and item.reject_reason != RestockRejectReasonChoices.NOT_IN_SCOUT
        ):
            item.delete()
            continue
        matched.append(item)
    items = matched
    if not items:
        return items

    inventory = _inventory_map_for_items(items)
    deficit_df = get_deficit_quantity_df_for_client(
        restock_suggestion.client_id,
        exclude_restock_suggestion_id=restock_suggestion.pk,
    )

    for item in items:
        if item.reject_reason == RestockRejectReasonChoices.CLIENT_REJECTED:
            continue
        if not item.is_active and item.reject_reason not in REFRESHABLE_REJECT_REASONS:
            continue

        inventory_product = inventory.get(item.product_id) or {}
        quantity_deficit = get_deficit_quantity_for_item(
            deficit_df, restock_suggestion.client_id, item.product_id
        )
        (
            quantity_suggested,
            _quantity_reserved,
            reject_reason,
        ) = _build_suggestion_quantity(
            inventory_product,
            int(item.quantity_sold or 0),
            quantity_deficit,
        )

        if reject_reason:
            item.is_active = False
            item.quantity_suggested = 0
            item.quantity_accepted = 0
            item.reject_reason = reject_reason
        else:
            if item.reject_reason in REFRESHABLE_REJECT_REASONS:
                item.is_active = True
                item.reject_reason = ""
            item.quantity_suggested = quantity_suggested
            item.quantity_accepted = quantity_suggested
        item.save()

    sync_restock_item_reservations(items)
    return items

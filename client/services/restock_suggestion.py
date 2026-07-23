from __future__ import annotations

import os
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from environs import Env
from rest_framework.exceptions import ValidationError
from rest_framework_simplejwt.tokens import AccessToken

from client.constants import RESTOCK_LINK_MAX_AGE_SECONDS
from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.models import RestockSuggestion
from inventory.constants import MovementTypeChoices, SourceChoices
from inventory.models import InventoryLocation, Product, StockMovement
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


def build_restock_access_token(restock_suggestion) -> str:
    token = AccessToken.for_user(restock_suggestion.client)
    token.set_exp(from_time=timezone.now(), lifetime=timedelta(days=7))
    return str(token)


def build_restock_action_url(restock_suggestion, action: str) -> str:
    frontend_url = _get_frontend_url()
    token = build_restock_action_token(restock_suggestion, action)
    access_token = build_restock_access_token(restock_suggestion)
    query = urlencode(
        {
            "action": action,
            "token": token,
            "access_token": access_token,
        }
    )
    return f"{frontend_url}/restock-suggestion/{restock_suggestion.id}/?{query}"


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


def _reserved_by_product(rows: list[dict] | None) -> dict[int, int]:
    """Read reservation ownership from markers persisted on suggestion rows."""
    totals: dict[int, int] = defaultdict(int)
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        # Rows created before reservation support have no marker and therefore
        # did not contribute to Product.reserved_quantity.
        try:
            product_id = _nonnegative_integer(row.get("product_id"), "product_id")
            quantity = _nonnegative_integer(
                row.get("quantity_reserved", 0), "quantity_reserved"
            )
        except ValidationError:
            # Never let malformed legacy JSON release another suggestion's stock.
            continue
        if product_id and quantity:
            totals[product_id] += quantity
    return dict(totals)


def _product_family_ids(product_ids: set[int]) -> set[int]:
    """Return complete product trees containing any of ``product_ids``.

    Reservation counters live on the product matched by the report, while
    inventory may live on a parent, variant, or sub-variant. Locking the whole
    tree gives every reservation and approval operation the same lock order.
    """
    requested_ids = {int(product_id) for product_id in product_ids if product_id}
    if not requested_ids:
        return set()

    parents_by_id: dict[int, int | None] = {}
    frontier = set(requested_ids)
    while frontier:
        rows = list(
            Product.objects.filter(pk__in=frontier).values_list("pk", "parent_id")
        )
        frontier = set()
        for product_id, parent_id in rows:
            parents_by_id[product_id] = parent_id
            if parent_id and parent_id not in parents_by_id:
                frontier.add(parent_id)

    root_ids = {
        product_id
        for product_id, parent_id in parents_by_id.items()
        if parent_id is None or parent_id not in parents_by_id
    }
    if not root_ids:
        # Defensive fallback for malformed legacy parent cycles.
        root_ids = requested_ids & set(parents_by_id)
    family_ids = set(root_ids)
    frontier = set(root_ids)
    while frontier:
        child_ids = set(
            Product.objects.filter(parent_id__in=frontier).values_list("pk", flat=True)
        )
        child_ids -= family_ids
        family_ids.update(child_ids)
        frontier = child_ids
    return family_ids


@transaction.atomic
def synchronize_restock_reservations(
    restock_suggestion: RestockSuggestion,
    *,
    previous_items: list[dict] | None = None,
    creating: bool = False,
    release: bool = False,
) -> list[dict]:
    """Reserve, edit, or release the stock represented by one suggestion."""
    current_rows = [
        dict(row) if isinstance(row, dict) else {}
        for row in (restock_suggestion.items or [])
    ]
    previous_totals = _reserved_by_product(previous_items or [])
    resolved, products_by_id = _resolve_restock_rows(
        restock_suggestion,
        current_rows,
        lock_products=False,
    )
    # Current matches are tenant-scoped by _resolve_restock_rows. Previous IDs
    # are trusted persisted reservation markers and must be locked exactly so a
    # product reassignment cannot strand (or redirect) the old reservation.
    all_product_ids = set(previous_totals) | set(products_by_id)
    family_ids = _product_family_ids(all_product_ids)
    locked_products_by_id = {
        product.pk: product
        for product in Product.objects.select_for_update()
        .filter(pk__in=family_ids)
        .order_by("pk")
    }
    resolved = [
        (index, row, locked_products_by_id.get(product.pk) if product else None)
        for index, row, product in resolved
    ]

    desired_totals: dict[int, int] = defaultdict(int)
    desired_by_index: dict[int, int] = {}
    for index, row, product in resolved:
        if product is None or release:
            desired_by_index[index] = 0
            continue

        if creating:
            sold_quantity = _nonnegative_integer(
                row.get("quantity_sold", 0), "quantity_sold"
            )
            suggested_quantity = max(
                int(product.minimum_order_quantity or 0),
                sold_quantity,
            )
            row["quantity_sold"] = sold_quantity
            row["quantity_suggested"] = suggested_quantity
            row["quantity_accepted"] = suggested_quantity
            current_rows[index] = row
            desired_quantity = suggested_quantity
        else:
            accepted_value = row.get("quantity_accepted")
            if accepted_value is None:
                accepted_value = row.get("quantity_suggested", 0)
            desired_quantity = _nonnegative_integer(accepted_value, "quantity_accepted")
            if message := _minimum_order_quantity_message(product, desired_quantity):
                raise ValidationError({"items": [message]})
            row["quantity_accepted"] = desired_quantity
            current_rows[index] = row

        desired_by_index[index] = desired_quantity
        desired_totals[product.pk] += desired_quantity

    affected_ids = set(previous_totals) | set(desired_totals)

    for product_id in sorted(affected_ids):
        product = locked_products_by_id.get(product_id)
        if product is None:
            continue
        new_reserved = (
            int(product.reserved_quantity or 0)
            - previous_totals.get(product_id, 0)
            + desired_totals.get(product_id, 0)
        )
        if new_reserved < 0:
            raise ValidationError(
                {"items": [f"Reservation total for {product.name} is inconsistent."]}
            )
        product.reserved_quantity = new_reserved
        Product.objects.filter(pk=product_id).update(
            reserved_quantity=new_reserved,
            updated_at=timezone.now(),
        )

    for index, row, product in resolved:
        reserved_for_row = desired_by_index.get(index, 0)
        row["quantity_reserved"] = reserved_for_row
        if product is not None:
            # Refreshing is unnecessary: the locked in-memory Product was updated
            # above. Quantity remains the live InventoryLocation aggregate.
            row["product_id"] = product.pk
            row["stock_quantity"] = product.quantity
            row["reserved_quantity"] = product.reserved_quantity
            row["available_quantity"] = product.available_quantity
        current_rows[index] = row

    return current_rows


def _physical_scopes(
    products_by_id: dict[int, Product],
) -> dict[int, set[int]]:
    """Map each logical product to the physical products backing its stock."""
    children_by_parent: dict[int, set[int]] = defaultdict(set)
    for product in products_by_id.values():
        if product.parent_id in products_by_id:
            children_by_parent[product.parent_id].add(product.pk)

    descendants_by_id: dict[int, set[int]] = {}

    def descendants(product_id: int) -> set[int]:
        if product_id in descendants_by_id:
            return descendants_by_id[product_id]
        result: set[int] = set()
        frontier = list(children_by_parent.get(product_id, set()))
        while frontier:
            child_id = frontier.pop()
            if child_id in result:
                continue
            result.add(child_id)
            frontier.extend(children_by_parent.get(child_id, set()))
        descendants_by_id[product_id] = result
        return result

    scopes = {}
    for product in products_by_id.values():
        product_descendants = descendants(product.pk)
        # Root products with variants are aggregate/catalogue rows in the
        # existing inventory model. Their own InventoryLocation is deliberately
        # excluded, matching Product.quantity queryset annotations. A root with
        # no variants is a physical product itself.
        if product.parent_id is None and product_descendants:
            scopes[product.pk] = product_descendants
        else:
            scopes[product.pk] = {product.pk, *product_descendants}
    return scopes


def _allocate_reserved_stock(
    *,
    products_by_id: dict[int, Product],
    physical_scopes: dict[int, set[int]],
    stock_by_product: dict[int, int],
    accepted_totals: dict[int, int],
    own_reserved_totals: dict[int, int],
) -> dict[int, int] | None:
    """Allocate approved units while leaving every other reservation feasible.

    Parent/variant reservations have overlapping stock scopes. This small
    max-flow allocation proves that all pending reservations still fit after
    approval and returns the exact physical rows to decrement.
    """
    source = ("source", 0)
    sink = ("sink", 0)
    graph: dict[tuple[str, int], list[list]] = defaultdict(list)

    def add_edge(start, end, capacity: int):
        forward = [end, len(graph[end]), int(capacity)]
        backward = [start, len(graph[start]), 0]
        graph[start].append(forward)
        graph[end].append(backward)
        return forward

    current_edges: dict[tuple[int, int], tuple[list, tuple[str, int], int]] = {}
    total_demand = 0
    demand_index = 0

    def add_demand(product_id: int, quantity: int, *, current: bool) -> None:
        nonlocal demand_index, total_demand
        if quantity <= 0:
            return
        demand_index += 1
        demand_node = ("current" if current else "reserved", demand_index)
        add_edge(source, demand_node, quantity)
        total_demand += quantity
        for physical_id in sorted(physical_scopes.get(product_id, {product_id})):
            if stock_by_product.get(physical_id, 0) <= 0:
                continue
            edge = add_edge(demand_node, ("physical", physical_id), quantity)
            if current:
                current_edges[(demand_index, physical_id)] = (
                    edge,
                    ("physical", physical_id),
                    quantity,
                )

    for product_id, product in sorted(products_by_id.items()):
        own_reserved = own_reserved_totals.get(product_id, 0)
        other_reserved = int(product.reserved_quantity or 0) - own_reserved
        if other_reserved < 0:
            raise ValidationError(
                {"items": [f"Reservation total for {product.name} is inconsistent."]}
            )
        add_demand(product_id, other_reserved, current=False)

    for product_id, accepted in sorted(accepted_totals.items()):
        add_demand(product_id, accepted, current=True)

    for physical_id, stock in sorted(stock_by_product.items()):
        if stock > 0:
            add_edge(("physical", physical_id), sink, stock)

    flow = 0
    while True:
        levels = {source: 0}
        queue = [source]
        for node in queue:
            for target, _, capacity in graph[node]:
                if capacity > 0 and target not in levels:
                    levels[target] = levels[node] + 1
                    queue.append(target)
        if sink not in levels:
            break

        next_edge: dict[tuple[str, int], int] = defaultdict(int)

        def push(node, available: int) -> int:
            if node == sink:
                return available
            while next_edge[node] < len(graph[node]):
                edge = graph[node][next_edge[node]]
                target, reverse_index, capacity = edge
                if capacity > 0 and levels.get(target) == levels[node] + 1:
                    sent = push(target, min(available, capacity))
                    if sent:
                        edge[2] -= sent
                        graph[target][reverse_index][2] += sent
                        return sent
                next_edge[node] += 1
            return 0

        while pushed := push(source, total_demand - flow):
            flow += pushed

    if flow != total_demand:
        return None

    allocations: dict[int, int] = defaultdict(int)
    for edge, physical_node, initial_capacity in current_edges.values():
        used = initial_capacity - edge[2]
        if used:
            allocations[physical_node[1]] += used
    return dict(allocations)


def _consume_locked_product_locations(
    product: Product,
    quantity: int,
    locations: list[InventoryLocation],
) -> None:
    quantity_before = sum(int(entry.quantity or 0) for entry in locations)
    if quantity > quantity_before:
        raise ValidationError({"items": [f"Insufficient stock for {product.name}."]})

    movement_changes = []
    remaining = quantity
    for location in locations:
        decrement = min(int(location.quantity or 0), remaining)
        remaining -= decrement
        # StockMovement treats omitted locations as removals, so include every
        # existing location even when this movement takes zero units from it.
        movement_changes.append(
            InventoryLocation(
                product=product,
                location=location.location,
                client=location.client,
                quantity_delta=-decrement,
                shopify_integration=location.shopify_integration,
            )
        )

    StockMovement(
        product=product,
        movement_type=MovementTypeChoices.SHIPMENT_OUT,
        source=SourceChoices.SYSTEM,
        note="Approved client restock suggestion",
        quantity_before=quantity_before,
        quantity_delta=-quantity,
        quantity_after=quantity_before - quantity,
        location_changes=movement_changes,
    ).save()


@transaction.atomic
def consume_restock_suggestion_inventory(
    restock_suggestion: RestockSuggestion,
) -> None:
    """Convert this suggestion's accepted reservation into shipped stock."""
    resolved, _ = _resolve_restock_rows(
        restock_suggestion,
        restock_suggestion.items,
        lock_products=False,
    )
    matched_ids = {product.pk for _, _, product in resolved if product is not None}
    family_ids = _product_family_ids(matched_ids)
    products_by_id = {
        product.pk: product
        for product in Product.objects.select_for_update()
        .filter(pk__in=family_ids)
        .order_by("pk")
    }
    tenant_product_ids = _client_product_ids(restock_suggestion.client_id, matched_ids)
    resolved = [
        (
            index,
            row,
            products_by_id.get(product.pk)
            if product is not None and product.pk in tenant_product_ids
            else None,
        )
        for index, row, product in resolved
    ]

    accepted_totals: dict[int, int] = defaultdict(int)
    own_reserved_totals: dict[int, int] = defaultdict(int)
    for _, row, product in resolved:
        if product is None:
            continue
        accepted = _nonnegative_integer(
            row.get("quantity_accepted", row.get("quantity_suggested", 0)),
            "quantity_accepted",
        )
        if message := _minimum_order_quantity_message(product, accepted):
            raise ValidationError({"items": [message]})
        accepted_totals[product.pk] += accepted
        own_reserved_totals[product.pk] += _nonnegative_integer(
            row.get("quantity_reserved", 0), "quantity_reserved"
        )

    locations = list(
        InventoryLocation.objects.select_for_update()
        .filter(product_id__in=family_ids)
        .select_related("location")
        .order_by("product_id", "location_id", "pk")
    )
    locations_by_product: dict[int, list[InventoryLocation]] = defaultdict(list)
    for location in locations:
        locations_by_product[location.product_id].append(location)
    stock_by_product = {
        product_id: sum(int(location.quantity or 0) for location in product_locations)
        for product_id, product_locations in locations_by_product.items()
    }

    allocations = _allocate_reserved_stock(
        products_by_id=products_by_id,
        physical_scopes=_physical_scopes(products_by_id),
        stock_by_product=stock_by_product,
        accepted_totals=dict(accepted_totals),
        own_reserved_totals=dict(own_reserved_totals),
    )
    if allocations is None:
        product_names = ", ".join(
            products_by_id[product_id].name for product_id in accepted_totals
        )
        raise ValidationError(
            {
                "items": [
                    "Insufficient available stock for "
                    f"{product_names}; some inventory is reserved by other suggestions."
                ]
            }
        )

    for physical_id, quantity in sorted(allocations.items()):
        _consume_locked_product_locations(
            products_by_id[physical_id],
            quantity,
            locations_by_product.get(physical_id, []),
        )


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

    if not quantities_by_product:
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

    task = Task.objects.create(
        project=restock_project,
        name=f"Restock: {client.name}-{restock_suggestion.date}",
        description="",
        assignee=client,
    )

    corder = COrder(
        client=client,
        order_date=timezone.now(),
        task=task,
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

from __future__ import annotations

import datetime
import logging
from decimal import Decimal
from typing import Iterable, Literal

import pandas as pd
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from client.constants import (
    RestockRejectReasonChoices,
    RestockSuggestionStatusChoices,
)
from client.lookups import get_hattie_b_company_id
from client.models import RestockSuggestion, RestockSuggestionItem
from inventory.models import FinishedProduct
from user.models import ClientUser

logger = logging.getLogger(__name__)
company_id = get_hattie_b_company_id()

SHOPIFY_HBS_STORE_CODE = "hattie-bs-online-shop"
STORE_MAP = {
    "1": "Midtown",
    "2": "Charlotte",
    "3": "Birmingham",
    "4": "Melrose",
    "5": "Atlanta East",
    "6": "Memphis",
    "7": "Lower Broad",
    "8": "Atlanta West",
    "10": "Franklin",
    "11": "Austin",
    "12": "Dallas",
    "13": "Huntsville",
    "14": "Austin - Domain",
    "15": "Chicago - Wrigleyville",
    "16": "East Nashville",
    "17": "Plano",
    "18": "Auburn",
    "19": "Chicago - River North",
    "20": "Knoxville - UT",
    "21": "Chicago - Wicker Park",
    "22": "Chattanooga",
}


def get_clients_mapped_by_toast_store_identifier():
    """
    Returns a dictionary of toast store identifiers mapped to client user ids.
        i.e. {
                'Toast Store Identifier': 'Client User ID',
            },
            ...
    """

    clients = ClientUser.objects.filter(
        company_id=company_id,
        additional_info__toast_store_identifier__in=STORE_MAP.values(),
    ).values("id", toast_store_identifier=F("additional_info__toast_store_identifier"))
    clients_mapped_by_toast_store_identifier = {
        i["toast_store_identifier"]: i["id"] for i in clients
    }
    return clients_mapped_by_toast_store_identifier


def get_products_in_inventory(
    toast_product_identifiers: Iterable[str] = [],
    product_ids: Iterable[int] = [],
    by_key: Literal[
        "toast_product_identifier", "product_id"
    ] = "toast_product_identifier",
) -> dict:
    """Look up Hattie B finished products by Toast product identifier.

    Filters company-scoped ``FinishedProduct`` rows whose
    ``additional_info.toast_product_identifier`` appears in
    ``mapped_products`` keys (typically ItemName values from a PMIX file).

    Args:
        mapped_products: Mapping keyed by Toast product identifier (e.g. from
            ``get_mapped_pmix_data``). Only the keys are used for the lookup.

    Returns:
        ``{toast_product_identifier: product_fields}`` where each value includes
        ``id``, ``name``, ``display_name``, ``image``, ``unit_cost``,
        ``unit_price``, ``minimum_order_quantity``, ``reserved_quantity``, and
        ``in_hands_quantity`` (sum of inventory-location quantities).

    Note:
        If multiple products share the same toast identifier, the last row wins.
    """

    q = Q()

    if product_ids:
        q |= Q(id__in=product_ids)
    if toast_product_identifiers:
        q |= Q(additional_info__toast_product_identifier__in=toast_product_identifiers)

    products_in_inventory = (
        FinishedProduct.objects.filter(
            Q(company_id=company_id) | Q(client__company_id=company_id)
        )
        .filter(q)
        .values(
            "id",
            "minimum_order_quantity",
            "unit_cost",
            "unit_price",
            "name",
            "display_name",
            "image",
            "reserved_quantity",
            "is_active",
            toast_product_identifier=F("additional_info__toast_product_identifier"),
        )
        .annotate(in_hands_quantity=Sum("inventory_locations__quantity"))
    )
    if by_key == "toast_product_identifier":
        return {i.pop("toast_product_identifier"): {**i} for i in products_in_inventory}
    elif by_key == "product_id":
        return {i.pop("id"): {**i} for i in products_in_inventory}
    return {}


def _quantity_value(value) -> float:
    """Coerce a PMIX quantity to float for sorting; NaN/None/invalid → 0."""
    if pd.isna(value):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _money_value(value) -> Decimal:
    """Coerce a PMIX gross amount to a 2dp ``Decimal``; NaN/None/invalid → 0."""
    return Decimal(str(round(_quantity_value(value), 2)))


def _new_item(**fields) -> RestockSuggestionItem:
    """Build an unsaved ``RestockSuggestionItem`` used as the in-memory line.

    ``quantity_accepted`` mirrors ``quantity_suggested`` unless given, matching
    the API contract. Lines are validated with ``full_clean`` and persisted in
    ``create_restock_suggestions_from_pmix_data``.
    """
    fields.setdefault("quantity_accepted", fields.get("quantity_suggested") or 0)
    return RestockSuggestionItem(**fields)


def get_mapped_pmix_data(df: pd.DataFrame, skip_items: list[str] | None = None) -> dict:
    """Parse a Toast PMIX DataFrame into per-product, per-store sales stats.

    Expects columns ``ItemName`` plus ``{code}_Gross`` / ``{code}_Qty`` for each
    store code in ``STORE_MAP`` that is present in the file. Store names in the
    result are the Toast store identifiers from ``STORE_MAP`` (e.g. ``Midtown``).

    Within each product, stores are ordered by quantity sold descending so
    higher-volume stores are processed first when building restock suggestions
    (and reserving inventory for that product).

    Args:
        df: Toast PMIX export as a pandas DataFrame.
        skip_items: Exact ItemName values to exclude. Matching is case-sensitive.

    Returns:
        ``{
            item_name: {
                store_name: {"gross": ..., "quantity": ...},
                ...
            },
            ...
        }``
        Only store codes that have both Gross and Qty columns are included.
    """
    skip_items = skip_items or []

    store_codes = [
        code
        for code in STORE_MAP
        if f"{code}_Gross" in df.columns and f"{code}_Qty" in df.columns
    ]

    result = {}
    for _, row in df.iterrows():
        name = row["ItemName"]
        if pd.isna(name):
            continue
        name = str(name).strip()

        if not name or name.lower() == "nan" or name in skip_items:
            continue

        result[name] = {
            STORE_MAP.get(code): {
                "gross": (row[f"{code}_Gross"]),
                "quantity": (row[f"{code}_Qty"]),
            }
            for code in store_codes
        }

    return {
        name: dict(
            sorted(
                stores.items(),
                key=lambda item: _quantity_value(item[1].get("quantity")),
                reverse=True,
            )
        )
        for name, stores in result.items()
    }


def _build_suggestion_quantity(
    inventory_product: dict,
    qty: int,
    quantity_deficit: int | float | None = 0,
) -> tuple[int, int | None, str]:
    """Compute suggested restock qty and reserve in-memory stock across stores.

    Adds the outstanding deficit to ``qty``, applies MOQ, then caps by remaining
    available (``in_hands_quantity - reserved_quantity``) when the product is
    matched in inventory. Always reserves the final suggested amount so later
    stores see what's left.

    Returns:
        ``(quantity_suggested, quantity_reserved, reject_reason)``.
        ``reject_reason`` is empty when the line stands; otherwise it is
        ``discontinued`` (matched product is inactive), ``overstock`` (negative
        deficit) or ``out_of_stock`` (no remaining available quantity), and both
        quantities come back as ``0``/``None`` with no reservation taken.
        Unmatched products (no inventory id) return sold/MOQ qty with
        ``quantity_reserved=None``.
    """
    matched = bool(inventory_product.get("id"))

    if not inventory_product.get("is_active", True):
        return 0, None, RestockRejectReasonChoices.DISCONTINUED

    deficit = (
        0
        if quantity_deficit is None or pd.isna(quantity_deficit)
        else int(quantity_deficit)
    )
    if deficit < 0:
        return 0, None, RestockRejectReasonChoices.OVERSTOCK

    quantity_suggested = int(qty) + deficit

    if inv_moq := inventory_product.get("minimum_order_quantity"):
        if quantity_suggested < inv_moq:
            quantity_suggested = int(inv_moq)

    if not matched:
        return quantity_suggested, None, ""

    in_hands = int(inventory_product.get("in_hands_quantity") or 0)
    reserved = int(inventory_product.get("reserved_quantity") or 0)
    available = max(0, in_hands - reserved)

    if available <= 0:
        return 0, None, RestockRejectReasonChoices.OUT_OF_STOCK

    quantity_suggested = min(quantity_suggested, available)
    inventory_product["reserved_quantity"] = reserved + quantity_suggested
    return quantity_suggested, quantity_suggested, ""


def build_restock_suggestions_for_deficit_data(
    deficit_df: pd.DataFrame,
) -> list[RestockSuggestionItem]:
    from client.services.hattie_b import get_products_in_inventory

    deficit_df.dropna(subset=["product_id"], inplace=True)

    products_in_inventory = get_products_in_inventory(
        product_ids=deficit_df["product_id"].tolist(), by_key="product_id"
    )
    result: list[RestockSuggestionItem] = []

    for i in deficit_df.to_dict(orient="records"):
        if i.get("deficit", 0) > 0:
            inventory_product = products_in_inventory.get(i.get("product_id"), {})
            if i.get("product_id") in products_in_inventory:
                (
                    quantity_suggested,
                    _quantity_reserved,
                    reject_reason,
                ) = _build_suggestion_quantity(
                    inventory_product,
                    0,
                    i.get("deficit", 0),
                )
                # A reason here means discontinued or out of stock: neither is
                # ever re-suggested from deficit.
                if not reject_reason and quantity_suggested > 0:
                    result.append(
                        _new_item(
                            toast_product_identifier=i.get(
                                "toast_product_identifier", ""
                            ),
                            quantity_suggested=int(quantity_suggested),
                            product_id=int(i["product_id"]),
                            product_name=inventory_product.get("name") or "",
                            quantity_sold=0,
                        )
                    )
    return result


def build_restock_suggestions_for_current_data(
    df: pd.DataFrame,
    deficit_df: pd.DataFrame | None = None,
    skipped_toast_product_identifiers: list[str] = [],
) -> dict[int, list[RestockSuggestionItem]]:
    """
    Returns a dictionary of client user ids mapped to unsaved
    ``RestockSuggestionItem`` lines built from the PMIX sales for that store.
    Product enrichment happens later in
    ``load_compound_restock_suggestions_with_product_information``.
    """
    mapped_products = get_mapped_pmix_data(df, skipped_toast_product_identifiers)

    clients_mapped_by_toast_store_identifier = (
        get_clients_mapped_by_toast_store_identifier()
    )

    by_store: dict[int, list[RestockSuggestionItem]] = {}
    for item_name, stores in mapped_products.items():
        for store_name, stats in stores.items():
            if (
                store_name is None
                or store_name not in clients_mapped_by_toast_store_identifier
            ):
                continue
            qty = stats.get("quantity")

            if pd.isna(qty) or qty <= 0:
                continue
            qty = int(qty)
            suggestion_data = _new_item(
                toast_product_identifier=item_name,
                quantity_sold=qty,
                gross_amount=_money_value(stats.get("gross")),
                quantity_suggested=qty,
                quantity_accepted=qty,
            )
            by_store.setdefault(
                (clients_mapped_by_toast_store_identifier.get(store_name)), []
            ).append(suggestion_data)

    return by_store


def load_compound_restock_suggestions_with_product_information(
    compound_restock_suggestions: dict[int, list[RestockSuggestionItem]],
) -> dict[int, list[RestockSuggestionItem]]:
    """Enrich unsaved lines with Scout product data and final quantities.

    Lines are mutated in place. Unmatched lines are kept as inactive
    ``not_in_scout``; inactive Scout products become ``discontinued``.
    """
    toast_product_identifiers = set(
        item.toast_product_identifier.strip()
        for items in compound_restock_suggestions.values()
        for item in items
    )
    mapped_products_by_toast_product_identifier = get_products_in_inventory(
        toast_product_identifiers
    )

    result: dict[int, list[RestockSuggestionItem]] = {}
    for client_id, items in compound_restock_suggestions.items():
        enriched: list[RestockSuggestionItem] = []

        deficit_df_for_client = get_deficit_quantity_df_for_client(client_id)

        for item in items:
            toast_product_identifier = item.toast_product_identifier.strip()
            matched_product = mapped_products_by_toast_product_identifier.get(
                toast_product_identifier, {}
            )
            if not matched_product.get("id"):
                # Product does not exist in Scout: keep the line so the reason
                # is visible, but never suggest or reserve anything for it.
                item.is_active = False
                item.reject_reason = RestockRejectReasonChoices.NOT_IN_SCOUT
                item.product_id = None
                item.product_name = toast_product_identifier
                item.quantity_suggested = 0
                item.quantity_accepted = 0
                enriched.append(item)
                continue

            # Consume the deficit row even for discontinued products so the
            # deficit pass below does not re-suggest them.
            quantity_deficit_for_old_rs = get_deficit_quantity_for_item(
                deficit_df_for_client, client_id, matched_product.get("id")
            )

            (
                quantity_suggested,
                _quantity_reserved,
                reject_reason,
            ) = _build_suggestion_quantity(
                matched_product,
                int(item.quantity_suggested or 0),
                quantity_deficit_for_old_rs,
            )
            if reject_reason:
                item.is_active = False
                item.reject_reason = reject_reason

            item.product_id = matched_product.get("id")
            item.product_name = (
                matched_product.get("display_name") or matched_product.get("name") or ""
            )
            item.image = matched_product.get("image") or None
            item.minimum_order_quantity = int(
                matched_product.get("minimum_order_quantity") or 0
            )
            item.quantity_suggested = int(quantity_suggested or 0)
            item.quantity_accepted = item.quantity_suggested
            enriched.append(item)

        deficit_suggestions = build_restock_suggestions_for_deficit_data(
            deficit_df_for_client
        )

        if deficit_suggestions:
            enriched.extend(deficit_suggestions)

        if enriched:
            result[client_id] = enriched

    return result


DEFICIT_DF_COLUMNS = [
    "client_id",
    "toast_product_identifier",
    "quantity_sold_all",
    "product_id",
    "product_name",
    "quantity_accepted_approved",
    "deficit",
]


def get_deficit_quantity_df_for_client(
    client_id: int | None = None,
    exclude_restock_suggestion_id: int | None = None,
):
    q = Q(restock_suggestion__client_id=client_id) if client_id else Q()
    if exclude_restock_suggestion_id:
        # Used when refreshing a suggestion so its own sold quantities are not
        # counted inside the deficit that gets added back to them.
        q &= ~Q(restock_suggestion_id=exclude_restock_suggestion_id)

    rows = []
    for item in (
        RestockSuggestionItem.objects.filter(q)
        .values(
            "restock_suggestion__client_id",
            "restock_suggestion__status",
            "toast_product_identifier",
            "product_id",
            "product_name",
            "quantity_sold",
            "quantity_accepted",
        )
        .order_by("restock_suggestion_id", "ordering", "id")
        .iterator(chunk_size=2000)
    ):
        rows.append(
            {
                "client_id": item["restock_suggestion__client_id"],
                "status": item["restock_suggestion__status"],
                "toast_product_identifier": item["toast_product_identifier"] or "",
                "product_id": item["product_id"],
                "product_name": item["product_name"] or "",
                "quantity_sold": int(item["quantity_sold"] or 0),
                "quantity_accepted": int(item["quantity_accepted"] or 0),
            }
        )

    if not rows:
        return pd.DataFrame(columns=DEFICIT_DF_COLUMNS)

    df = pd.DataFrame(rows)
    df["product_id"] = pd.to_numeric(df["product_id"], errors="coerce").astype("Int64")
    df.dropna(subset=["product_id"], inplace=True)
    if df.empty:
        return pd.DataFrame(columns=DEFICIT_DF_COLUMNS)

    sold = df.groupby(["client_id", "product_id"], as_index=False).agg(
        quantity_sold_all=("quantity_sold", "sum"),
        toast_product_identifier=("toast_product_identifier", "first"),
        product_name=("product_name", "first"),
    )

    accepted = (
        df[df["status"] == RestockSuggestionStatusChoices.APPROVED]
        .groupby(["client_id", "product_id"], as_index=False)
        .agg(quantity_accepted_approved=("quantity_accepted", "sum"))
    )

    deficit_df = sold.merge(
        accepted,
        on=["client_id", "product_id"],
        how="left",
    )
    deficit_df["quantity_accepted_approved"] = (
        deficit_df["quantity_accepted_approved"].fillna(0).astype(int)
    )
    deficit_df["deficit"] = (
        deficit_df["quantity_sold_all"] - deficit_df["quantity_accepted_approved"]
    )
    return deficit_df.sort_values(["client_id", "deficit"], ascending=[True, False])


def get_deficit_quantity_for_item(deficit_df, client_id, product_id):
    """Look up a product deficit and consume that row from ``deficit_df``.

    Finds the first row matching ``client_id`` and ``product_id``,
    returns its ``deficit``, then drops that row in place so the same deficit
    cannot be applied twice.

    Args:
        deficit_df: DataFrame from ``get_deficit_quantity_df_for_client``.
        client_id: Client user id to match.
        product_id: Inventory product id to match.

    Returns:
        The matched ``deficit`` value, or ``0`` if no row matches.
    """
    if product_id is None or pd.isna(product_id):
        return 0
    mask = (deficit_df["client_id"] == client_id) & (
        deficit_df["product_id"] == product_id
    )
    matched = deficit_df.loc[mask]
    if matched.empty:
        return 0
    value = matched["deficit"].iloc[0]
    deficit_df.drop(matched.index, inplace=True)
    return value


def create_restock_suggestions_from_pmix_data(
    df: pd.DataFrame,
    date: datetime.date = timezone.localdate(),
    skip_items: list[str] = [],
):
    """
    Create restock suggestions from a Toast PMIX DataFrame.

    Args:
        `df`: Toast PMIX export as a pandas DataFrame.
        `skip_items`: Exact ItemName values to exclude. Matching is case-sensitive.
        `load_shopify_inventory`: if True, pull Shopify inventory quantities to get the most up to date shopify inventory
    """

    from inventory.services.reservation import sync_restock_item_reservations

    restock_suggestions = []
    # Unsaved RestockSuggestionItem lines per suggestion; validated and
    # persisted once the suggestions have primary keys.
    items_by_suggestion: list[list[RestockSuggestionItem]] = []

    # WE DONT PULL SHOPIFY INVENTORY BECAUSE SCOUT IS THE SOURCE OF TRUTH
    # try:
    #     # pull Shopify inventory quantities to get the most up to date shopify inventory
    #     if load_shopify_inventory:
    #         pull_shopify_inventory_quantities(SHOPIFY_HBS_STORE_CODE)
    # except Exception as e:
    #     logger.error(f"Error pulling shopify inventory: {e}")

    new_restock_suggestions = build_restock_suggestions_for_current_data(
        df=df, skipped_toast_product_identifiers=skip_items
    )  # restock suggestions built for current data
    # old_restock_suggestions =  build_restock_suggestions_for_old_data()

    # compound_restock_suggestions = merge_restock_suggestions_for_current_and_old_data(
    #     new_restock_suggestions, old_restock_suggestions
    # )
    loaded_compound_restock_suggestions = (
        load_compound_restock_suggestions_with_product_information(
            new_restock_suggestions
        )
    )

    for client_id, items in loaded_compound_restock_suggestions.items():
        if not len(items):
            continue
        items_by_suggestion.append(items)
        restock_suggestions.append(RestockSuggestion(client_id=client_id, date=date))

    with transaction.atomic():
        restock_suggestions = RestockSuggestion.objects.bulk_create(restock_suggestions)
        item_rows: list[RestockSuggestionItem] = []
        for suggestion, items in zip(restock_suggestions, items_by_suggestion):
            for index, item in enumerate(items):
                item.restock_suggestion = suggestion
                item.ordering = index
                # Model-level validation (choices, max_length, positive ints,
                # decimal). ``product`` is excluded to avoid a lookup per line;
                # ids already come from the inventory query.
                item.full_clean(
                    exclude=["restock_suggestion", "product"], validate_unique=False
                )
                item_rows.append(item)
        item_rows = RestockSuggestionItem.objects.bulk_create(item_rows)
        # Hold stock per line at InventoryLocation level (capped at what is
        # actually available; quantity_reserved is derived from those rows).
        sync_restock_item_reservations(item_rows)
        logger.info(
            "Created %s restock suggestions with %s items",
            len(restock_suggestions),
            len(item_rows),
        )

    return restock_suggestions


def create_restock_suggestions_from_pmix_csv(
    csv_file, date: datetime.date, skip_items: list[str] = []
):
    df = pd.read_csv(csv_file)
    return create_restock_suggestions_from_pmix_data(
        df, date=date, skip_items=skip_items
    )

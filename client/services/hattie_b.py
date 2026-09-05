from __future__ import annotations

import datetime
import logging
import os
from collections import defaultdict
from typing import Iterable, Literal

import pandas as pd
from django.db import transaction
from django.db.models import F, Q, Sum, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from client.constants import RestockSuggestionStatusChoices
from client.lookups import get_hattie_b_company_id
from client.models import RestockSuggestion
from client.schemas import RestockSuggestionItem, RestockSuggestionItemList
from inventory.models import FinishedProduct
from inventory.services.shopify_pull_inventory import pull_shopify_inventory_quantities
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
        FinishedProduct.objects.filter(is_active=True)
        .filter(Q(company_id=company_id) | Q(client__company_id=company_id))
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
    inventory_product: dict, qty: int
) -> tuple[int | None, int | None]:
    """Compute suggested restock qty and reserve in-memory stock across stores.

    Applies MOQ first, then caps by remaining available
    (``in_hands_quantity - reserved_quantity``) when the product is matched in
    inventory. Always reserves the final suggested amount so later stores see
    what's left.

    Returns:
        ``(quantity_suggested, quantity_reserved)``. ``quantity_suggested`` is
        ``None`` when matched inventory has no remaining available quantity
        (caller should skip the store line). Unmatched products (no inventory
        id) return sold/MOQ qty with ``quantity_reserved=None``.
    """
    quantity_suggested = int(qty)

    if inv_moq := inventory_product.get("minimum_order_quantity"):
        if quantity_suggested < inv_moq:
            quantity_suggested = int(inv_moq)

    if not inventory_product.get("id"):
        return quantity_suggested, None

    in_hands = int(inventory_product.get("in_hands_quantity") or 0)
    reserved = int(inventory_product.get("reserved_quantity") or 0)
    available = max(0, in_hands - reserved)

    if available <= 0:
        return None, None

    quantity_suggested = min(quantity_suggested, available)
    inventory_product["reserved_quantity"] = reserved + quantity_suggested
    return quantity_suggested, quantity_suggested


def build_restock_suggestions_for_deficit_data(deficit_df: pd.DataFrame):
    from client.schemas import RestockSuggestionItem
    from client.services.hattie_b import get_products_in_inventory

    deficit_df.dropna(subset=["product_id"], inplace=True)

    products_in_inventory = get_products_in_inventory(
        product_ids=deficit_df["product_id"].tolist(), by_key="product_id"
    )
    result = []

    for i in deficit_df.to_dict(orient="records"):
        if i.get("deficit", 0) > 0:
            inventory_product = products_in_inventory.get(i.get("product_id"), {})
            if i.get("product_id") in products_in_inventory:
                quantity_suggested, quantity_reserved = _build_suggestion_quantity(
                    inventory_product,
                    i.get("deficit", 0),
                )
                if quantity_suggested is not None and quantity_suggested > 0:
                    result.append(
                        RestockSuggestionItem(
                            toast_product_identifier=i.get(
                                "toast_product_identifier", ""
                            ),
                            quantity_suggested=quantity_suggested,
                            product_id=i.get("product_id"),
                            product_name=inventory_product.get("name", ""),
                            quantity_sold=0,
                            quantity_reserved=quantity_reserved,
                        )
                    )
    return result


def build_restock_suggestions_for_current_data(
    df: pd.DataFrame,
    deficit_df: pd.DataFrame | None = None,
    skipped_toast_product_identifiers: list[str] = [],
):
    """
    Returns a dictionary of client user ids mapped to a dictionary of product information.
    i.e. {
        'Client ID': {
            'Toast Product Identifier': {
                'id': '1',
                'minimum_order_quantity': '100',
                'unit_cost': '100',
                'unit_price': '100'
            }
        }
    }
    """
    mapped_products = get_mapped_pmix_data(df, skipped_toast_product_identifiers)

    clients_mapped_by_toast_store_identifier = (
        get_clients_mapped_by_toast_store_identifier()
    )

    by_store = {}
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
            suggestion_data = RestockSuggestionItem(
                toast_product_identifier=item_name,
                quantity_sold=qty,
                gross_amount=stats.get("gross"),
                quantity_suggested=qty,
                quantity_accepted=qty,
            )
            by_store.setdefault(
                (clients_mapped_by_toast_store_identifier.get(store_name)), []
            ).append(suggestion_data)

    return by_store


def load_compound_restock_suggestions_with_product_information(
    compound_restock_suggestions: dict[int, RestockSuggestionItemList],
):
    toast_product_identifiers = set(
        item.toast_product_identifier.strip()
        for items in compound_restock_suggestions.values()
        for item in items
    )
    mapped_products_by_toast_product_identifier = get_products_in_inventory(
        toast_product_identifiers
    )

    result: dict[int, RestockSuggestionItemList] = {}
    for client_id, items in compound_restock_suggestions.items():
        enriched = []

        deficit_df_for_client = get_deficit_quantity_df_for_client(client_id)

        for item in items:
            toast_product_identifier = item.toast_product_identifier.strip()
            if (
                toast_product_identifier
                not in mapped_products_by_toast_product_identifier
            ):
                enriched.append(item.model_copy(deep=True))
                continue

            matched_product = mapped_products_by_toast_product_identifier[
                toast_product_identifier
            ]
            # quantity_suggested, quantity_reserved = _build_suggestion_quantity(
            #     matched_product,
            #     item.quantity_suggested,
            # )
            # if quantity_suggested is None:
            #     continue

            quantity_deficit_for_old_rs = get_deficit_quantity_for_item(
                deficit_df_for_client, client_id, toast_product_identifier
            )

            copy = item.model_copy(deep=True)
            quantity_suggested = copy.quantity_suggested
            quantity_reserved = 0

            if quantity_deficit_for_old_rs is not None:
                if quantity_deficit_for_old_rs < 0:
                    copy.is_active = False
                    copy.reject_reason = "overstock"
                    quantity_suggested = 0
                else:
                    quantity_suggested = (
                        copy.quantity_suggested + quantity_deficit_for_old_rs
                    )

            if copy.is_active:
                quantity_suggested, quantity_reserved = _build_suggestion_quantity(
                    matched_product,
                    quantity_suggested,
                )
                if quantity_suggested is None:
                    copy.is_active = False
                    copy.quantity_reserved = 0
                    copy.reject_reason = "out_of_stock"

            copy.product_id = matched_product.get("id")
            copy.product_name = matched_product.get(
                "display_name"
            ) or matched_product.get("name")
            copy.image = matched_product.get("image")
            copy.minimum_order_quantity = matched_product.get("minimum_order_quantity")
            accepted = 0 if quantity_suggested is None else quantity_suggested
            copy.quantity_suggested = quantity_suggested
            copy.quantity_reserved = quantity_reserved
            copy.quantity_accepted = accepted
            copy.gross_amount = item.gross_amount
            enriched.append(copy)

        deficit_suggestions = build_restock_suggestions_for_deficit_data(
            deficit_df_for_client
        )

        if deficit_suggestions:
            enriched.extend(deficit_suggestions)

        if enriched:
            result[client_id] = RestockSuggestionItemList(enriched)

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


def get_deficit_quantity_df_for_client(client_id: int | None = None):
    q = Q(client_id=client_id) if client_id else Q()

    rows = []
    for rs in RestockSuggestion.objects.filter(q).values(
        "items", "client_id", "status"
    ):
        for item in rs["items"] or []:
            rows.append(
                {
                    "client_id": rs["client_id"],
                    "status": rs["status"],
                    "toast_product_identifier": item.get("toast_product_identifier")
                    or "",
                    "product_id": item.get("product_id"),
                    "product_name": item.get("product_name") or "",
                    "quantity_sold": int(item.get("quantity_sold") or 0),
                    "quantity_accepted": int(item.get("quantity_accepted") or 0),
                }
            )

    if not rows:
        return pd.DataFrame(columns=DEFICIT_DF_COLUMNS)

    df = pd.DataFrame(rows)
    df["product_id"] = pd.to_numeric(df["product_id"], errors="coerce").astype("Int64")

    sold = df.groupby(["client_id", "toast_product_identifier"], as_index=False).agg(
        quantity_sold_all=("quantity_sold", "sum"),
        product_id=("product_id", "first"),
        product_name=("product_name", "first"),
    )

    accepted = (
        df[df["status"] == RestockSuggestionStatusChoices.APPROVED]
        .groupby(["client_id", "toast_product_identifier"], as_index=False)
        .agg(quantity_accepted_approved=("quantity_accepted", "sum"))
    )

    deficit_df = sold.merge(
        accepted,
        on=["client_id", "toast_product_identifier"],
        how="left",
    )
    deficit_df["quantity_accepted_approved"] = (
        deficit_df["quantity_accepted_approved"].fillna(0).astype(int)
    )
    deficit_df["deficit"] = (
        deficit_df["quantity_sold_all"] - deficit_df["quantity_accepted_approved"]
    )
    return deficit_df.sort_values(["client_id", "deficit"], ascending=[True, False])


def get_deficit_quantity_for_item(deficit_df, client_id, toast_product_identifier):
    """Look up a product deficit and consume that row from ``deficit_df``.

    Finds the first row matching ``client_id`` and ``toast_product_identifier``,
    returns its ``deficit``, then drops that row in place so the same deficit
    cannot be applied twice.

    Args:
        deficit_df: DataFrame from ``get_deficit_quantity_df_for_client``.
        client_id: Client user id to match.
        toast_product_identifier: Toast product identifier to match.

    Returns:
        The matched ``deficit`` value, or ``0`` if no row matches.
    """
    mask = (deficit_df["client_id"] == client_id) & (
        deficit_df["toast_product_identifier"] == toast_product_identifier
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

    from inventory.services.reservation import set_reserved_quantity

    restock_suggestions = []
    # Per-suggestion desired holds by product; allocated to InventoryLocation
    # rows once the suggestions have primary keys.
    desired_by_suggestion: list[dict[int, int]] = []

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
        desired: dict[int, int] = defaultdict(int)
        for item in items:
            if item.is_active and item.product_id and item.quantity_reserved:
                desired[int(item.product_id)] += int(item.quantity_reserved)
            else:
                item.quantity_reserved = 0
        desired_by_suggestion.append(dict(desired))
        restock_suggestions.append(
            RestockSuggestion(
                client_id=client_id,
                items=items.model_dump(),
                date=date,
            )
        )

    with transaction.atomic():
        restock_suggestions = RestockSuggestion.objects.bulk_create(restock_suggestions)
        to_update: list[RestockSuggestion] = []
        for suggestion, desired in zip(restock_suggestions, desired_by_suggestion):
            if not desired:
                continue
            allocated_by_product = {
                product_id: set_reserved_quantity(
                    product_id,
                    quantity,
                    client_id=suggestion.client_id,
                    restock_suggestion=suggestion,
                )
                for product_id, quantity in desired.items()
            }
            # Write back what was actually held at location level (may be
            # lower than requested when stock is short).
            remaining = dict(allocated_by_product)
            rows = []
            for raw in suggestion.items or []:
                row = dict(raw) if isinstance(raw, dict) else raw.model_dump()
                product_id = row.get("product_id")
                try:
                    product_id = int(product_id) if product_id else None
                except (TypeError, ValueError):
                    product_id = None
                if product_id in remaining and row.get("is_active") is not False:
                    wanted = int(row.get("quantity_reserved") or 0)
                    take = min(wanted, remaining[product_id])
                    remaining[product_id] -= take
                    row["quantity_reserved"] = take
                rows.append(row)
            suggestion.items = rows
            to_update.append(suggestion)
        if to_update:
            RestockSuggestion.objects.bulk_update(to_update, ["items"])
        logger.info(f"Created {len(restock_suggestions)} restock suggestions")

    return restock_suggestions


def create_restock_suggestions_from_pmix_csv(
    csv_file, date: datetime.date, skip_items: list[str] = []
):
    df = pd.read_csv(csv_file)
    return create_restock_suggestions_from_pmix_data(
        df, date=date, skip_items=skip_items
    )

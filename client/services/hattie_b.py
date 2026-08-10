from __future__ import annotations

import logging
import os
from collections import defaultdict

import pandas as pd
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from pydantic import BaseModel

from client.lookups import get_hattie_b_company_id
from client.models import RestockSuggestion
from client.schemas import RestockSuggestionItem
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


def get_products_in_inventory(mapped_products: dict) -> dict:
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
    products_in_inventory = (
        FinishedProduct.objects.filter(is_active=True)
        .filter(Q(company_id=company_id) | Q(client__company_id=company_id))
        .filter(
            additional_info__toast_product_identifier__in=mapped_products.keys(),
        )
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
    mapped_products_by_toast_product_identifier = {
        i.pop("toast_product_identifier"): {**i} for i in products_in_inventory
    }
    return mapped_products_by_toast_product_identifier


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


def map_products_to_stores(df: pd.DataFrame, skip_items: list[str] = []):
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
    mapped_products = get_mapped_pmix_data(df, skip_items)
    mapped_products_by_toast_product_identifier = get_products_in_inventory(
        mapped_products
    )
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

            inventory_product = mapped_products_by_toast_product_identifier.get(
                item_name, {}
            )  # if product found in inventory

            quantity_suggested, quantity_reserved = _build_suggestion_quantity(
                inventory_product, int(qty)
            )
            if quantity_suggested is None:
                continue

            suggestion_data = RestockSuggestionItem(
                toast_product_identifier=item_name,
                product_id=inventory_product.get("id"),
                product_name=inventory_product.get("display_name")
                or inventory_product.get("name")
                or item_name,
                quantity_sold=int(qty),
                quantity_suggested=quantity_suggested,
                quantity_accepted=quantity_suggested,
                image=inventory_product.get("image"),
                minimum_order_quantity=inventory_product.get("minimum_order_quantity"),
                quantity_reserved=quantity_reserved,
            )
            by_store.setdefault(
                (clients_mapped_by_toast_store_identifier.get(store_name)), []
            ).append(suggestion_data)

    return by_store


def create_restock_suggestions_from_pmix_data(
    df: pd.DataFrame, skip_items: list[str] = []
):

    reservation_deltas: dict[int, int] = defaultdict(int)
    restock_suggestions = []

    # pull Shopify inventory quantities to get the most up to date inventory

    try:
        pull_shopify_inventory_quantities(SHOPIFY_HBS_STORE_CODE)
    except Exception as e:
        logger.error(f"Error pulling shopify inventory: {e}")

    by_store = map_products_to_stores(df, skip_items)
    for client_id, items in by_store.items():
        serialized_items = []
        for item in items:
            data = item.model_dump()
            serialized_items.append(data)
            if data.get("product_id") and data.get("quantity_reserved"):
                reservation_deltas[data["product_id"]] += int(data["quantity_reserved"])
        restock_suggestions.append(
            RestockSuggestion(
                client_id=client_id,
                items=serialized_items,
                date=timezone.localdate(),
            )
        )

    with transaction.atomic():
        restock_suggestions = RestockSuggestion.objects.bulk_create(restock_suggestions)
        if reservation_deltas:
            products = list(
                FinishedProduct.objects.filter(id__in=reservation_deltas.keys())
            )
            for product in products:
                product.reserved_quantity += reservation_deltas[product.id]
            FinishedProduct.objects.bulk_update(products, ["reserved_quantity"])

    return restock_suggestions


def create_restock_suggestions_from_pmix_csv(csv_file, skip_items: list[str] = []):
    df = pd.read_csv(csv_file)
    return create_restock_suggestions_from_pmix_data(df, skip_items)

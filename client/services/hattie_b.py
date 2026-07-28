from __future__ import annotations

import os

import pandas as pd
from django.core.files.storage import default_storage
from django.db.models import F, Q
from django.utils import timezone

from client.lookups import get_hattie_b_company_id
from client.models import RestockSuggestion
from inventory.models import FinishedProduct
from user.models import ClientUser

company_id = get_hattie_b_company_id()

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


def get_products_in_inventory(mapped_products: dict):
    """
    Returns a dictionary of toast product identifiers mapped to a dictionary of product information.
    i.e. {
        'Toast Product Identifier': {
            'id': '1',
            'minimum_order_quantity': '100',
            'unit_cost': '100',
            'unit_price': '100'
        },
        ...
    }
    """

    products_in_inventory = (
        FinishedProduct.objects.filter(
            Q(company_id=company_id) | Q(client__company_id=company_id)
        )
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
            toast_product_identifier=F("additional_info__toast_product_identifier"),
        )
        .distinct()
    )
    mapped_products_by_toast_product_identifier = {
        i.pop("toast_product_identifier"): {**i} for i in products_in_inventory
    }
    return mapped_products_by_toast_product_identifier


def get_mapped_pmix_data(df: pd.DataFrame, skip_items: list[str] = []):
    """
    Returns a dictionary of product names mapped to a dictionary of store names and their gross and quantity.
    i.e. {
        'Product Name': {
            'Toast Store Identifier': {
                'gross': '100',
                'quantity': '100'
            }
        },
        ...
    }
    """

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

    return result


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

            quantity_suggested = int(qty)

            # if inventory product has a MOQ, then the suggested quantity should be at least the MOQ
            if inv_moq := inventory_product.get("minimum_order_quantity"):
                if quantity_suggested >= inv_moq:
                    pass
                elif quantity_suggested < inv_moq:
                    quantity_suggested = inv_moq

            suggestion_data = {
                "toast_product_identifier": item_name,
                "product_id": inventory_product.get("id"),
                "product_name": inventory_product.get("display_name")
                or inventory_product.get("name")
                or item_name,
                "quantity_sold": int(qty),
                "quantity_suggested": quantity_suggested,
                "quantity_accepted": quantity_suggested,  # initially accepted quantity is the same as the quantity suggested
                "image": inventory_product.get("image"),
                "minimum_order_quantity": inventory_product.get(
                    "minimum_order_quantity"
                ),
            }
            if suggestion_data.get("product_id"):
                print(suggestion_data)
            by_store.setdefault(
                (clients_mapped_by_toast_store_identifier.get(store_name)), []
            ).append(suggestion_data)

    return by_store


def create_restock_suggestions_from_pmix_data(
    df: pd.DataFrame, skip_items: list[str] = []
):
    restock_suggestions = [
        RestockSuggestion(
            client_id=client_id,
            items=items,
            date=timezone.localdate(),
        )
        for client_id, items in map_products_to_stores(df, skip_items).items()
    ]
    restock_suggestions = RestockSuggestion.objects.bulk_create(restock_suggestions)
    return restock_suggestions


def create_restock_suggestions_from_pmix_csv(csv_file, skip_items: list[str] = []):
    df = pd.read_csv(csv_file)
    return create_restock_suggestions_from_pmix_data(df, skip_items)

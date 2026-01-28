import os
import httpx
from urllib.parse import urlparse

from rest_framework.exceptions import APIException, ValidationError
from billing.services.invoice_aggregation import PurchaseOrder
from user.models import Address
import pandas as pd

__base_url = "https://api.ssactivewear.com"
__client = httpx.Client(
    auth=(os.getenv("S_AND_S_ACCOUNT_ID"), os.getenv("S_AND_S_API_KEY"))
)


def __execute(method, path, params={}, json={}):
    request = __client.build_request(
        method=method, url=__base_url + path, params=params, json=json
    )
    response = __client.send(request=request)
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError:
        error = (
            response.json()
            .get("errors", [{}])[0]
            .get("message", "Error returned from S&S")
        )
        raise ValidationError(error)
    return response.json()


def place_order(po: PurchaseOrder, customer_name: str = "", attn: str = ""):
    address: Address = po.ship_to_address
    data = {
        "shippingAddress": {
            "customer": customer_name or address.name,
            "attn": attn or f"LFB PO {po.code}",
            "address": address.address_line1
            + (f" {address.address_line2}" if address.address_line2 else ""),
            "city": address.city,
            "state": address.state,
            "zip": address.postal_code,
            "residential": address.is_residential,
        },
        "shippingMethod": "1",
        "shipBlind": po.is_blind_shipping,
        "poNumber": po.code,
        "emailConfirmation": "scout@wearelfb.com",
        "testOrder": True,  # TODO: REMOVE or set False
        "autoselectWarehouse": True,
        "terms": "Net 30",
        "lines": [
            {
                "identifier": f"{i.product.additional_info.get('sku_prepend')}{i.product.sku}",
                "qty": i.quantity,
            }
            for i in po.items.all()
        ],
    }
    return __execute(method="post", path="/v2/orders/", json=data)


def get_styles(style_id=""):
    response = __execute(
        method="get",
        path=f"/v2/styles/{style_id}",
        params={"fields": ["title", "styleName", "baseCategory"]},
    )
    return (
        response[0] if (style_id and response) else response
    )  # if style_id is provided, return the first one else full style response


def fetch_product_details(product_url):
    path = urlparse(product_url).path  # "/p/allpro/41sp0"
    segments = [seg for seg in path.split("/") if seg]
    style_param = " ".join(
        [s.replace("_", " ") for s in segments[-2:]]
    )  # converting `berne_apparel` into `berne apparel`
    response = __execute("get", path="/v2/products/", params={"style": style_param})
    return response


def get_product_info_from_url(product_url):
    product = {}
    styles = {}
    group_by_fields = ["styleID", "baseCategoryID", "brandName"]

    df = pd.DataFrame(fetch_product_details(product_url))
    df.sort_values(group_by_fields, inplace=True)

    for key, groups in df.groupby(by=group_by_fields):
        style_id = str(key[0])
        category_id = str(key[1])
        brand_name = str(key[2])
        if style_id not in styles:
            styles[style_id] = get_styles(style_id)
        style = styles[style_id]
        title = f"{style.get('title')} - {style.get('styleName')}"

        product["name"] = title
        product["brand"] = brand_name
        product["category"] = style.get("baseCategory")

        variants = []
        for item in groups.to_dict(orient="records"):
            variants.append(
                {
                    "sku": item.get("sku"),
                    "colors": set([item.get("colorName")])
                    if item.get("colorName")
                    else set(),
                    "name": item.get("sizeName"),
                    "unit_cost": item.get("casePrice"),
                    "unit_price": item.get("customerPrice"),
                }
            )
        product["variants"] = variants
        break  # only keeping the first
    return product

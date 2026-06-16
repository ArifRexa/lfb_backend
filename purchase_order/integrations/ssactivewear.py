import os
import httpx
from urllib.parse import urlparse

from rest_framework.exceptions import APIException, ValidationError
from billing.services.invoice_aggregation import PurchaseOrder
from purchase_order.integrations import VendorIntegration
from purchase_order.schemas.ssactivewear import (
    SSActivewearOrder,
    SSActivewearTrackingRecord,
    parse_ssactivewear_order_response,
    parse_ssactivewear_tracking_response,
)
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


class SSActivewearIntegration(VendorIntegration):
    base_url = "https://api.ssactivewear.com"
    integration_code = "ssactivewear"

    @property
    def auth(self) -> httpx.Auth | tuple[str, str] | None:
        assert os.getenv("S_AND_S_ACCOUNT_ID") and os.getenv("S_AND_S_API_KEY"), (
            "S_AND_S_ACCOUNT_ID and S_AND_S_API_KEY must be set"
        )
        return httpx.BasicAuth(
            os.getenv("S_AND_S_ACCOUNT_ID", ""), os.getenv("S_AND_S_API_KEY", "")
        )

    def get_order_details(
        self,
        integration_order_id: str | int | None = None,
        *,
        return_raw: bool = False,
    ) -> SSActivewearOrder:
        """GET /v2/orders/{order_id}"""
        if not integration_order_id and self.integration_order_id:
            integration_order_id = self.integration_order_id
        if not integration_order_id:
            raise ValueError("No order ID provided")

        response = self.invoke(
            "GET",
            f"/v2/orders/{integration_order_id}",
        )
        if return_raw:
            return response

        orders = parse_ssactivewear_order_response(response)
        return orders[0]

    def get_order_status(
        self, integration_order_id: str | int | None = None
    ) -> str | None:
        order = self.get_order_details(order_id)
        if isinstance(order, list):
            order = order[0] if order else None
        return order.mapped_po_status if order else None

    def track_order_delivery(
        self,
        integration_order_ids: list[str | int] | None = None,
        return_raw: bool = False,
    ) -> list[SSActivewearTrackingRecord]:
        pass

    def sync_order(
        self,
        purchase_order: PurchaseOrder | None = None,
        integration_order_id: str | int | None = None,
    ):
        order = SSActivewearOrder()
        if (
            not integration_order_id
            and purchase_order
            and purchase_order.integration_order_id
        ):
            integration_order_id = purchase_order.integration_order_id
        if integration_order_id and not purchase_order:
            purchase_order = PurchaseOrder.objects.filter(
                integration_order_id=integration_order_id,
                vendor__integration_code=self.integration_code,
            ).first()
        if not purchase_order:
            raise ValueError("No purchase order found")
        order = self.get_order_details(integration_order_id)
        if not order:
            raise ValueError("No order found")
        purchase_order.status = order.mapped_po_status
        purchase_order.tracking_number = order.tracking_number
        purchase_order.ship_via = order.shipping_carrier
        purchase_order.integration_data = {
            "guid": order.guid,
            "invoice_number": order.invoice_number,
            "subtotal": order.subtotal,
            "shipping": order.shipping,
            "shipping_saved": order.shipping_saved,
            "cod": order.cod,
            "tax": order.tax,
            "small_order_fee": order.small_order_fee,
            "cupon_discount": order.cupon_discount,
            "sample_discount": order.sample_discount,
            "set_up_fee": order.set_up_fee,
            "restock_fee": order.restock_fee,
            "debit_credit": order.debit_credit,
            "total": order.total,
            "total_pieces": order.total_pieces,
            "total_lines": order.total_lines,
            "total_weight": order.total_weight,
            "total_boxes": order.total_boxes,
        }
        purchase_order.save(
            update_fields=[
                "status",
                "tracking_number",
                "ship_via",
                "integration_data",
            ]
        )
        return purchase_order

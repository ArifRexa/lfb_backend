import os
import httpx

from billing.services.invoice_aggregation import PurchaseOrder
from user.models import Address

__base_url = "https://api.ssactivewear.com"
__client = httpx.Client(
    auth=(os.getenv("S_AND_S_ACCOUNT_ID"), os.getenv("S_AND_S_API_KEY"))
)


def execute(method, path, json={}):
    a = __client.build_request(method=method, url=__base_url + path, json=json)
    response = __client.send(a)
    return response.json()


def place_order(po: PurchaseOrder, customer_name: str = "", attn: str = ""):
    address: Address = po.ship_to_address
    data = (
        {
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
        },
    )
    return execute(method="post", path="/v2/orders/", json=data)

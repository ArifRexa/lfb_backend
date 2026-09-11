import logging
import os
from typing import Iterable, Literal
from urllib.parse import urlparse

import httpx
import pandas as pd
from django.utils import timezone
from environs import Env
from rest_framework.exceptions import APIException, ValidationError

from billing.services.invoice_aggregation import PurchaseOrder
from purchase_order.constants import OrderStatusChoices
from purchase_order.integrations import VendorIntegration
from purchase_order.schemas.ssactivewear import (
    SSActiveWearOrder,
    SSActivewearTrackingRecord,
    parse_ssactivewear_order_response,
    parse_ssactivewear_tracking_response,
)
from user.models import Address

env = Env()
env.read_env()

__base_url = "https://api.ssactivewear.com"
__client = httpx.Client(auth=(env.str("SNS_ACCOUNT_ID"), env.str("SNS_API_KEY")))


def __execute(method, path, params={}, json={}, timeout=15):
    request = __client.build_request(
        method=method, url=__base_url + path, params=params, json=json, timeout=timeout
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


def fetch_products(
    skus: list[str] | None = None,
    style: str | None = None,
    style_id: str | int | None = None,
):
    response = __execute(
        "get",
        path="/v2/products/",
        params={"style": style, "styleID": style_id, "sku": skus},
        timeout=300,
    )
    return response


class SSActiveWearIntegration(VendorIntegration):
    base_url = "https://api.ssactivewear.com"
    integration_code = "ssactivewear"

    _sync_update_fields = [
        "status",
        "tracking_number",
        "ship_via",
        "integration_data",
        "order_date",
        "placed_at",
        "in_transit_at",
        "delivered_at",
        "integration_order_id",
    ]

    @property
    def auth(self) -> httpx.Auth | tuple[str, str] | None:
        assert os.getenv("SNS_ACCOUNT_ID") and os.getenv("SNS_API_KEY"), (
            "SNS_ACCOUNT_ID and SNS_API_KEY must be set"
        )
        return httpx.BasicAuth(
            os.getenv("SNS_ACCOUNT_ID", ""), os.getenv("SNS_API_KEY", "")
        )

    def list_orders(
        self,
        filter_entries: Iterable[str | int],
        identifier: Literal["PO"] | str = "",
    ):
        """
        https://api.ssactivewear.com/V2/Orders.aspx
        GET /v2/orders/{identifier},{filter_entries}
        GET /v2/orders/{filter_entries}
        identifier: PO, *
        filter_entries: list of strings or integers
        Returns: list of SSActiveWearOrder
        """
        entries = [str(key) for key in filter_entries]
        if identifier:
            query_path = f"/{identifier + ',' + ','.join(entries)}"
        else:
            query_path = f"/{','.join(entries)}" if entries else ""
        response = self.invoke(method="GET", endpoint=f"/v2/orders/{query_path}")
        return parse_ssactivewear_order_response(response)

    def get_order_details(
        self,
        integration_order_id: str | int | None = None,
        *,
        return_raw: bool = False,
    ) -> SSActiveWearOrder:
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

    def _set_purchase_order_fields(
        self,
        purchase_order: PurchaseOrder | None = None,
        integration_order: SSActiveWearOrder | None = None,
        integration_order_id: str | int | None = None,
    ):

        if (
            not (integration_order_id or integration_order)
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

        integration_order = (
            integration_order
            if integration_order
            else self.get_order_details(integration_order_id)
        )

        if integration_order.mapped_po_status:
            # only update the status if it has value
            purchase_order.status = integration_order.mapped_po_status

        # # map concrete dates from the integration to the PO's date fields
        # if integration_order.order_date:
        #     purchase_order.order_date = integration_order.order_date.date()
        #     purchase_order.placed_at = integration_order.order_date
        # if not purchase_order.in_transit_at and integration_order.ship_date:
        #     purchase_order.in_transit_at = integration_order.ship_date
        # if not purchase_order.delivered_at and integration_order.actual_delivery_date:
        #     purchase_order.delivered_at = integration_order.actual_delivery_date

        purchase_order.integration_order_id = integration_order.order_number

        if purchase_order.status and not getattr(
            purchase_order, f"{purchase_order.status}_at"
        ):
            happening_time = timezone.now()
            setattr(purchase_order, f"{purchase_order.status}_at", happening_time)

        purchase_order.tracking_number = (
            integration_order.tracking_number or purchase_order.tracking_number
        )
        purchase_order.ship_via = (
            integration_order.shipping_carrier or purchase_order.ship_via
        )
        purchase_order.integration_data = {
            "guid": integration_order.guid,
            "invoice_number": integration_order.invoice_number,
            "subtotal": integration_order.subtotal,
            "shipping": integration_order.shipping,
            "shipping_saved": integration_order.shipping_saved,
            "cod": integration_order.cod,
            "tax": integration_order.tax,
            "small_order_fee": integration_order.small_order_fee,
            "cupon_discount": integration_order.cupon_discount,
            "sample_discount": integration_order.sample_discount,
            "set_up_fee": integration_order.set_up_fee,
            "restock_fee": integration_order.restock_fee,
            "debit_credit": integration_order.debit_credit,
            "total": integration_order.total,
            "total_pieces": integration_order.total_pieces,
            "total_lines": integration_order.total_lines,
            "total_weight": integration_order.total_weight,
            "total_boxes": integration_order.total_boxes,
        }
        return purchase_order

    def sync_order(
        self,
        purchase_order: PurchaseOrder | None = None,
        integration_order_id: str | int | None = None,
    ):
        """
        sync a single PO with SSActivewear
        """
        purchase_order = self._set_purchase_order_fields(
            purchase_order=purchase_order,
            integration_order_id=integration_order_id,
        )
        to_update_fields = self._sync_update_fields
        if purchase_order.status:
            to_update_fields += [f"{purchase_order.status}_at"]
        purchase_order.save(update_fields=to_update_fields)
        return purchase_order

    def update_unprocessed_orders(self):
        to_update_orders = []
        unprocessed_orders = PurchaseOrder.objects.filter(
            vendor__integration_code=self.integration_code, processed_at__isnull=True
        ).exclude(
            integration_order_id=""
        )  # filter out orders that have already been processed

        integration_orders = self.list_orders(
            unprocessed_orders.values_list("integration_order_id", flat=True)
        )

        # multiple POs can share the same integration_order_id, so group them
        orders_by_integration_id: dict[str, list[PurchaseOrder]] = {}
        for purchase_order in unprocessed_orders:
            orders_by_integration_id.setdefault(
                purchase_order.integration_order_id, []
            ).append(purchase_order)

        for integration_order in integration_orders:
            matching_orders = orders_by_integration_id.get(
                integration_order.order_number, []
            )
            for purchase_order in matching_orders:
                to_update_orders.append(
                    self._set_purchase_order_fields(
                        purchase_order=purchase_order,
                        integration_order=integration_order,
                    )
                )
        logging.info(f"Updating {len(to_update_orders)} orders")
        PurchaseOrder.objects.bulk_update(
            to_update_orders, fields=self._sync_update_fields
        )
        return to_update_orders

    @staticmethod
    def _build_order_error(exc: ValidationError) -> ValidationError:
        """
        Convert a raw S&S Activewear error response into a readable ValidationError.

        The first element is a human-readable summary (surfaced as the response
        `error` message) and the remaining elements are the individual line
        errors (surfaced as the response `error_list` so the frontend can render
        them as a list).

        S&S returns errors shaped like:
            {
                "code": "400",
                "message": "Bad Request.",
                "errors": [
                    {"field": "Lines-Line1-Identifier", "message": "Item Identifier ..."},
                    {"field": "Lines", "message": "No lines in stock."},
                ],
            }
        """
        detail = exc.detail
        summary = "Failed to place order with S&S Activewear"
        line_errors: list[str] = []

        if isinstance(detail, dict):
            code = str(detail.get("code", "")).strip()
            message = str(detail.get("message", "")).strip()
            if code or message:
                summary += f" ({' '.join(p for p in (code, message) if p)})"

            for err in detail.get("errors", []) or []:
                if isinstance(err, dict) and err.get("message"):
                    field = str(err.get("field", "")).strip()
                    err_message = str(err.get("message", "")).strip()
                    line_errors.append(
                        f"{field}: {err_message}" if field else err_message
                    )
        else:
            summary = f"{summary}: {detail}"

        return ValidationError([summary, *line_errors])

    def place_order(self, order: PurchaseOrder):

        address: Address = order.ship_to_address

        if not address:
            raise ValidationError("No shipping address found")
        data = {
            "shippingAddress": {
                "customer": address.name,
                "attn": order.attn_to or f"LFB PO {order.code}",
                "address": address.address_line1
                + (f" {address.address_line2}" if address.address_line2 else ""),
                "city": address.city,
                "state": address.state,
                "zip": address.postal_code,
                "residential": address.is_residential,
            },
            "shippingMethod": "1",
            "shipBlind": order.is_blind_shipping,
            "poNumber": order.code,
            "emailConfirmation": "scout@wearelfb.com",
            "testOrder": env.bool("SNS_TEST_ORDER_ENABLED", True),
            "autoselectWarehouse": True,
            "terms": "Net 30",
            "shipByDate": order.due_date.isoformat()
            if order.due_date
            else None,  # desired delivery date
            "rejectLineErrors": False,
            "lines": [
                {
                    "identifier": i.product.sku,
                    "qty": i.quantity,
                }
                for i in order.items.all()
            ],
        }
        try:
            response = self.invoke(method="post", endpoint="/v2/orders/", json=data)
        except ValidationError as exc:
            raise self._build_order_error(exc) from exc

        integration_order = response.get("orders")[0]

        if integration_order:
            self._set_purchase_order_fields(
                purchase_order=order,
                integration_order=SSActiveWearOrder.model_validate(integration_order),
            )
            # if not order.placed_at:
            #     if order.status == OrderStatusChoices.PENDING:
            #         order.status = OrderStatusChoices.PLACED
            #     order.placed_at = timezone.now()
            order.save(update_fields=self._sync_update_fields + [f"{order.status}_at"])
        return response

    def check_stock_availability(self, order: PurchaseOrder):
        pass

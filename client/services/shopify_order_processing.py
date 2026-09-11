from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.schemas import (
    COAdditionalInfoSchema,
    CustomItemSchema,
    EndCustomerAddressSchema,
)
from inventory.models import FinishedProduct
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, Task
from user.lookups import get_katie_user
from user.models import ClientUser


def _get_fulfillment_project(client: ClientUser):
    project, _ = Project.objects.get_or_create(
        client=client,
        name="Shopify Fulfillment",
        defaults={
            "description": "Shopify Fulfillment",
            "status": ProjectStatusChoices.IN_PROGRESS,
        },
    )
    return project


def _get_fulfillment_task(client: ClientUser):
    return Task.objects.create(
        name="Shopify CO Fulfillment",
        status=TaskStatusChoices.PENDING,
        project=_get_fulfillment_project(client),
        assignee=get_katie_user(),
    )


def _end_customer_address_from_shopify(order: dict) -> EndCustomerAddressSchema | None:
    shipping_address = order.get("shipping_address")
    if not shipping_address:
        return None

    def _coord(value) -> float:
        if value is None or value == "":
            return 0.0
        return float(value)

    return EndCustomerAddressSchema(
        name=shipping_address.get("name") or "",
        phone=shipping_address.get("phone") or order.get("phone") or "",
        email=order.get("email") or "",
        address_line1=shipping_address.get("address1") or "",
        address_line2=shipping_address.get("address2") or "",
        city=shipping_address.get("city") or "",
        state=shipping_address.get("province")
        or shipping_address.get("province_code")
        or "",
        postal_code=shipping_address.get("zip") or "",
        country=shipping_address.get("country")
        or shipping_address.get("country_code")
        or "",
        latitude=_coord(shipping_address.get("latitude")),
        longitude=_coord(shipping_address.get("longitude")),
        province_code=shipping_address.get("province_code") or "",
    )


def _get_shopify_store_code(shopify_store_code: str):
    if shopify_store_code.endswith(".myshopify.com"):
        return shopify_store_code.split(".")[0]
    return shopify_store_code


@transaction.atomic
def create_co_from_shopify_order(
    shopify_store_code: str,
    order: dict,
):
    shopify_order_number = order.get("order_number", "") or ""
    client = ClientUser.objects.filter(
        is_active=True,
        shopify_store_code=_get_shopify_store_code(shopify_store_code),
    ).first()
    if not client:
        raise ValueError(f"Client not found for store code: {shopify_store_code}")
    line_items = order.get("line_items", [])
    custom_items = []
    co_items = []

    skus = [sku for item in line_items if (sku := item.get("sku"))]
    products_by_sku = {
        product.sku: product
        for product in (
            FinishedProduct.objects.all_active()
            .filter(Q(client=client) | Q(company=client.company_id))
            .filter(sku__in=skus)
            .select_related("parent")
        )
    }
    task = _get_fulfillment_task(client)
    co = COrder(
        client=client,
        order_date=timezone.localdate(),
        shopify_order_id=order.get("id"),
        end_customer_address=_end_customer_address_from_shopify(order),
        task=task,
        additional_info=COAdditionalInfoSchema(
            shopify_order_number=shopify_order_number,
        ),
    )
    for item in line_items:
        product = products_by_sku.get(item.get("sku"))
        if product is None:
            custom_items.append(
                CustomItemSchema(
                    name=item.get("name"),
                    sku=item.get("sku") or "",
                    quantity=item.get("quantity"),
                    unit_price=item.get("price"),
                    unit_cost=item.get("price"),
                    size=item.get("variant_title"),
                ).model_dump(exclude_none=True)
            )
            continue
        co_items.append(
            COItem(
                product=product,
                quantity=item.get("quantity"),
                unit_price=item.get("price"),
                unit_cost=product.unit_cost
                or (product.parent.unit_cost if product.parent_id else None),
                order=co,
            )
        )

    co.custom_items = custom_items
    co.save()
    if not co.code:
        co.refresh_from_db(fields=["code"])

    shipping_address = order.get("shipping_address", {})
    shipping_address_name = f"{shipping_address.get('first_name', '')} {shipping_address.get('last_name', '')}".strip()

    Task.objects.filter(pk=task.pk).update(
        customer_order=co,
        name=f"Shopify: #{shopify_order_number} - {shipping_address_name} - {co.code}",
        description=f"Shopify Order Number: {shopify_order_number}",
    )
    co_items = COItem.objects.bulk_create(co_items)
    if co_items:
        from inventory.services.reservation import sync_co_item_reservations

        sync_co_item_reservations(co, co_items)
    return co

from django.db.models import Q
from django.utils import timezone

from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.schemas import CustomItemSchema
from inventory.models import Product
from user.models import ClientUser


def create_co_from_shopify_order(
    shopify_store_code: str,
    order: dict,
):

    client = (
        ClientUser.objects.filter(is_active=True)
        .filter(shopify_store_code=shopify_store_code)
        .first()
    )
    if not client:
        raise ValueError(f"Client not found for store code: {shopify_store_code}")
    line_items = order.get("line_items", [])
    custom_items = []
    co_items = []

    name_sku = [(i.get("name"), i.get("sku")) for i in line_items]

    products = Product.objects.filter(
        Q(sku__in=[i[1] for i in name_sku]) | Q(name__in=[i[0] for i in name_sku])
    )

    co = COrder(
        client=client,
        order_date=timezone.localdate(),
        shopify_order_id=order.get("id"),
    )
    for i in line_items:
        product = next(
            filter(
                lambda x: (
                    x.name.lower() == i.get("name").lower() or x.sku == i.get("sku")
                ),
                products,
            ),
            CustomItemSchema(
                **{
                    "name": i.get("name"),
                    "sku": i.get("sku"),
                    "quantity": i.get("quantity"),
                    "unit_price": i.get("price"),
                    "unit_cost": i.get("price"),
                    "size": i.get("variant_title"),
                },
            ),
        )
        if isinstance(product, dict):
            custom_items.append(product)
        else:
            co_item = COItem(
                product=product,
                quantity=i.get("quantity"),
                unit_price=i.get("price"),
                unit_cost=product.unit_cost or product.parent.unit_cost,
                order=co,
            )
            co_items.append(co_item)

    co.custom_items = custom_items
    co.save()
    COItem.objects.bulk_create(co_items)
    return co

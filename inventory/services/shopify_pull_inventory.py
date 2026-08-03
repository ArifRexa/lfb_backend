# load from shopify

from inventory.integration.shopify import get_access_token, iter_products
from inventory.models import FinishedProduct, InventoryLocation, Location


def pull_shopify_inventory_quantities(shopify_store_code: str) -> None:

    access_token = get_access_token(shopify_store_code)
    products = []
    for product in iter_products(shopify_store_code, access_token, limit=100):
        products.append(
            {
                "id": product.shopify_object_id,
                "title": product.name,
                "variants": [
                    {
                        "id": variant.shopify_object_id,
                        "title": variant.name,
                        "sku": variant.sku,
                        "price": str(variant.price)
                        if variant.price is not None
                        else None,
                        "inventory_quantity": variant.quantity,
                    }
                    for variant in product.variants
                ],
            }
        )

    sku_qty = [
        (j.get("sku"), j.get("inventory_quantity"))
        for i in products
        for j in i.get("variants")
        if j.get("sku") not in ["", None]
    ]
    loc = Location.get_default_location()

    for i in sku_qty:
        fp = FinishedProduct.objects.filter(sku=i[0]).first()
        if fp:
            inv_loc = InventoryLocation.objects.filter(
                product=fp,
                location=loc,
            ).first()
            print(inv_loc)
            if inv_loc:
                inv_loc.quantity = i[1]
                inv_loc.save(update_fields=["quantity"])
            else:
                InventoryLocation.objects.create(
                    product=fp, location=loc, quantity=i[1]
                )

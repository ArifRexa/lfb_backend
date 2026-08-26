from inventory.constants import VariantTypeChoices
from inventory.models import Product


def get_product_name(product: Product, default_name="Undefined Product") -> str:
    """
    to clients, we dont expose the product name. we only show them the display name.
    """
    product_name = default_name
    if product.variant_type == VariantTypeChoices.FINISHED:
        product_name = product.display_name
    elif product.parent and product.display_name:
        product_name = product.parent.display_name + "-" + product.display_name
    return product_name

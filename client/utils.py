from inventory.constants import VariantTypeChoices
from inventory.models import Product


def _label(
    product: Product | None, *, mask_name: bool, use_category: bool = False
) -> str:
    if not product:
        return ""
    if product.display_name:
        return product.display_name
    if mask_name:
        return (product.category or "") if use_category else ""
    return product.name or ""


def _join(*parts: str) -> str:
    cleaned = [part.strip() for part in parts if part and part.strip()]
    return " - ".join(cleaned)


def get_product_name(
    product: Product, default_name="Undefined Product", mask_name=True
) -> str:
    """
    To clients, we dont expose the product name. we only show them the display name.
    For finished products, we show the display name (Chick in Kicks Tee - 2XL).
    If display name is not set, we show the variant/size display name and size
    (Black Chick Kicks SS - 2XL).
    For non-finished products:
        for variants (product.parent): we show the display name and the display name
        of the parent product (parent + "-" + variant)
    if mask_name is True, we show the category name of the parent product, if False,
    we show the parent name + variant name
    if mask_name is True, never show the name of product or variant. only show the
    display name. always prefer the display name no matter the mask_name value.
    """
    if product.variant_type == VariantTypeChoices.FINISHED:
        if product.display_name:
            return product.display_name
        return (
            _join(
                _label(product.parent, mask_name=mask_name, use_category=True),
                product.name or "",
            )
            or default_name
        )

    if product.parent:
        product_name = _join(
            _label(product.parent, mask_name=mask_name, use_category=True),
            _label(product, mask_name=mask_name),
        )
        return product_name or default_name

    return _label(product, mask_name=mask_name) or default_name

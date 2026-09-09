import io
from decimal import Decimal

from django.core.files.base import ContentFile
from django.template.loader import get_template
from xhtml2pdf import pisa

from client.models import Order as CustomerOrder


def create_packing_slip_file(co: CustomerOrder) -> ContentFile:
    # Ensure product + parent are loaded so the template can fall back to parent.sku
    co = (
        CustomerOrder.objects.prefetch_related("items__product__parent")
        .select_related("client__company", "ship_to_address", "created_by")
        .get(pk=co.pk)
    )
    custom_items = []
    for item in co.custom_items or []:
        data = item if isinstance(item, dict) else item.model_dump()
        unit_price = Decimal(str(data.get("unit_price") or 0))
        quantity = int(data.get("quantity") or 0)
        custom_items.append(
            {
                **data,
                "unit_price": unit_price,
                "quantity": quantity,
                "amount": unit_price * quantity,
            }
        )
    template_name = "client/pick_list.html"
    html = get_template(template_name).render(
        {
            "co": co,
            "custom_items": custom_items,
            "total_products": co.items.count() + len(custom_items)
            if custom_items
            else 0,
            "total_quantity": sum(item.quantity for item in co.items)
            + sum(item.quantity for item in custom_items),
        }
    )
    pdf_buffer = io.BytesIO()
    pdf_status = pisa.CreatePDF(html, dest=pdf_buffer, encoding="utf-8")
    if pdf_status.err:
        raise RuntimeError(f"Failed to generate packing slip PDF for {co.code}")
    filename = f"pick_list-{co.code}.pdf"
    return ContentFile(pdf_buffer.getvalue(), name=filename)

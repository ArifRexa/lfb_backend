import io

from django.core.files.base import ContentFile
from django.template.loader import get_template
from xhtml2pdf import pisa

from client.models import Order as CustomerOrder


def create_packing_slip_file(co: CustomerOrder) -> ContentFile:
    # Ensure product + parent are loaded so the template can fall back to parent.sku
    co = (
        CustomerOrder.objects.prefetch_related("items__product__parent")
        .select_related("client", "ship_to_address")
        .get(pk=co.pk)
    )
    template_name = "client/packing-slip.html"
    html = get_template(template_name).render({"co": co})
    pdf_buffer = io.BytesIO()
    pdf_status = pisa.CreatePDF(html, dest=pdf_buffer, encoding="utf-8")
    if pdf_status.err:
        raise RuntimeError(f"Failed to generate packing slip PDF for {co.code}")
    filename = f"packing-slip-{co.code}.pdf"
    return ContentFile(pdf_buffer.getvalue(), name=filename)

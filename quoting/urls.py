from rest_framework.routers import DefaultRouter
from quoting.views import (
    QuoteViewSet,
    QuoteLineItemViewSet,
    QuoteServiceLineViewSet,
    PricingRuleViewSet,
    ShippingMarkupRuleViewSet,
)

app_name = "quoting"

router = DefaultRouter()
router.register(r"quotes", QuoteViewSet, basename="quote")
router.register(r"quote-line-items", QuoteLineItemViewSet, basename="quote_line_item")
router.register(r"quote-service-lines", QuoteServiceLineViewSet, basename="quote_service_line")
router.register(r"pricing-rules", PricingRuleViewSet, basename="pricing_rule")
router.register(r"shipping-markup-rules", ShippingMarkupRuleViewSet, basename="shipping_markup_rule")

urlpatterns = router.urls

from django.urls import path
from rest_framework.routers import DefaultRouter
from quoting.interview_views import (
    ProposalInterviewDetailView,
    ProposalInterviewExtractFromFirefliesView,
    ProposalInterviewSchemaView,
    ProposalInterviewSubmitView,
)
from quoting.views import (
    QuoteViewSet,
    QuoteLineItemViewSet,
    QuoteServiceLineViewSet,
    PricingRuleViewSet,
    ShippingMarkupRuleViewSet,
    ProposalViewSet,
    ProposalTemplateViewSet,
    PublicProposalViewSet,
    PublicProposalVerifyPasswordView,
)

app_name = "quoting"

router = DefaultRouter()
router.register(r"quotes", QuoteViewSet, basename="quote")
router.register(r"quote-line-items", QuoteLineItemViewSet, basename="quote_line_item")
router.register(r"quote-service-lines", QuoteServiceLineViewSet, basename="quote_service_line")
router.register(r"pricing-rules", PricingRuleViewSet, basename="pricing_rule")
router.register(r"shipping-markup-rules", ShippingMarkupRuleViewSet, basename="shipping_markup_rule")
router.register(r"proposals", ProposalViewSet, basename="proposal")
router.register(r"proposal-templates", ProposalTemplateViewSet, basename="proposal_template")

urlpatterns = [
    path(
        "proposal-interview-schema/",
        ProposalInterviewSchemaView.as_view(),
        name="proposal-interview-schema",
    ),
    path(
        "proposal-interviews/submit/",
        ProposalInterviewSubmitView.as_view(),
        name="proposal-interview-submit",
    ),
    path(
        "proposal-interviews/extract-from-fireflies/",
        ProposalInterviewExtractFromFirefliesView.as_view(),
        name="proposal-interview-extract-from-fireflies",
    ),
    path(
        "proposal-interviews/<int:pk>/",
        ProposalInterviewDetailView.as_view(),
        name="proposal-interview-detail",
    ),
    *router.urls,
    path(
        "public/proposals/<uuid:public_token>/",
        PublicProposalViewSet.as_view({"get": "retrieve", "post": "retrieve"}),
        name="public-proposal-detail",
    ),
    path(
        "public/proposals/<uuid:public_token>/verify-password/",
        PublicProposalVerifyPasswordView.as_view(),
        name="public-proposal-verify-password",
    ),
]

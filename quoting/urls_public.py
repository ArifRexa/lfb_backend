from django.urls import path

from quoting.views import PublicProposalViewSet, PublicProposalVerifyPasswordView

app_name = "quoting_public"

urlpatterns = [
    path(
        "<uuid:public_token>/",
        PublicProposalViewSet.as_view({"get": "retrieve", "post": "retrieve"}),
        name="public-proposal-detail",
    ),
    path(
        "<uuid:public_token>/verify-password/",
        PublicProposalVerifyPasswordView.as_view(),
        name="public-proposal-verify-password",
    ),
]

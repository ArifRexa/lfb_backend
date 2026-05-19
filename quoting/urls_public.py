from django.urls import path

from quoting.views import PublicProposalViewSet

app_name = "quoting_public"

urlpatterns = [
    path(
        "<uuid:public_token>/",
        PublicProposalViewSet.as_view({"get": "retrieve", "post": "retrieve"}),
        name="public-proposal-detail",
    ),
]

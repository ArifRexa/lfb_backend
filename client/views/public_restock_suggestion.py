from django.db import transaction
from django.http import Http404
from rest_framework import status, viewsets
from rest_framework.parsers import FormParser, JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from client.models import RestockSuggestion
from client.serializers import RestockSuggestionSerializer

_TERMINAL = {
    RestockSuggestion.RestockSuggestionStatusChoices.APPROVED,
    RestockSuggestion.RestockSuggestionStatusChoices.REJECTED,
}


class PublicRestockSuggestionViewSet(viewsets.ModelViewSet):
    queryset = RestockSuggestion.objects.select_related("client", "customer_order")
    serializer_class = RestockSuggestionSerializer
    lookup_field = "public_token"
    lookup_url_kwarg = "public_token"
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser, FormParser]
    http_method_names = ["get", "post", "head", "options"]

    def retrieve(self, request, *args, **kwargs):
        suggestion = self.get_object()
        if suggestion.is_expired:
            with transaction.atomic():
                suggestion = RestockSuggestion.objects.select_for_update().get(
                    pk=suggestion.pk
                )
                if suggestion.status not in _TERMINAL:
                    suggestion.status = (
                        RestockSuggestion.RestockSuggestionStatusChoices.REJECTED
                    )
                    suggestion.save()
            raise Http404()
        action = request.query_params.get("action")
        if action == "approved":
            action = "approve"
        serializer = self.get_serializer(suggestion)

        if request.method == "GET" and not action:
            return Response(serializer.data)

        if request.method == "POST" and not action:
            return Response(
                {"error": "Missing required query parameter: action"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if action not in ("approve", "reject", "edit"):
            return Response(
                {
                    "error": (
                        f"Invalid action '{action}'. "
                        "Must be one of: approve, reject, edit."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                suggestion = (
                    RestockSuggestion.objects.select_for_update()
                    .select_related("client", "customer_order")
                    .get(pk=suggestion.pk)
                )
                if suggestion.status in _TERMINAL:
                    raise ValueError(
                        f"Cannot {action} restock suggestion in '{suggestion.status}' status."
                    )
                if action == "edit":
                    items = request.data.get("items")
                    if not isinstance(items, list) or not items:
                        raise ValueError("items is required for edit.")
                    suggestion.items = items
                    suggestion.status = (
                        RestockSuggestion.RestockSuggestionStatusChoices.REVIEW
                    )
                elif action == "approve":
                    suggestion.status = (
                        RestockSuggestion.RestockSuggestionStatusChoices.APPROVED
                    )
                else:
                    suggestion.status = (
                        RestockSuggestion.RestockSuggestionStatusChoices.REJECTED
                    )
                suggestion.save()
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        suggestion.refresh_from_db()
        return Response(self.get_serializer(suggestion).data)

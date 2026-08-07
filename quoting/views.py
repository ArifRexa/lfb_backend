from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
    inline_serializer,
)
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter

from app.utils.ordering import CustomOrderingFilter
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from app.utils.filters import AudienceFilter, client_company_audience_lookups
from quoting.models import (
    PricingRule,
    Proposal,
    ProposalStatusChoices,
    ProposalTemplate,
    Quote,
    QuoteLineItem,
    QuoteServiceLine,
    QuoteStatusChoices,
    ShippingMarkupRule,
)
from quoting.serializers import (
    PriceCalcRequestSerializer,
    PricingRuleSerializer,
    ProposalListSerializer,
    ProposalPasswordVerifySerializer,
    ProposalPartialApprovalSerializer,
    ProposalRevisionSerializer,
    ProposalSerializer,
    ProposalTemplateListSerializer,
    ProposalTemplateSerializer,
    QuoteLineItemSerializer,
    QuoteListSerializer,
    QuoteSerializer,
    QuoteServiceLineSerializer,
    ShippingCalcRequestSerializer,
    ShippingMarkupRuleSerializer,
)
from quoting.services.pricing_engine import QuoteConverter
from quoting.tasks import send_proposal_email_task


@extend_schema_view(
    send_to_client=extend_schema(
        request=None,
        responses={
            200: QuoteSerializer,
            400: OpenApiResponse(description="Cannot send quote in current status"),
        },
    ),
    approve=extend_schema(
        request=None,
        responses={
            200: QuoteSerializer,
            400: OpenApiResponse(description="Cannot approve quote in current status"),
        },
    ),
    reject=extend_schema(
        request=None,
        responses={200: QuoteSerializer},
    ),
    request_revision=extend_schema(
        request=None,
        responses={200: QuoteSerializer},
    ),
    convert_to_order=extend_schema(
        request=None,
        responses={
            200: inline_serializer(
                name="QuoteConvertToOrderResponse",
                fields={
                    "quote_code": serializers.CharField(),
                    "client_order_id": serializers.IntegerField(),
                    "purchase_order_ids": serializers.ListField(
                        child=serializers.IntegerField()
                    ),
                },
            ),
            400: OpenApiResponse(description="Conversion failed"),
        },
    ),
    create_revision=extend_schema(
        request=None,
        responses={201: QuoteSerializer},
    ),
    suggested_template=extend_schema(
        operation_id="quote_suggested_template",
        summary="Suggest proposal template for a quote",
        description=(
            "Auto-suggests Merchandise / Service / Mixed based on quote line items "
            "and service lines, then returns the best matching ProposalTemplate."
        ),
        responses={
            200: inline_serializer(
                name="QuoteSuggestedTemplateResponse",
                fields={
                    "investment_type": serializers.CharField(),
                    "suggested_template_id": serializers.IntegerField(allow_null=True),
                    "suggested_template_name": serializers.CharField(allow_null=True),
                    "suggested_template_type": serializers.CharField(allow_null=True),
                    "suggested_template_description": serializers.CharField(
                        allow_null=True
                    ),
                    "line_items_count": serializers.IntegerField(),
                    "service_lines_count": serializers.IntegerField(),
                },
            ),
        },
    ),
)
class QuoteViewSet(viewsets.ModelViewSet):
    queryset = Quote.objects.select_related(
        "client", "prepared_by", "project", "proposal"
    ).prefetch_related("line_items", "line_items__pricing_rule", "service_lines")
    serializer_class = QuoteSerializer
    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        CustomOrderingFilter,
        AudienceFilter,
    ]
    filterset_fields = ["status", "client", "project"]
    search_fields = ["code", "title", "client__name"]
    ordering = ["-created_at"]
    ordering_fields = [
        "created_at",
        "code",
        "title",
        "client__name",
        "project__name",
        "status",
        "total",
    ]
    ordering_field_map = {
        "client_name": "client__name",
    }
    audience_lookups = client_company_audience_lookups("client")

    def get_serializer_class(self):
        if self.action == "list":
            return QuoteListSerializer
        return QuoteSerializer

    @action(detail=True, methods=["post"])
    def send_to_client(self, request, pk=None):
        quote = self.get_object()
        if quote.status not in [
            QuoteStatusChoices.DRAFT,
            QuoteStatusChoices.PENDING_REVIEW,
        ]:
            return Response(
                {"error": f"Cannot send quote in '{quote.status}' status"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        quote.status = QuoteStatusChoices.SENT
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        quote = self.get_object()
        if quote.status != QuoteStatusChoices.SENT:
            return Response(
                {"error": f"Cannot approve quote in '{quote.status}' status"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        quote.status = QuoteStatusChoices.APPROVED
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        quote = self.get_object()
        quote.status = QuoteStatusChoices.REJECTED
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def request_revision(self, request, pk=None):
        quote = self.get_object()
        quote.status = QuoteStatusChoices.REVISION_REQUESTED
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def convert_to_order(self, request, pk=None):
        quote = self.get_object()
        try:
            result = QuoteConverter.convert_to_order(quote)
            return Response(
                {
                    "quote_code": result["quote"].code,
                    "client_order_id": result["client_order"].pk,
                    "purchase_order_ids": [po.pk for po in result["purchase_orders"]],
                }
            )
        except (ValueError, ValidationError) as e:
            if isinstance(e, ValidationError):
                detail = e.message_dict if hasattr(e, "message_dict") else e.messages
            else:
                detail = str(e)
            return Response({"error": detail}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=["post"])
    def create_revision(self, request, pk=None):
        original = self.get_object()
        new_quote = Quote.objects.create(
            client=original.client,
            project=original.project,
            prepared_by=original.prepared_by,
            title=original.title,
            notes=original.notes,
            client_message=original.client_message,
            tax_rate=original.tax_rate,
            shipping_cost=original.shipping_cost,
            shipping_estimate=original.shipping_estimate,
            ship_to_address=original.ship_to_address,
            status=QuoteStatusChoices.DRAFT,
            version=original.version + 1,
            parent_quote=original,
        )
        for li in original.line_items.all():
            li.pk = None
            li.quote = new_quote
            li.save()
        for sl in original.service_lines.all():
            sl.pk = None
            sl.quote = new_quote
            sl.save()
        new_quote.recalculate_totals()
        return Response(QuoteSerializer(new_quote).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="suggested-template")
    def suggested_template(self, request, pk=None):
        from quoting.services.proposal_builder import (
            determine_investment_section_type,
            pick_template_for_quote,
        )

        quote = self.get_object()
        investment_type = determine_investment_section_type(quote)
        template = pick_template_for_quote(quote)

        return Response(
            {
                "investment_type": investment_type,
                "suggested_template_id": template.id if template else None,
                "suggested_template_name": template.name if template else None,
                "suggested_template_type": (
                    template.template_type if template else None
                ),
                "suggested_template_description": (
                    template.description if template else None
                ),
                "line_items_count": quote.line_items.count(),
                "service_lines_count": quote.service_lines.count(),
            }
        )

    @extend_schema(
        operation_id="quote_calculate_price",
        summary="Preview quote line pricing",
        description="Calculates client pricing for a line item without saving anything.",
        request=PriceCalcRequestSerializer,
        responses={
            200: inline_serializer(
                name="QuotePriceCalcResponse",
                fields={
                    "category": serializers.CharField(),
                    "rule_name": serializers.CharField(),
                    "formula": serializers.CharField(),
                    "assembled_cost": serializers.CharField(),
                    "client_unit_price": serializers.CharField(),
                    "quantity": serializers.IntegerField(),
                    "line_subtotal": serializers.CharField(),
                    "one_time_fees": serializers.CharField(),
                    "line_total": serializers.CharField(),
                    "margin_per_unit": serializers.CharField(),
                    "markup_base": serializers.CharField(allow_null=True),
                },
            ),
            400: OpenApiResponse(
                description="No active pricing rule found for category"
            ),
        },
    )
    @action(detail=False, methods=["post"])
    def calculate_price(self, request):
        """Preview price calculation without saving."""
        from quoting.services.markup_basis import apply_product_cost_to_components

        ser = PriceCalcRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        rule = PricingRule.objects.filter(
            category=d["category"], is_active=True
        ).first()
        if not rule:
            return Response(
                {"error": f"No pricing rule for category '{d['category']}'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        components = {
            k: d[k]
            for k in [
                "blank_cost",
                "print_cost",
                "tagging_cost",
                "decoration_cost",
                "item_cost",
            ]
            if d.get(k) is not None
        }
        product = d.get("product_id")
        if product is not None:
            components = apply_product_cost_to_components(
                components,
                product,
                client=d.get("client_id"),
                project=d.get("project_id"),
                cost_components=rule.cost_components,
                use_baseline=rule.use_baseline_cost,
            )
        assembled = sum(components.values()) if components else Decimal("0")
        unit_price = rule.calculate_unit_price(components, d.get("range_price"))
        qty = d["quantity"]
        fees = rule.calculate_one_time_fees()

        return Response(
            {
                "category": d["category"],
                "rule_name": rule.name,
                "formula": rule.formula_display,
                "assembled_cost": str(assembled),
                "client_unit_price": str(unit_price),
                "quantity": qty,
                "line_subtotal": str(unit_price * qty),
                "one_time_fees": str(fees),
                "line_total": str(unit_price * qty + fees),
                "margin_per_unit": str(unit_price - assembled),
                "markup_base": (
                    str(components.get("blank_cost") or components.get("item_cost") or "")
                    if product is not None
                    else None
                ),
            }
        )

    @extend_schema(
        operation_id="quote_calculate_shipping",
        summary="Preview shipping markup",
        description="Calculates client facing shipping cost from actual shipping cost.",
        request=ShippingCalcRequestSerializer,
        responses={
            200: inline_serializer(
                name="QuoteShippingCalcResponse",
                fields={
                    "actual_cost": serializers.CharField(),
                    "client_cost": serializers.CharField(),
                    "markup_amount": serializers.CharField(),
                },
            ),
        },
    )
    @action(detail=False, methods=["post"])
    def calculate_shipping(self, request):
        ser = ShippingCalcRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rule = ShippingMarkupRule.objects.filter(is_active=True).first()
        actual = ser.validated_data["actual_cost"]
        if rule:
            client_cost = rule.calculate(actual)
        else:
            client_cost = (actual * Decimal("1.15") + Decimal("2.00")).quantize(
                Decimal("0.001")
            )
        return Response(
            {
                "actual_cost": str(actual),
                "client_cost": str(client_cost),
                "markup_amount": str(client_cost - actual),
            }
        )


class QuoteLineItemViewSet(viewsets.ModelViewSet):
    serializer_class = QuoteLineItemSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["quote"]

    def get_queryset(self):
        return QuoteLineItem.objects.select_related("product", "vendor", "pricing_rule")

    def perform_create(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_update(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_destroy(self, instance):
        quote = instance.quote
        instance.delete()
        quote.recalculate_totals()


class QuoteServiceLineViewSet(viewsets.ModelViewSet):
    serializer_class = QuoteServiceLineSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["quote"]

    def get_queryset(self):
        return QuoteServiceLine.objects.select_related("vendor_service")

    def perform_create(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_update(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_destroy(self, instance):
        quote = instance.quote
        instance.delete()
        quote.recalculate_totals()


class PricingRuleViewSet(viewsets.ModelViewSet):
    queryset = PricingRule.objects.filter(is_active=True)
    serializer_class = PricingRuleSerializer


class ShippingMarkupRuleViewSet(viewsets.ModelViewSet):
    queryset = ShippingMarkupRule.objects.all()
    serializer_class = ShippingMarkupRuleSerializer


class ProposalTemplateViewSet(viewsets.ModelViewSet):
    queryset = ProposalTemplate.objects.select_related("created_by").prefetch_related(
        "merch_items"
    )
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    filter_backends = [DjangoFilterBackend, SearchFilter, CustomOrderingFilter]
    filterset_fields = ["merch_items", "created_by"]
    search_fields = ["name", "description"]
    ordering_fields = ["created_at", "name"]
    ordering = ["-created_at"]

    def get_serializer_class(self):
        if self.action == "list":
            return ProposalTemplateListSerializer
        return ProposalTemplateSerializer

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=True, methods=["post"], url_path="save_design")
    def save_design(self, request, pk=None):
        """
        Called by the GrapesJS template builder when Michael saves a template design.

        POST /api/v1/quoting/proposal-templates/{id}/save_design/
        Body: { "json_design": {...grapesjs state...}, "html_design": "..." }

        Only updates the design fields — does not touch name, merch_items, etc.
        Returns the full updated template.
        """
        template = self.get_object()
        json_design = request.data.get("json_design")
        html_design = request.data.get("html_design", "")

        if json_design is None:
            return Response(
                {"error": "json_design is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        template.json_design = json_design
        template.html_design = html_design
        template.save(update_fields=["json_design", "html_design"])

        return Response(ProposalTemplateSerializer(template, context={"request": request}).data)


@extend_schema_view(
    send=extend_schema(
        request=None,
        responses={
            202: ProposalSerializer,
            400: OpenApiResponse(description="Cannot send proposal in current status"),
        },
    ),
)
class ProposalViewSet(viewsets.ModelViewSet):
    queryset = Proposal.objects.select_related("quote", "quote__client", "client")
    filter_backends = [
        DjangoFilterBackend,
        CustomOrderingFilter,
        SearchFilter,
        AudienceFilter,
    ]
    filterset_fields = ["quote", "status", "client"]
    search_fields = ["client_email", "title", "id", "status"]
    ordering_fields = [
        "id",
        "client_email",
        "status",
        "expiry_date",
    ]
    ordering = ["-created_at"]
    http_method_names = ["get", "post", "patch","head", "options"]
    audience_lookups = client_company_audience_lookups("client")

    def get_serializer_class(self):
        if self.action == "list":
            return ProposalListSerializer
        return ProposalSerializer

    @action(detail=True, methods=["post"], url_path="save_design")
    def save_design(self, request, pk=None):
        """
        Called by the GrapesJS proposal editor when staff saves their edits.

        POST /api/v1/quoting/proposals/{id}/save_design/
        Body: { "json_design": {...grapesjs state...}, "html_design": "..." }

        Only allowed while proposal is in DRAFT status.
        Returns the updated proposal.
        """
        proposal = self.get_object()
        if proposal.status != ProposalStatusChoices.DRAFT:
            return Response(
                {"error": f"Cannot edit proposal design after it has been {proposal.status}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        json_design = request.data.get("json_design")
        html_design = request.data.get("html_design", "")

        if json_design is None:
            return Response(
                {"error": "json_design is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        proposal.json_design = json_design
        proposal.html_design = html_design
        proposal.save(update_fields=["json_design", "html_design", "updated_at"])

        return Response(ProposalSerializer(proposal, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        import logging
        _logger = logging.getLogger(__name__)

        proposal = self.get_object()
        if not proposal.can_send():
            return Response(
                {"error": f"Cannot send proposal in '{proposal.status}' status."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not proposal.html_design.strip():
            return Response(
                {"error": "Proposal has no HTML design to send."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        html = proposal.html_design or ""
        has_quote_block = (
            "data-proposal-quote-section" in html or "class=\"line-items\"" in html
        )
        quote_has_items = False
        if hasattr(proposal, "quote") and proposal.quote:
            quote_has_items = (
                proposal.quote.line_items.exists() or proposal.quote.service_lines.exists()
            )
        if not has_quote_block and quote_has_items:
            _logger.warning(
                "Proposal %s (quote %s) sent without a pricing/quote block in html_design. "
                "The frontend Quotation block may not have been injected.",
                proposal.pk,
                proposal.quote_id,
            )

        now = timezone.now()
        if proposal.expiry_date and proposal.expiry_date < now:
            return Response(
                {"error": "Proposal expiry date is in the past."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        proposal_id = proposal.pk
        try:
            with transaction.atomic():
                proposal.mark_sending()
                proposal.save(
                    update_fields=[
                        "status",
                        "send_error",
                        "expiry_date",
                        "updated_at",
                    ]
                )
                transaction.on_commit(
                    lambda: send_proposal_email_task.delay(proposal_id)
                )
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            ProposalSerializer(proposal).data,
            status=status.HTTP_202_ACCEPTED,
        )

    @action(detail=True, methods=["get"], url_path="conversion-questions")
    def conversion_questions(self, request, pk=None):
        """GET interactive conversion Q&A cards for Jana."""
        proposal = self.get_object()
        from quoting.services.conversion_interview import get_conversion_questions

        return Response(get_conversion_questions(proposal))

    @action(detail=True, methods=["post"], url_path="conversion-answers")
    def conversion_answers(self, request, pk=None):
        """
        Jana submits conversion Q&A answers, then convert_to_order runs.
        Body: { "answers": { "ship_to": 12, "is_rush": false, "vendor_instructions": "..." } }
        """
        proposal = self.get_object()
        answers = request.data.get("answers")
        if not isinstance(answers, dict):
            return Response(
                {"error": "answers object is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from quoting.services.conversion_interview import submit_conversion_answers

        try:
            result = submit_conversion_answers(
                proposal, answers, user=request.user
            )
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if not result.get("success"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)

        proposal.refresh_from_db()
        return Response(
            {
                **result,
                "proposal": ProposalSerializer(proposal, context={"request": request}).data,
            }
        )


@extend_schema_view(
    retrieve=extend_schema(
        parameters=[
            OpenApiParameter(
                name="action",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                enum=["approve", "reject", "revision"],
                description=(
                    "Client action. GET to read the proposal. "
                    "Use approve or reject via GET or POST. "
                    'Use revision via POST with body {"comment": "..."}.'
                ),
            ),
        ],
        request=ProposalRevisionSerializer,
        responses={
            200: ProposalSerializer,
            400: OpenApiResponse(description="Invalid or missing action / proposal status"),
            404: OpenApiResponse(description="Proposal not found or expired"),
            405: OpenApiResponse(description="Revision must be submitted via POST"),
        },
    ),
)
class PublicProposalViewSet(viewsets.ModelViewSet):
    queryset = Proposal.objects.select_related("quote", "quote__client", "client")
    serializer_class = ProposalSerializer
    lookup_field = "public_token"
    lookup_url_kwarg = "public_token"
    permission_classes = [AllowAny]
    authentication_classes = []
    http_method_names = ["get", "post", "head", "options"]

    def retrieve(self, request, *args, **kwargs):
        proposal = self.get_object()
        if proposal.is_expired:
            raise Http404()
        action = request.query_params.get("action")
        serializer = self.get_serializer(proposal)

        if request.method == "GET" and not action:
            return Response(serializer.data)

        if request.method == "POST" and not action:
            return Response(
                {"error": "Missing required query parameter: action"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if action == "revision" and request.method != "POST":
            return Response(
                {"error": "Revision must be submitted via POST with a comment body."},
                status=status.HTTP_405_METHOD_NOT_ALLOWED,
            )

        if action not in ("approve", "reject", "revision"):
            return Response(
                {
                    "error": (
                        f"Invalid action '{action}'. "
                        "Must be one of: approve, reject, revision."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                if action == "approve":
                    approve_payload = ProposalPartialApprovalSerializer(
                        data=request.data or {}
                    )
                    approve_payload.is_valid(raise_exception=True)

                    if proposal.quote_id is not None:
                        selected_line_ids, selected_service_ids = (
                            self._resolve_partial_approval_selection(
                                proposal,
                                approve_payload.validated_data,
                            )
                        )
                        proposal.approved_line_item_ids = selected_line_ids
                        proposal.approved_service_line_ids = selected_service_ids

                    proposal.mark_approved()
                    proposal.save()
                    if proposal.quote_id is not None:
                        import logging as _logging

                        from quoting.services.conversion_interview import (
                            needs_conversion_qa,
                            start_conversion_interview,
                        )
                        from quoting.services.badges import create_conversion_qa_badge
                        from quoting.services.fanout import ProposalApprovalFanOut

                        if needs_conversion_qa(proposal):
                            # Gate: Jana must answer conversion Q&A before CO/PO creation
                            start_conversion_interview(proposal)
                            proposal_id = proposal.pk

                            def _qa_badge():
                                from quoting.models import Proposal as ProposalModel

                                create_conversion_qa_badge(
                                    ProposalModel.objects.get(pk=proposal_id)
                                )

                            transaction.on_commit(_qa_badge)
                        else:
                            fan_result = ProposalApprovalFanOut.execute(proposal)
                            if not fan_result.get("success"):
                                _logging.getLogger(__name__).warning(
                                    "Proposal %s approved but fan-out failed: %s",
                                    proposal.pk, fan_result.get("error"),
                                )
                            else:
                                proposal.refresh_from_db()
                elif action == "reject":
                    proposal.mark_rejected()
                    proposal.save()
                else:
                    revision = ProposalRevisionSerializer(data=request.data)
                    revision.is_valid(raise_exception=True)
                    proposal.mark_revision_requested(revision.validated_data["comment"])
                    proposal.save()
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except serializers.ValidationError as exc:
            return Response(exc.detail, status=status.HTTP_400_BAD_REQUEST)

        data = self.get_serializer(proposal).data
        from quoting.models import ConversionInterview

        interview = ConversionInterview.objects.filter(proposal=proposal).first()
        if (
            action == "approve"
            and interview is not None
            and interview.is_pending
            and proposal.status != "converted"
        ):
            from quoting.services.conversion_interview import get_conversion_questions

            data = {
                **data,
                "needs_conversion_answers": True,
                "conversion_qa": get_conversion_questions(proposal),
            }
        return Response(data)

    def _resolve_partial_approval_selection(self, proposal, payload: dict):
        quote = proposal.quote
        all_line_ids = list(quote.line_items.values_list("id", flat=True))
        all_service_ids = list(quote.service_lines.values_list("id", flat=True))

        provided_line_ids = payload.get("approved_line_item_ids")
        provided_service_ids = payload.get("approved_service_line_ids")

        if provided_line_ids is None and provided_service_ids is None:
            # Full approval (default): keep null selections.
            return None, None

        selected_line_ids = (
            sorted(set(int(i) for i in provided_line_ids))
            if provided_line_ids is not None
            else all_line_ids
        )
        selected_service_ids = (
            sorted(set(int(i) for i in provided_service_ids))
            if provided_service_ids is not None
            else all_service_ids
        )

        invalid_line_ids = sorted(set(selected_line_ids) - set(all_line_ids))
        if invalid_line_ids:
            raise serializers.ValidationError(
                {
                    "approved_line_item_ids": (
                        "Some selected line items do not belong to this quote: "
                        f"{invalid_line_ids}"
                    )
                }
            )
        invalid_service_ids = sorted(set(selected_service_ids) - set(all_service_ids))
        if invalid_service_ids:
            raise serializers.ValidationError(
                {
                    "approved_service_line_ids": (
                        "Some selected service lines do not belong to this quote: "
                        f"{invalid_service_ids}"
                    )
                }
            )

        if (
            (all_line_ids or all_service_ids)
            and not selected_line_ids
            and not selected_service_ids
        ):
            raise serializers.ValidationError(
                "At least one line item or service line must be approved."
            )

        return selected_line_ids, selected_service_ids


@extend_schema(
    request=ProposalPasswordVerifySerializer,
    responses={
        200: inline_serializer(
            name="ProposalPasswordVerifyResponse",
            fields={"valid": serializers.BooleanField()},
        ),
        400: OpenApiResponse(description="Invalid password or proposal not protected"),
        404: OpenApiResponse(description="Proposal not found or expired"),
    },
)
class PublicProposalVerifyPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, public_token):
        proposal = get_object_or_404(Proposal, public_token=public_token)
        if proposal.is_expired:
            raise Http404()
        if not proposal.is_password_protected:
            return Response({"valid": True})

        serializer = ProposalPasswordVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if proposal.check_proposal_password(serializer.validated_data["password"]):
            return Response({"valid": True})

        return Response(
            {"valid": False, "error": "Invalid password."},
            status=status.HTTP_400_BAD_REQUEST,
        )

import logging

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
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from app.utils.filters import AudienceFilter, client_company_audience_lookups
from app.utils.ordering import CustomOrderingFilter
from quoting.interview_schema import get_schema
from quoting.models import (
    Proposal,
    ProposalInterview,
    ProposalStatusChoices,
    ProposalTemplate,
)
from quoting.serializers import (
    ProposalFromFirefliesSerializer,
    ProposalFromMarkdownSerializer,
    ProposalInterviewDetailSerializer,
    ProposalInterviewExtractFromFirefliesSerializer,
    ProposalInterviewSubmitSerializer,
    ProposalListSerializer,
    ProposalPasswordVerifySerializer,
    ProposalPartialApprovalSerializer,
    ProposalRevisionSerializer,
    ProposalSerializer,
    ProposalTemplateListSerializer,
    ProposalTemplateSerializer,
)
from quoting.services.fireflies_interview_extract import (
    extract_interview_answers_from_meetings,
)
from quoting.services.proposal_interview import (
    resolve_client_for_interview,
    resolve_quote_for_interview,
    submit_proposal_interview,
    to_sections_array,
)
from quoting.tasks import send_proposal_email_task

logger = logging.getLogger(__name__)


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
    search_fields = ["code", "client_email", "title", "id", "status"]
    ordering_fields = [
        "id",
        "code",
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
        proposal = self.get_object()
        if not proposal.can_send():
            return Response(
                {"error": f"Cannot send proposal in '{proposal.status}' status."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not (proposal.html_design or "").strip():
            return Response(
                {"error": "Proposal has no HTML design to send."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        html = proposal.html_design or ""
        has_quote_block = (
            "data-proposal-quote-section" in html or 'class="line-items"' in html
        )
        quote_has_items = False
        if proposal.quote_id:
            quote_has_items = (
                proposal.quote.line_items.exists()
                or proposal.quote.service_lines.exists()
            )
        if not has_quote_block and quote_has_items:
            logger.warning(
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
                locked = Proposal.objects.select_for_update().get(pk=proposal_id)
                if not locked.can_send():
                    return Response(
                        {
                            "error": (
                                f"Cannot send proposal in '{locked.status}' status."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                locked.mark_sending()
                locked.save(
                    update_fields=[
                        "status",
                        "send_error",
                        "expiry_date",
                        "updated_at",
                    ]
                )
                proposal = locked
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            send_proposal_email_task.delay(proposal_id)
        except Exception as exc:
            logger.exception(
                "Failed to queue proposal email task (proposal_id=%s)", proposal_id
            )
            proposal.mark_failed(f"Failed to queue email task: {exc}")
            proposal.save(
                update_fields=["status", "send_error", "failed_at", "updated_at"]
            )
            return Response(
                {"error": "Could not queue proposal email. Please retry."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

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
                    else:
                        from quoting.services.fanout import ProposalApprovalFanOut

                        fan_result = ProposalApprovalFanOut.execute(proposal)
                        if not fan_result.get("success"):
                            logger.warning(
                                "Standalone proposal %s approved but project fan-out failed: %s",
                                proposal.pk,
                                fan_result.get("error"),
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


class ProposalInterviewSchemaView(APIView):
    """GET /api/v1/quoting/proposal-interview-schema/"""

    @extend_schema(
        summary="Get proposal interview question schema",
        responses={200: dict},
    )
    def get(self, request):
        return Response(get_schema())


class ProposalInterviewExtractFromFirefliesView(APIView):
    """POST /api/v1/quoting/proposal-interviews/extract-from-fireflies/"""

    @extend_schema(
        summary="Extract proposal interview answers from Fireflies meeting(s)",
        description=(
            "Read-only. Pulls transcript(s) from stored FirefliesMeeting rows and "
            "returns partial ProposalInterview answers (client_problem, deliverables, "
            "timeline, custom_exclusions, engagement_types, catalyst). "
            "Frontend should pre-fill the Q&A form; user completes remaining fields and "
            "submits via proposal-interviews/submit/."
        ),
        request=ProposalInterviewExtractFromFirefliesSerializer,
        responses={200: dict, 400: dict},
    )
    def post(self, request):
        serializer = ProposalInterviewExtractFromFirefliesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        result = extract_interview_answers_from_meetings(
            meeting_db_ids=data.get("meeting_db_ids") or [],
            fireflies_ids=data.get("fireflies_ids") or [],
        )
        if not result.get("success"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK)


class ProposalInterviewDetailView(APIView):
    """GET /api/v1/quoting/proposal-interviews/{id}/"""

    @extend_schema(
        summary="Get proposal interview answers and generated sections",
        responses={200: ProposalInterviewDetailSerializer, 404: dict},
    )
    def get(self, request, pk):
        interview = get_object_or_404(
            ProposalInterview.objects.select_related("quote", "proposal", "client"),
            pk=pk,
        )
        return Response(
            ProposalInterviewDetailSerializer(interview, context={"request": request}).data
        )


class ProposalInterviewSubmitView(APIView):
    """POST /api/v1/quoting/proposal-interviews/submit/"""

    @extend_schema(
        summary="Submit proposal interview (one-shot)",
        request=ProposalInterviewSubmitSerializer,
        responses={201: dict, 200: dict, 400: dict},
    )
    def post(self, request):
        """
        One-shot submit: client/quote + all answers in one request.
        Validates, generates AI sections, creates plain draft proposal metadata.
        """
        serializer = ProposalInterviewSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            client = resolve_client_for_interview(
                quote_id=data.get("quote_id"),
                client_id=data.get("client_id"),
                client_email=data.get("client_email") or "",
                client_name=data.get("client_name") or "",
            )
            quote = resolve_quote_for_interview(data.get("quote_id"))
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        result = submit_proposal_interview(
            client=client,
            quote=quote,
            title=data.get("title") or "",
            answers=data["answers"],
            template_id=data.get("template_id"),
        )
        if result.get("error"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)

        interview = ProposalInterview.objects.filter(id=result.get("interview_id")).first()
        payload = {
            "interview_id": result.get("interview_id"),
            "already_exists": result.get("already_exists", False),
            "llm_fallback": result.get("llm_fallback", False),
            "generated_sections": (
                result.get("generated_sections")
                or (interview.generated_sections if interview else {})
            ),
            "sections": result.get("sections") or to_sections_array(
                result.get("generated_sections")
                or (interview.generated_sections if interview else {})
            ),
        }
        return Response(
            payload,
            status=status.HTTP_201_CREATED if not result.get("already_exists") else status.HTTP_200_OK,
        )


def _meeting_context_text(meeting) -> str:
    body = (meeting.transcript_text or "").strip()
    if body:
        return body
    summary = (meeting.summary or "").strip()
    if summary:
        return f"[SUMMARY ONLY — no full transcript]\n{summary}"
    return ""


def _load_fireflies_meeting(*, meeting_db_id=None, fireflies_id: str = ""):
    from integration.models.fireflies import FirefliesMeeting

    if meeting_db_id:
        meeting = FirefliesMeeting.objects.filter(pk=meeting_db_id).first()
        if meeting is None:
            return None, f"meeting_db_id not found: {meeting_db_id}"
        return meeting, None
    meeting = FirefliesMeeting.objects.filter(fireflies_id=fireflies_id).first()
    if meeting is None:
        return None, f"fireflies_id not found: {fireflies_id}"
    return meeting, None


def _resolve_client_and_quote_for_transcript(
    *,
    quote_id=None,
    client_id=None,
    client_email: str = "",
):
    """Resolve quote/client without touching ProposalInterview."""
    from quoting.models import Quote
    from user.constants import UserRoleChoices
    from user.models import User

    quote = None
    client = None
    email = (client_email or "").strip()

    if quote_id:
        quote = (
            Quote.objects.select_related("client", "prepared_by")
            .prefetch_related("line_items", "service_lines")
            .filter(id=quote_id)
            .first()
        )
        if quote is None:
            raise ValueError(f"Quote {quote_id} not found")
        client = quote.client
        if not email and client is not None:
            email = client.email or ""
        if not email:
            raise ValueError("Quote has no client email — provide client_email.")
        return client, quote, email

    if client_id:
        client = User.objects.filter(id=client_id, role=UserRoleChoices.CLIENT).first()
        if client is None:
            client = User.objects.filter(id=client_id).first()
        if client is None:
            raise ValueError(f"Client {client_id} not found")
        email = email or (client.email or "")
        if not email:
            raise ValueError("client_email is required when the client has no email.")
        return client, None, email

    if not email:
        raise ValueError("Provide quote_id, client_id, or client_email.")
    client = User.objects.filter(role=UserRoleChoices.CLIENT, email__iexact=email).first()
    return client, None, email


class ProposalFromFirefliesView(APIView):
    """POST /api/v1/quoting/proposals/from-fireflies/ — generate sections only (no Proposal)."""

    @extend_schema(
        summary="Generate proposal sections from a Fireflies meeting transcript",
        description=(
            "Loads stored FirefliesMeeting transcript_text (or summary fallback), generates "
            "proposal sections via generate_proposal_sections (same path as proposal-interviews/"
            "submit). Returns generated_sections and sections for frontend review. Does NOT "
            "create quoting.Proposal or ProposalInterview."
        ),
        request=ProposalFromFirefliesSerializer,
        responses={201: dict, 400: dict},
    )
    def post(self, request):
        from quoting.services.proposal_from_transcript import (
            generate_proposal_sections_from_transcript,
        )

        serializer = ProposalFromFirefliesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        meeting, err = _load_fireflies_meeting(
            meeting_db_id=data.get("meeting_db_id"),
            fireflies_id=data.get("fireflies_id") or "",
        )
        if err:
            return Response({"success": False, "error": err}, status=status.HTTP_400_BAD_REQUEST)

        context = _meeting_context_text(meeting)
        if not context:
            return Response(
                {
                    "success": False,
                    "error": "Selected meeting has no transcript or summary yet",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            client, quote, email = _resolve_client_and_quote_for_transcript(
                quote_id=data.get("quote_id"),
                client_id=data.get("client_id"),
                client_email=data.get("client_email") or "",
            )
        except ValueError as exc:
            return Response({"success": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        title = (data.get("title") or "").strip() or (meeting.title or "").strip()
        result = generate_proposal_sections_from_transcript(
            transcript_text=context,
            client=client,
            client_email=email,
            title=title,
            project_type=data.get("project_type") or "other",
            quote=quote,
        )
        if result.get("error") or result.get("success") is False:
            return Response(result, status=status.HTTP_400_BAD_REQUEST)

        result["meeting_db_id"] = meeting.pk
        result["fireflies_id"] = meeting.fireflies_id
        return Response(result, status=status.HTTP_201_CREATED)


class ProposalFromMarkdownView(APIView):
    """POST /api/v1/quoting/proposals/from-markdown/ — generate sections only (no Proposal)."""

    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        summary="Generate proposal sections from an uploaded Markdown transcript",
        description=(
            "Accepts multipart/form-data with a .md file. File contents are passed directly "
            "to generate_proposal_sections. Returns generated_sections and sections for frontend "
            "review. Does NOT create quoting.Proposal or ProposalInterview."
        ),
        request=ProposalFromMarkdownSerializer,
        responses={201: dict, 400: dict},
    )
    def post(self, request):
        from pathlib import Path

        from quoting.services.proposal_from_transcript import (
            generate_proposal_sections_from_transcript,
        )

        serializer = ProposalFromMarkdownSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        uploaded = data["file"]

        try:
            raw = uploaded.read()
            text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        except UnicodeDecodeError:
            return Response(
                {"success": False, "error": "File must be valid UTF-8 text"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        text = (text or "").strip()
        if not text:
            return Response(
                {"success": False, "error": "Transcript file is empty"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            client, quote, email = _resolve_client_and_quote_for_transcript(
                quote_id=data.get("quote_id"),
                client_id=data.get("client_id"),
                client_email=data.get("client_email") or "",
            )
        except ValueError as exc:
            return Response({"success": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        title = (data.get("title") or "").strip()
        if not title:
            title = Path(getattr(uploaded, "name", "") or "").stem.strip()

        result = generate_proposal_sections_from_transcript(
            transcript_text=text,
            client=client,
            client_email=email,
            title=title,
            project_type=data.get("project_type") or "other",
            quote=quote,
        )
        if result.get("error") or result.get("success") is False:
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_201_CREATED)

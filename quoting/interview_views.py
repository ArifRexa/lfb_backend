from __future__ import annotations

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from quoting.interview_schema import get_schema
from quoting.models import ProposalInterview
from quoting.serializers import (
    ProposalInterviewDetailSerializer,
    ProposalInterviewExtractFromFirefliesSerializer,
    ProposalInterviewSubmitSerializer,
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
            "timeline, custom_exclusions, engagement_types, catalyst) plus source quotes. "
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

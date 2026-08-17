"""
Tests for Fireflies / Markdown → interview extract → submit → proposal save.

Stage 1: from-fireflies / from-markdown return partial interview answers (no Proposal/Interview).
Stage 2: proposal-interviews/submit generates sections from completed answers.
Stage 3: POST /api/v1/quoting/proposals/ persists final edited designs.

Run:
    uv run python manage.py test quoting.tests.test_proposal_from_transcript -v2
"""

from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from integration.models.fireflies import FirefliesMeeting
from quoting.models import Proposal, ProposalInterview, ProposalStatusChoices, ProposalTemplate
from quoting.services.proposal_from_transcript import compose_proposal_designs_from_sections
from user.constants import UserRoleChoices
from user.models import User


def _make_user(email, name, role=UserRoleChoices.ADMIN, **overrides):
    defaults = {
        "email": email,
        "username": email,
        "name": name,
        "role": role,
    }
    defaults.update(overrides)
    user = User(**defaults)
    user.set_unusable_password()
    user.save()
    return user


def _make_meeting(**overrides):
    defaults = {
        "fireflies_id": "ff-quoting-proposal-001",
        "title": "Discovery Call — Acme Merch",
        "meeting_date": timezone.now(),
        "duration_minutes": 45,
        "transcript_text": (
            "Client: We need 500 custom tees for our Q3 launch. "
            "LFB: Timeline is eight weeks. Budget around 12k."
        ),
        "summary": "Discussed Q3 merch launch.",
        "status": "processed",
    }
    defaults.update(overrides)
    return FirefliesMeeting.objects.create(**defaults)


def _partial_extracted_answers():
    return {
        "client_problem": "Q3 merch launch needs 500 custom tees.",
        "deliverables": "500 custom tees",
        "engagement_types": ["merchandise"],
        "catalyst": "follow_up",
        "custom_exclusions": "",
    }


def _complete_interview_answers(**overrides):
    answers = {
        "engagement_types": ["merchandise"],
        "client_relationship": "new",
        "verticals": ["merch_production"],
        "discovery": "already_done",
        "design_grade": "professional",
        "catalyst": "follow_up",
        "client_problem": "Q3 merch launch needs 500 custom tees.",
        "lfb_pov": "Build durable merch infrastructure.",
        "deliverables": "500 custom tees",
        "timeline": {
            "start_date": "2026-09-01",
            "target_end_date": "2026-11-01",
            "hard_deadline": None,
        },
        "billing_model": "project",
        "custom_exclusions": "",
        "familiarity": "warm",
        "decision_style": "pragmatic",
        "ambition_vs_stability": "stability",
    }
    answers.update(overrides)
    return answers


def _fake_sections_result(**_kwargs):
    sections = {
        "personal_letter": {"body": "Dear Acme,\n\nThanks for the call.\n\nBest,\nMichael"},
        "context": {"body": "Q3 merch launch for Acme."},
        "point_of_view": {"body": "Build lasting brand merch infrastructure."},
        "approach": {"body": "Source, decorate, and deliver 500 tees."},
        "scope_of_work": {"included": "500 custom tees", "excluded": ""},
        "timeline": {"intro": "Eight weeks from kickoff.", "phases": []},
        "terms": {"body": "50% deposit to begin. Valid 30 days."},
    }
    return {
        "success": True,
        "sections": sections,
        "sections_text": {
            "personal_letter": sections["personal_letter"]["body"],
            "context": sections["context"]["body"],
            "point_of_view": sections["point_of_view"]["body"],
            "approach": sections["approach"]["body"],
            "scope_of_work": "500 custom tees",
            "timeline": "Eight weeks from kickoff.",
            "terms": sections["terms"]["body"],
        },
        "llm_fallback": False,
        "error": None,
    }


class ProposalFromTranscriptAPITests(APITestCase):
    def setUp(self):
        self.staff = _make_user("quoting-staff@example.com", "Staff", role=UserRoleChoices.ADMIN)
        self.proposal_client = _make_user(
            "acme-quoting@example.com",
            "Acme Client",
            role=UserRoleChoices.CLIENT,
        )
        self.template = ProposalTemplate.objects.create(
            name="Test Service Template",
            template_type="service",
            created_by=self.staff,
            html_design="<div><h1>{{title}}</h1><section>{{personal_letter}}</section></div>",
            json_design={
                "pages": [
                    {
                        "frames": [
                            {
                                "component": {
                                    "type": "wrapper",
                                    "components": [
                                        {
                                            "type": "text",
                                            "content": "{{personal_letter}}",
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ]
            },
        )
        self.fireflies_url = "/api/v1/quoting/proposals/from-fireflies/"
        self.markdown_url = "/api/v1/quoting/proposals/from-markdown/"
        self.submit_url = "/api/v1/quoting/proposal-interviews/submit/"
        self.proposals_url = "/api/v1/quoting/proposals/"
        self.interviews_before = ProposalInterview.objects.count()
        self.proposals_before = Proposal.objects.count()

    def test_fireflies_requires_auth(self):
        meeting = _make_meeting()
        resp = self.client.post(
            self.fireflies_url,
            {"client_id": self.proposal_client.id, "meeting_db_id": meeting.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_fireflies_missing_meeting_ids(self):
        self.client.force_authenticate(user=self.staff)
        resp = self.client.post(
            self.fireflies_url,
            {"client_id": self.proposal_client.id},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_fireflies_meeting_not_found(self):
        self.client.force_authenticate(user=self.staff)
        resp = self.client.post(
            self.fireflies_url,
            {"client_id": self.proposal_client.id, "meeting_db_id": 999999},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(resp.data.get("success", True))

    def test_fireflies_empty_transcript(self):
        self.client.force_authenticate(user=self.staff)
        meeting = _make_meeting(transcript_text="", summary="")
        resp = self.client.post(
            self.fireflies_url,
            {"client_id": self.proposal_client.id, "meeting_db_id": meeting.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch(
        "quoting.services.fireflies_interview_extract._extract_answers_from_transcript_block",
    )
    def test_fireflies_happy_path(self, mock_extract):
        mock_extract.return_value = {
            "success": True,
            "answers": _partial_extracted_answers(),
            "error": None,
        }
        self.client.force_authenticate(user=self.staff)
        meeting = _make_meeting()
        resp = self.client.post(
            self.fireflies_url,
            {
                "client_id": self.proposal_client.id,
                "meeting_db_id": meeting.pk,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertTrue(resp.data.get("success"))
        self.assertIn("answers", resp.data)
        self.assertIn("meetings", resp.data)
        self.assertIn("client_problem", resp.data["answers"])
        self.assertNotIn("generated_sections", resp.data)
        self.assertNotIn("proposal_id", resp.data)
        self.assertEqual(Proposal.objects.count(), self.proposals_before)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before)

    def test_markdown_requires_auth(self):
        uploaded = SimpleUploadedFile("call.md", b"# Transcript\nHello", content_type="text/markdown")
        resp = self.client.post(
            self.markdown_url,
            {"client_id": self.proposal_client.id, "file": uploaded},
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_markdown_missing_file(self):
        self.client.force_authenticate(user=self.staff)
        resp = self.client.post(
            self.markdown_url,
            {"client_id": self.proposal_client.id},
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_markdown_invalid_extension(self):
        self.client.force_authenticate(user=self.staff)
        uploaded = SimpleUploadedFile("call.txt", b"not markdown", content_type="text/plain")
        resp = self.client.post(
            self.markdown_url,
            {"client_id": self.proposal_client.id, "file": uploaded},
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_markdown_empty_file(self):
        self.client.force_authenticate(user=self.staff)
        uploaded = SimpleUploadedFile("empty.md", b"   \n", content_type="text/markdown")
        resp = self.client.post(
            self.markdown_url,
            {"client_id": self.proposal_client.id, "file": uploaded},
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch(
        "quoting.services.fireflies_interview_extract._extract_answers_from_transcript_block",
    )
    def test_markdown_happy_path(self, mock_extract):
        mock_extract.return_value = {
            "success": True,
            "answers": _partial_extracted_answers(),
            "error": None,
        }
        self.client.force_authenticate(user=self.staff)
        uploaded = SimpleUploadedFile(
            "acme-discovery.md",
            b"# Discovery\n\nClient wants 500 tees for Q3. Budget ~12k.",
            content_type="text/markdown",
        )
        resp = self.client.post(
            self.markdown_url,
            {
                "client_id": self.proposal_client.id,
                "file": uploaded,
                "title": "Acme Merch Proposal",
            },
            format="multipart",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertTrue(resp.data.get("success"))
        self.assertIn("answers", resp.data)
        self.assertNotIn("generated_sections", resp.data)
        self.assertNotIn("meetings", resp.data)
        self.assertEqual(Proposal.objects.count(), self.proposals_before)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before)

    @patch(
        "ai_agents.services.proposal_section_generator.generate_proposal_sections",
        side_effect=_fake_sections_result,
    )
    @patch(
        "quoting.services.fireflies_interview_extract._extract_answers_from_transcript_block",
    )
    def test_full_flow_extract_submit_persist(self, mock_extract, _mock_gen):
        """Extract → interview submit → compose designs → POST /proposals/."""
        mock_extract.return_value = {
            "success": True,
            "answers": _partial_extracted_answers(),
            "error": None,
        }
        self.client.force_authenticate(user=self.staff)
        meeting = _make_meeting()
        extract_resp = self.client.post(
            self.fireflies_url,
            {
                "client_id": self.proposal_client.id,
                "meeting_db_id": meeting.pk,
                "title": "Acme Merch Proposal",
            },
            format="json",
        )
        self.assertEqual(extract_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before)

        answers = _complete_interview_answers()
        answers.update(extract_resp.data.get("answers") or {})

        submit_resp = self.client.post(
            self.submit_url,
            {
                "client_id": self.proposal_client.id,
                "title": "Acme Merch Proposal",
                "answers": answers,
            },
            format="json",
        )
        self.assertEqual(submit_resp.status_code, status.HTTP_201_CREATED, submit_resp.data)
        self.assertIn("interview_id", submit_resp.data)
        self.assertIn("generated_sections", submit_resp.data)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before + 1)
        self.assertEqual(Proposal.objects.count(), self.proposals_before)

        designs = compose_proposal_designs_from_sections(
            generated_sections=submit_resp.data["generated_sections"],
            client=self.proposal_client,
            client_email=self.proposal_client.email,
            title="Acme Merch Proposal",
            project_type="merchandise",
        )
        edited_html = designs["html_design"] + "\n<p>FE edited this line.</p>"

        create_resp = self.client.post(
            self.proposals_url,
            {
                "client_id": self.proposal_client.id,
                "title": "Acme Merch Proposal",
                "client_email": self.proposal_client.email,
                "html_design": edited_html,
                "json_design": designs["json_design"],
            },
            format="json",
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED, create_resp.data)
        proposal = Proposal.objects.get(id=create_resp.data["id"])
        self.assertEqual(proposal.status, ProposalStatusChoices.DRAFT)
        self.assertIn("FE edited this line.", proposal.html_design)
        self.assertIn("Dear Acme", proposal.html_design)

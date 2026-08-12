"""
Tests for Fireflies / Markdown transcript → proposal generation (no ProposalInterview).

Stage 1: from-fireflies / from-markdown return sections only (no Proposal).
Stage 2: POST /api/v1/quoting/proposals/ persists final edited designs.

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

from ai_agents.services.proposal_section_generator import SECTION_KEYS
from integration.models.fireflies import FirefliesMeeting
from quoting.models import Proposal, ProposalInterview, ProposalStatusChoices, ProposalTemplate
from quoting.services.proposal_from_transcript import compose_proposal_designs_from_sections
from quoting.services.proposal_interview import (
    _merge_sections_with_answers,
    to_sections_array,
)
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


def _expected_interview_section_keys():
    return set(SECTION_KEYS)


def _assert_interview_compatible_sections(test_case, generated_sections, sections_array):
    """Match proposal-interviews/submit section contract."""
    test_case.assertEqual(set(generated_sections.keys()), _expected_interview_section_keys())
    for key in SECTION_KEYS:
        test_case.assertIn(key, generated_sections)
        if key == "scope_of_work":
            test_case.assertIn("included", generated_sections[key])
            test_case.assertIn("excluded", generated_sections[key])
        elif key == "timeline":
            test_case.assertIn("intro", generated_sections[key])
            test_case.assertIn("phases", generated_sections[key])
            test_case.assertIsInstance(generated_sections[key]["phases"], list)
        else:
            test_case.assertIn("body", generated_sections[key])

    expected_array = to_sections_array(generated_sections)
    test_case.assertEqual(
        [item["key"] for item in sections_array],
        [item["key"] for item in expected_array],
    )
    for item in sections_array:
        test_case.assertEqual(item["id"], item["key"])
        test_case.assertIn("order", item)
        test_case.assertIn("content", item)
        test_case.assertEqual(item["content"], generated_sections[item["key"]])

    merged_llm = _merge_sections_with_answers(
        {
            "personal_letter": {"body": "Dear Acme,\n\nThanks for the call.\n\nBest,\nMichael"},
            "context": {"body": "Q3 merch launch for Acme."},
        },
        {},
        client_name="Acme Client",
        contact_name="Acme",
        title="Test Proposal",
        primary_type="merchandise",
    )
    test_case.assertEqual(set(merged_llm.keys()), _expected_interview_section_keys())


def _fake_sections_result(**kwargs):
    assert "interview_context" in kwargs
    assert "SOURCE TRANSCRIPT" in kwargs["interview_context"]
    sections = {
        "personal_letter": {"body": "Dear Acme,\n\nThanks for the call.\n\nBest,\nMichael"},
        "context": {"body": "Q3 merch launch for Acme."},
        "point_of_view": {"body": "Build lasting brand merch infrastructure."},
        "approach": {"body": "Source, decorate, and deliver 500 tees." },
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
        "section_previews": {},
        "llm_fallback": False,
        "client_name": "Acme Client",
        "project_type": "merchandise",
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
            html_design=(
                "<div><h1>{{title}}</h1>"
                "<section>{{personal_letter}}</section>"
                "<section>{{context}}</section>"
                "<section>{{approach}}</section>"
                "</div>"
            ),
            json_design={
                "pages": [
                    {
                        "frames": [
                            {
                                "component": {
                                    "type": "wrapper",
                                    "components": [
                                        {
                                            "tagName": "section",
                                            "type": "default",
                                            "components": [
                                                {
                                                    "type": "text",
                                                    "content": "{{personal_letter}}",
                                                }
                                            ],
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
        "ai_agents.services.proposal_section_generator.generate_proposal_sections",
        side_effect=_fake_sections_result,
    )
    def test_fireflies_happy_path(self, _mock_gen):
        self.client.force_authenticate(user=self.staff)
        meeting = _make_meeting()
        resp = self.client.post(
            self.fireflies_url,
            {
                "client_id": self.proposal_client.id,
                "meeting_db_id": meeting.pk,
                "project_type": "merchandise",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertIn("generated_sections", resp.data)
        self.assertIn("sections", resp.data)
        self.assertIn("llm_fallback", resp.data)
        self.assertNotIn("proposal_id", resp.data)
        self.assertNotIn("success", resp.data)
        _assert_interview_compatible_sections(self, resp.data["generated_sections"], resp.data["sections"])
        self.assertEqual(Proposal.objects.count(), self.proposals_before)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before)
        letter = resp.data["generated_sections"]["personal_letter"]
        self.assertIn("Dear Acme", letter.get("body", ""))
        self.assertIn("meeting_db_id", resp.data)
        self.assertIn("fireflies_id", resp.data)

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
        "ai_agents.services.proposal_section_generator.generate_proposal_sections",
        side_effect=_fake_sections_result,
    )
    def test_markdown_happy_path(self, _mock_gen):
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
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertIn("generated_sections", resp.data)
        self.assertIn("sections", resp.data)
        self.assertIn("llm_fallback", resp.data)
        self.assertNotIn("proposal_id", resp.data)
        self.assertNotIn("success", resp.data)
        _assert_interview_compatible_sections(self, resp.data["generated_sections"], resp.data["sections"])
        self.assertEqual(Proposal.objects.count(), self.proposals_before)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before)

    @patch(
        "ai_agents.services.proposal_section_generator.generate_proposal_sections",
        side_effect=_fake_sections_result,
    )
    def test_final_persistence_via_post_proposals(self, _mock_gen):
        """Simulate FE: generate → compose designs → POST /proposals/ with edited html."""
        self.client.force_authenticate(user=self.staff)
        meeting = _make_meeting()
        gen_resp = self.client.post(
            self.fireflies_url,
            {
                "client_id": self.proposal_client.id,
                "meeting_db_id": meeting.pk,
                "title": "Acme Merch Proposal",
                "project_type": "merchandise",
            },
            format="json",
        )
        self.assertEqual(gen_resp.status_code, status.HTTP_201_CREATED)
        generated_sections = gen_resp.data["generated_sections"]

        designs = compose_proposal_designs_from_sections(
            generated_sections=generated_sections,
            client=self.proposal_client,
            client_email=self.proposal_client.email,
            title="Acme Merch Proposal",
            project_type="merchandise",
        )
        self.assertTrue(designs.get("success"))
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
        self.assertTrue(proposal.json_design)
        self.assertIn("Dear Acme", proposal.html_design)
        self.assertEqual(ProposalInterview.objects.count(), self.interviews_before)

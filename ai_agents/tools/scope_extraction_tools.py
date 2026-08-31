"""
Scope extraction tools for the QuoteAgent.

DigestScopeFromFirefliesTool:
  - Takes a Fireflies meeting_id (UUID from FirefliesMeeting.fireflies_id)
  - Reads the transcript text / summary from the DB
  - Uses LLM to extract structured scope:
      client_name, line_items[], service_lines[]
  - Returns scope dict ready for the agent to present + confirm via HITL,
    then create a Quote and Proposal in sequence.

DigestScopeFromEmailTool:
  - Same extraction but from a GmailEmail body
  - Returns same structured scope dict

Both tools are read-only (no DB writes). The agent uses the returned scope
to guide the user through HITL confirmation → create_quote → create_proposal_from_quote.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Shared LLM extraction helper
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """You are an expert at reading meeting transcripts and emails for a
branded merchandise agency (LFB Creative). Extract the client's order scope.

Return ONLY valid JSON with this exact structure:
{
  "client_name": "string or null",
  "client_email": "string or null",
  "quote_title": "string or null",
  "line_items": [
    {
      "description": "string",
      "category": "shirts|hoodies|hats|giveaways|socks|spices_domestic|spices_lv|other",
      "quantity": integer_or_null,
      "color": "string or null",
      "notes": "string or null"
    }
  ],
  "service_lines": [
    {
      "description": "string",
      "hours": float_or_null
    }
  ],
  "notes": "string or null",
  "confidence": "high|medium|low",
  "ambiguous_fields": ["list of fields that are unclear or missing"]
}

Rules:
- If any category is unclear, use "other" and add the field to ambiguous_fields.
- If quantity is not mentioned, set it to null.
- Only include service_lines if design hours, photography, or other billable services are discussed.
- Keep line_item descriptions brief (product type + key spec, max 60 chars).
- Set confidence=high when client + at least one complete line item are present.
- Set confidence=low when key fields like client name or quantities are missing.
"""


def _extract_scope_from_text(text: str) -> Dict[str, Any]:
    """Call LLM to extract order scope from transcript/email text."""
    from langchain_core.messages import HumanMessage, SystemMessage

    from ai_agents.agents.base import get_llm
    from ai_agents.observability.invoke import invoke_with_trace

    llm = get_llm(fast=True, temperature=0.1)
    response = invoke_with_trace(
        llm,
        [
            SystemMessage(content=_SYSTEM_PROMPT),
            HumanMessage(content=f"Extract the order scope from this text:\n\n{text[:6000]}"),
        ],
        operation_name="extract_quote_scope",
        agent_name="scope_extraction",
        phase="llm",
        fast=True,
    )

    raw = response.content.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip().rstrip("```").strip()

    try:
        return json.loads(raw)
    except Exception as exc:
        logger.warning("Scope extraction JSON parse failed: %s — raw: %s", exc, raw[:300])
        return {
            "client_name": None,
            "client_email": None,
            "quote_title": None,
            "line_items": [],
            "service_lines": [],
            "notes": raw[:500],
            "confidence": "low",
            "ambiguous_fields": ["parse_error"],
        }


# ---------------------------------------------------------------------------
# Tool 1 — DigestScopeFromFirefliesTool (read-only)
# ---------------------------------------------------------------------------

class DigestScopeFromFirefliesInput(BaseModel):
    meeting_id: str = Field(
        description=(
            "Fireflies meeting ID (the fireflies_id UUID from the FirefliesMeeting record). "
            "Use search_fireflies_meetings first if you don't know it."
        )
    )
    prefer_summary: bool = Field(
        default=False,
        description=(
            "If True, use the AI-generated meeting summary instead of the full transcript. "
            "Faster but less precise for quantities and product details."
        ),
    )


class DigestScopeFromFirefliesTool(BaseTool):
    """
    Read-only. Extracts order scope (client, line items, service lines) from a
    Fireflies meeting transcript or summary using AI.

    Use this when the user says 'create a quote from the Fireflies meeting',
    'build a proposal from the call with [Client]', or similar.

    Workflow after calling this tool:
    1. Present the extracted scope to the user for confirmation.
    2. If confirmed, call create_quote with the line items (HITL).
    3. After quote is created, call generate_proposal_sections + create_proposal_from_quote.
    """

    name: str = "digest_scope_from_fireflies"
    description: str = (
        "Extract order scope (client, line items, service lines) from a Fireflies meeting "
        "transcript using AI. Read-only. Returns extracted scope for user confirmation before "
        "creating a quote and proposal. Use search_fireflies_meetings first to find the meeting_id."
    )
    args_schema: Type[BaseModel] = DigestScopeFromFirefliesInput

    def _run(self, meeting_id: str, prefer_summary: bool = False) -> Dict[str, Any]:
        return self._extract_sync(meeting_id, prefer_summary)

    async def _arun(self, meeting_id: str, prefer_summary: bool = False) -> Dict[str, Any]:
        return await sync_to_async(self._extract_sync)(meeting_id, prefer_summary)

    def _extract_sync(self, meeting_id: str, prefer_summary: bool) -> Dict[str, Any]:
        from integration.models.fireflies import FirefliesMeeting

        try:
            meeting = FirefliesMeeting.objects.get(fireflies_id=meeting_id)
        except FirefliesMeeting.DoesNotExist:
            return {
                "success": False,
                "error": (
                    f"FirefliesMeeting with id='{meeting_id}' not found. "
                    "Use search_fireflies_meetings to find the correct ID."
                ),
            }

        # Choose content source
        if prefer_summary and meeting.summary:
            text = meeting.summary
            source = "summary"
        elif meeting.transcript_text:
            text = meeting.transcript_text
            source = "transcript"
        elif meeting.summary:
            text = meeting.summary
            source = "summary_fallback"
        else:
            return {
                "success": False,
                "error": (
                    f"Meeting '{meeting.title}' has no transcript or summary yet. "
                    "It may still be processing."
                ),
            }

        scope = _extract_scope_from_text(text)

        return {
            "success": True,
            "meeting_id": meeting_id,
            "meeting_title": meeting.title,
            "meeting_date": str(meeting.meeting_date) if meeting.meeting_date else None,
            "source_used": source,
            "scope": scope,
            "next_steps": (
                "Present this scope to the user for confirmation. "
                "If they confirm, call create_quote with the line_items. "
                "After the quote is created, call generate_proposal_sections then create_proposal_from_quote."
            ),
        }


# ---------------------------------------------------------------------------
# Tool 2 — DigestScopeFromEmailTool (read-only)
# ---------------------------------------------------------------------------

class DigestScopeFromEmailInput(BaseModel):
    email_id: int = Field(
        description=(
            "Database ID of the GmailEmail record to extract scope from. "
            "Use a Gmail email search tool first if you don't know the ID."
        )
    )


class DigestScopeFromEmailTool(BaseTool):
    """
    Read-only. Extracts order scope (client, line items, service lines) from a
    Gmail email body using AI.

    Use this when the user says 'create a quote from the email from [Client]',
    'build a proposal based on this email', or similar.

    Workflow after calling this tool:
    1. Present the extracted scope to the user for confirmation.
    2. If confirmed, call create_quote with the line items (HITL).
    3. After quote is created, call generate_proposal_sections + create_proposal_from_quote.
    """

    name: str = "digest_scope_from_email"
    description: str = (
        "Extract order scope (client, line items, service lines) from a Gmail email using AI. "
        "Read-only. Returns extracted scope for user confirmation before creating a quote and proposal."
    )
    args_schema: Type[BaseModel] = DigestScopeFromEmailInput

    def _run(self, email_id: int) -> Dict[str, Any]:
        return self._extract_sync(email_id)

    async def _arun(self, email_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._extract_sync)(email_id)

    def _extract_sync(self, email_id: int) -> Dict[str, Any]:
        try:
            from integration.models.gmail import GmailEmail
            email = GmailEmail.objects.get(id=email_id)
        except Exception:
            # Try generic import path
            try:
                from django.apps import apps
                GmailEmail = apps.get_model("integration", "GmailEmail")
                email = GmailEmail.objects.get(id=email_id)
            except Exception as exc:
                return {
                    "success": False,
                    "error": f"Could not load email id={email_id}: {exc}",
                }

        body = getattr(email, "body_text", None) or getattr(email, "body", None) or ""
        subject = getattr(email, "subject", "")
        sender = getattr(email, "from_email", "") or getattr(email, "sender", "")

        if not body:
            return {
                "success": False,
                "error": f"Email id={email_id} has no body text to extract scope from.",
            }

        text = f"Subject: {subject}\nFrom: {sender}\n\n{body}"
        scope = _extract_scope_from_text(text)

        # Try to pre-fill client_email from sender if LLM didn't catch it
        if not scope.get("client_email") and "@" in sender:
            scope["client_email"] = sender.split("<")[-1].rstrip(">").strip()

        return {
            "success": True,
            "email_id": email_id,
            "email_subject": subject,
            "email_from": sender,
            "scope": scope,
            "next_steps": (
                "Present this scope to the user for confirmation. "
                "If they confirm, call create_quote with the line_items. "
                "After the quote is created, call generate_proposal_sections then create_proposal_from_quote."
            ),
        }

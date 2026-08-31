"""
Action item extraction from Fireflies meeting transcripts.

Uses the existing LLM infrastructure (get_llm) to extract structured action
items from meeting transcripts and summaries. Routes items by confidence:
>= 0.7 -> ActionItemBadge, 0.5-0.7 -> clarification badge, < 0.5 -> dropped.
"""

import json
import logging
import re
from typing import Any

from django.utils import timezone

logger = logging.getLogger(__name__)

EXTRACTION_PROMPT = """You are extracting action items from a meeting transcript.

Meeting: {title}
Date: {date}
Participants: {participants}
Client/Project: {project_name}

Fireflies extracted these action items:
{fireflies_action_items}

Full meeting summary:
{summary}

For each action item, return:
- title: under 80 chars, specific and actionable
- description: 1-2 sentences of context from the meeting
- assignee: who is responsible (one of the participants)
- is_external: true if the assignee is NOT a Scout/HRM user
- priority: high / medium / low
- confidence: 0.0-1.0

Rules:
- ONLY actionable items. "We should think about X" is NOT actionable. "Yeamin will push to staging today" IS actionable.
- "I'll handle this" = assignee is the speaker. They may delegate later via the badge.
- External participants (clients, vendors) get is_external: true. Their items become follow-up badges for the Scout user.
- Skip items below 0.5 confidence.
- If you find items Fireflies missed, add them with source: "inferred".
- If a Fireflies item is wrong or vague, refine it.

Return JSON array of objects. No preamble. No markdown formatting."""


class FirefliesExtractionService:
    """
    Extracts structured action items from Fireflies meeting data using LLM.
    """

    @classmethod
    def extract_action_items(cls, meeting_id: int) -> list[dict]:
        """
        Extract action items from a FirefliesMeeting.

        Returns list of dicts:
        [{title, description, assignee, is_external, priority, confidence, source}, ...]
        """
        from integration.models import FirefliesMeeting

        try:
            meeting = FirefliesMeeting.objects.select_related("project", "recorded_by").get(id=meeting_id)
        except FirefliesMeeting.DoesNotExist:
            logger.error("FirefliesMeeting %s not found", meeting_id)
            return []

        prompt = cls._build_prompt(meeting)
        response = cls._call_llm(prompt)
        items = cls._parse_response(response)

        logger.info(
            "Extracted %d action items from meeting %s (%s)",
            len(items), meeting_id, meeting.title or "untitled",
        )
        return items

    @classmethod
    def _build_prompt(cls, meeting) -> str:
        title = meeting.title or "Untitled"
        date = meeting.meeting_date.strftime("%B %d, %Y") if meeting.meeting_date else "Unknown"
        participants = cls._format_participants(meeting.participants or [])
        project_name = meeting.project.name if meeting.project else "Not assigned"
        fireflies_items = cls._format_action_items(meeting.action_items or [])
        summary = meeting.summary or "(no summary available)"

        return EXTRACTION_PROMPT.format(
            title=title,
            date=date,
            participants=participants,
            project_name=project_name,
            fireflies_action_items=fireflies_items,
            summary=summary,
        )

    @classmethod
    def _format_participants(cls, participants: list) -> str:
        lines = []
        for p in participants:
            if isinstance(p, dict):
                name = p.get("name") or p.get("email") or "Unknown"
                email = p.get("email", "")
                lines.append(f"  - {name} {'<' + email + '>' if email else ''}")
            elif isinstance(p, str):
                lines.append(f"  - {p}")
        return "\n".join(lines) if lines else "(none)"

    @classmethod
    def _format_action_items(cls, items: list) -> str:
        if not items:
            return "(none)"
        return "\n".join(f"  - {item}" for item in items)

    @classmethod
    def _call_llm(cls, prompt: str) -> str:
        from ai_agents.agents.base import get_llm
        from ai_agents.observability.invoke import invoke_with_trace

        llm = get_llm(fast=False, temperature=0.2, max_tokens=3000)
        try:
            response = invoke_with_trace(llm, prompt, operation_name="fireflies_extract", agent_name="fireflies_extraction", phase="llm", fast=False)
            if hasattr(response, "content"):
                return response.content
            return str(response)
        except Exception as e:
            logger.error("LLM extraction call failed: %s", e)
            return "[]"

    @classmethod
    def _parse_response(cls, response: str) -> list[dict]:
        try:
            json_str = response.strip()
            json_match = re.search(r"\[.*\]", json_str, re.DOTALL)
            if json_match:
                json_str = json_match.group(0)
            items = json.loads(json_str)

            if not isinstance(items, list):
                return []

            parsed = []
            for item in items:
                confidence = float(item.get("confidence", 0.8))
                if confidence < 0.5:
                    continue
                parsed.append({
                    "title": str(item.get("title", ""))[:255],
                    "description": str(item.get("description", "")),
                    "assignee": str(item.get("assignee", "")),
                    "is_external": bool(item.get("is_external", False)),
                    "priority": item.get("priority", "medium") if item.get("priority") in ("high", "medium", "low") else "medium",
                    "confidence": confidence,
                    "source": str(item.get("source", "inferred")),
                })
            return parsed
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning("Failed to parse LLM response as JSON: %s", e)
            logger.debug("Raw response: %s", response[:500])
            return []

    @classmethod
    def route_by_confidence(cls, items: list[dict]) -> tuple[list[dict], list[dict]]:
        """
        Split items by confidence threshold.

        Returns (action_items, clarification_items).
        action_items: confidence >= 0.7
        clarification_items: 0.5 <= confidence < 0.7
        """
        action = [i for i in items if i["confidence"] >= 0.7]
        clarification = [i for i in items if 0.5 <= i["confidence"] < 0.7]
        return action, clarification
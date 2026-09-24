from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from ai_agents.utils.llm_content import coerce_to_text
from quoting.interview_schema import (
    CATALYST_OPTIONS,
    ENGAGEMENT_TYPE_OPTIONS,
)

logger = logging.getLogger(__name__)

_ENGAGEMENT_VALUES = {opt["value"] for opt in ENGAGEMENT_TYPE_OPTIONS}
_CATALYST_VALUES = {opt["value"] for opt in CATALYST_OPTIONS}

_MAX_TRANSCRIPT_CHARS = 60_000

_SYSTEM_PROMPT = """You extract proposal interview inputs from discovery-call transcripts
for LFB (Loaded For Bear), a creative / merchandise agency.

Return ONLY valid JSON with this exact shape:
{
  "answers": {
    "client_problem": "string or null — client's goal / problem / opportunity in 1-3 sentences",
    "deliverables": "comma-separated short deliverable names only, no descriptions — e.g. \\"500 custom tees, 200 koozies, trade show booth backdrop\\" — or null",
    "timeline": {
      "start_date": "YYYY-MM-DD or null",
      "target_end_date": "YYYY-MM-DD or null",
      "hard_deadline": {"name": "event name", "date": "YYYY-MM-DD"} or null
    } or null,
    "custom_exclusions": "string or null — constraints, materials they reject, brand rules, out-of-scope asks",
    "engagement_types": ["merchandise"|"brand_identity"|"website"|"campaign"|"social_program"|"environmental"|"retainer"|"other"],
    "catalyst": "client_reached_out"|"we_pitched"|"referral"|"follow_up"|"seasonal"|"renewal"|null
  }
}

Rules:
- Only extract what is clearly supported by the transcript. Prefer null / [] over guessing.
- Focus on proposal-relevant content: goals, deliverables, budget signals (fold into client_problem),
  timeline/deadlines, constraints, engagement type. Skip small talk.
- If the call is a follow-up / discovery after meeting the client, catalyst is often "follow_up".
- If seasonal event / conference timing drives the work, catalyst may be "seasonal".
- engagement_types: only values from the allowed list; empty list if unclear.
- deliverables: a single comma-separated string of short names/phrases only (no descriptions);
  null if none discussed.
- custom_exclusions: constraints ("cotton only", "no polyester") belong here; use "" only when
  you are sure there are none — otherwise null if not discussed.
- Do not invent LFB point of view, billing model, design grade, or familiarity.
- No markdown. No preamble. JSON only.
"""


def _parse_llm_json_object(content: Any) -> dict[str, Any]:
    import json

    raw = coerce_to_text(content).strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.lstrip().lower().startswith("json"):
            raw = raw.lstrip()[4:]
    raw = raw.strip().rstrip("```").strip()
    if not raw:
        raise ValueError("Empty LLM JSON payload")
    try:
        parsed = json.loads(raw)
    except Exception:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(raw[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("LLM JSON payload is not an object")
    return parsed


def _strip(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _normalize_deliverables(value: Any) -> str:
    """Return comma-separated deliverable names (no descriptions)."""
    if not value:
        return ""
    if isinstance(value, str):
        # Already a string — normalize spacing around commas
        parts = [p.strip() for p in value.split(",") if p.strip()]
        return ", ".join(parts)
    if not isinstance(value, list):
        text = _strip(value)
        return text
    names: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
            continue
        if not isinstance(item, dict):
            continue
        # Prefer short name only; never append description
        name = _strip(item.get("name")) or _strip(item.get("title"))
        if name:
            names.append(name[:120])
    return ", ".join(names)


def _normalize_timeline(value: Any) -> dict[str, Any] | None:
    if not value or not isinstance(value, dict):
        return None
    start = _strip(value.get("start_date")) or None
    end = _strip(value.get("target_end_date")) or None
    hard_raw = value.get("hard_deadline")
    hard: dict[str, str] | None = None
    if isinstance(hard_raw, dict):
        date = _strip(hard_raw.get("date"))
        name = _strip(hard_raw.get("name")) or "Deadline"
        if date:
            hard = {"name": name, "date": date}
    if not start and not end and not hard:
        return None
    return {
        "start_date": start,
        "target_end_date": end,
        "hard_deadline": hard,
    }


def _normalize_engagement_types(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        key = _strip(item).lower().replace(" ", "_")
        if key in _ENGAGEMENT_VALUES and key not in out:
            out.append(key)
    return out


def _normalize_catalyst(value: Any) -> str | None:
    key = _strip(value).lower().replace(" ", "_")
    if key in _CATALYST_VALUES:
        return key
    return None


def _normalize_answers(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    answers: dict[str, Any] = {}

    client_problem = _strip(raw.get("client_problem"))
    if client_problem:
        answers["client_problem"] = client_problem

    deliverables = _normalize_deliverables(raw.get("deliverables"))
    if deliverables:
        answers["deliverables"] = deliverables

    timeline = _normalize_timeline(raw.get("timeline"))
    if timeline:
        answers["timeline"] = timeline

    if "custom_exclusions" in raw and raw.get("custom_exclusions") is not None:
        answers["custom_exclusions"] = _strip(raw.get("custom_exclusions"))

    engagement_types = _normalize_engagement_types(raw.get("engagement_types"))
    if engagement_types:
        answers["engagement_types"] = engagement_types

    catalyst = _normalize_catalyst(raw.get("catalyst"))
    if catalyst:
        answers["catalyst"] = catalyst

    return answers


def _meeting_payload(meeting) -> dict[str, Any]:
    return {
        "meeting_db_id": meeting.pk,
        "fireflies_id": meeting.fireflies_id,
        "title": meeting.title or "",
        "meeting_date": meeting.meeting_date.isoformat() if meeting.meeting_date else None,
        "duration_minutes": meeting.duration_minutes,
        "has_transcript": bool((meeting.transcript_text or "").strip()),
        "has_summary": bool((meeting.summary or "").strip()),
    }


def _build_transcript_block(meetings: list) -> str:
    parts: list[str] = []
    remaining = _MAX_TRANSCRIPT_CHARS
    for meeting in meetings:
        header = (
            f"=== Meeting id={meeting.pk} | {meeting.title or 'Untitled'} | "
            f"{meeting.meeting_date.isoformat() if meeting.meeting_date else 'unknown date'} ==="
        )
        body = (meeting.transcript_text or "").strip()
        if not body:
            body = (meeting.summary or "").strip()
            if body:
                body = f"[SUMMARY ONLY — no full transcript]\n{body}"
            else:
                body = "[No transcript or summary available]"
        chunk = f"{header}\n{body}\n"
        if len(chunk) > remaining:
            chunk = chunk[: max(0, remaining)]
            parts.append(chunk)
            parts.append("\n[transcript truncated]")
            break
        parts.append(chunk)
        remaining -= len(chunk)
    return "\n".join(parts)


def extract_interview_answers_from_meetings(
    meeting_db_ids: list[int] | None = None,
    fireflies_ids: list[str] | None = None,
) -> dict[str, Any]:
    """
    Load FirefliesMeeting rows and LLM-extract partial ProposalInterview answers.

    Returns:
      {
        "success": bool,
        "answers": dict,
        "meetings": list[dict],
        "error": str | None,
      }
    """
    from integration.models.fireflies import FirefliesMeeting

    meeting_db_ids = list(meeting_db_ids or [])
    fireflies_ids = [fid for fid in (fireflies_ids or []) if fid]

    if not meeting_db_ids and not fireflies_ids:
        return {
            "success": False,
            "error": "Provide meeting_db_ids and/or fireflies_ids",
            "answers": {},
            "meetings": [],
        }

    meetings_by_id: dict[int, Any] = {}
    if meeting_db_ids:
        for m in FirefliesMeeting.objects.filter(pk__in=meeting_db_ids):
            meetings_by_id[m.pk] = m
    if fireflies_ids:
        for m in FirefliesMeeting.objects.filter(fireflies_id__in=fireflies_ids):
            meetings_by_id[m.pk] = m

    missing_db = sorted(set(meeting_db_ids) - set(meetings_by_id.keys()))
    found_ff = {m.fireflies_id for m in meetings_by_id.values()}
    missing_ff = sorted(set(fireflies_ids) - found_ff)
    if missing_db or missing_ff:
        parts = []
        if missing_db:
            parts.append(f"meeting_db_ids not found: {missing_db}")
        if missing_ff:
            parts.append(f"fireflies_ids not found: {missing_ff}")
        return {
            "success": False,
            "error": "; ".join(parts),
            "answers": {},
            "meetings": [],
        }

    # Preserve request order when possible
    ordered: list[Any] = []
    seen: set[int] = set()
    for pk in meeting_db_ids:
        if pk in meetings_by_id and pk not in seen:
            ordered.append(meetings_by_id[pk])
            seen.add(pk)
    for m in meetings_by_id.values():
        if m.pk not in seen:
            ordered.append(m)
            seen.add(m.pk)

    meeting_meta = [_meeting_payload(m) for m in ordered]
    if not any(m["has_transcript"] or m["has_summary"] for m in meeting_meta):
        return {
            "success": False,
            "error": "Selected meeting(s) have no transcript or summary yet",
            "answers": {},
            "meetings": meeting_meta,
        }

    transcript_block = _build_transcript_block(ordered)
    extract_result = _extract_answers_from_transcript_block(transcript_block)
    if not extract_result.get("success"):
        return {
            "success": False,
            "error": extract_result.get("error"),
            "answers": {},
            "meetings": meeting_meta,
        }

    answers = extract_result.get("answers") or {}
    return {
        "success": True,
        "answers": answers,
        "meetings": meeting_meta,
        "error": None,
    }


def _truncate_transcript(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= _MAX_TRANSCRIPT_CHARS:
        return text
    return text[:_MAX_TRANSCRIPT_CHARS] + "\n[transcript truncated]"


def _extract_answers_from_transcript_block(transcript_block: str) -> dict[str, Any]:
    """Run LLM interview-field extraction on a transcript text block."""
    human = (
        "Extract proposal interview fields from this transcript.\n\n"
        f"{transcript_block}"
    )

    try:
        from ai_agents.agents.base import get_llm
        from ai_agents.observability.invoke import invoke_with_trace

        llm = get_llm(fast=True, temperature=0.1, max_tokens=4000)
        response = invoke_with_trace(
            llm,
            [SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=human)],
            operation_name="fireflies_interview_extract",
            agent_name="fireflies_interview",
            phase="llm",
            fast=True,
        )
        parsed = _parse_llm_json_object(response.content)
    except Exception as exc:
        logger.warning("Interview transcript extraction failed: %s", exc)
        return {
            "success": False,
            "error": f"Extraction failed: {exc}",
            "answers": {},
        }

    answers = _normalize_answers(parsed.get("answers") or parsed)
    if answers and "catalyst" not in answers:
        answers["catalyst"] = "follow_up"

    return {
        "success": True,
        "answers": answers,
        "error": None,
    }


def extract_interview_answers_from_transcript_text(transcript_text: str) -> dict[str, Any]:
    """
    LLM-extract partial ProposalInterview answers from raw transcript/markdown text.

    Does not create ProposalInterview or Proposal.
    """
    transcript = _truncate_transcript(transcript_text)
    if not transcript:
        return {
            "success": False,
            "error": "Transcript is empty",
            "answers": {},
        }

    return _extract_answers_from_transcript_block(transcript)


def resolve_meeting_from_transcript_url(url: str) -> dict[str, Any]:
    """
    Resolve a Fireflies view/share URL to a FirefliesMeeting (DB hit or live API fetch + upsert).

    Returns:
      {
        "success": bool,
        "meeting": FirefliesMeeting | None,
        "error": str | None,
      }
    """
    from ai_agents.services.fireflies_context_attach import FirefliesContextAttachService
    from integration.models.fireflies import FirefliesMeeting
    from integration.services.fireflies_meeting_persistence import (
        upsert_meeting_from_parsed_data,
    )
    from integration.services.fireflies_service import FirefliesService

    normalized_url = (url or "").strip()
    fireflies_id = FirefliesContextAttachService.parse_fireflies_id_from_url(normalized_url)
    if not fireflies_id:
        return {
            "success": False,
            "meeting": None,
            "error": "Could not parse fireflies_id from transcript URL",
        }

    meeting = FirefliesMeeting.objects.filter(fireflies_id=fireflies_id).first()
    if meeting:
        if meeting.meeting_url != normalized_url:
            meeting.meeting_url = normalized_url
            meeting.save(update_fields=["meeting_url", "updated_at"])
        return {"success": True, "meeting": meeting, "error": None}

    raw = FirefliesService.fetch_transcript(fireflies_id)
    if not raw:
        return {
            "success": False,
            "meeting": None,
            "error": f"Could not fetch transcript for fireflies_id={fireflies_id}",
        }

    parsed = FirefliesService.parse_transcript_data(raw)
    if not parsed.get("meeting_url"):
        parsed["meeting_url"] = normalized_url
    meeting, _created = upsert_meeting_from_parsed_data(
        fireflies_id,
        parsed,
        ingestion_source="link_attach",
    )
    if meeting.meeting_url != normalized_url:
        meeting.meeting_url = normalized_url
        meeting.save(update_fields=["meeting_url", "updated_at"])

    return {"success": True, "meeting": meeting, "error": None}


def extract_interview_answers_from_transcript_url(url: str) -> dict[str, Any]:
    """
    Resolve a Fireflies transcript URL to a meeting, then LLM-extract interview answers.

    Same response shape as extract_interview_answers_from_meetings.
    Does not create ProposalInterview or Proposal.
    """
    resolved = resolve_meeting_from_transcript_url(url)
    if not resolved.get("success"):
        return {
            "success": False,
            "error": resolved.get("error") or "Could not resolve transcript URL",
            "answers": {},
            "meetings": [],
        }

    meeting = resolved["meeting"]
    return extract_interview_answers_from_meetings(meeting_db_ids=[meeting.pk])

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

_ANSWER_KEYS = (
    "client_problem",
    "deliverables",
    "timeline",
    "custom_exclusions",
    "engagement_types",
    "catalyst",
)

_MAX_TRANSCRIPT_CHARS = 60_000

_SYSTEM_PROMPT = """You extract proposal interview inputs from discovery-call transcripts
for LFB (Loaded For Bear), a creative / merchandise agency.

Return ONLY valid JSON with this exact shape:
{
  "answers": {
    "client_problem": "string or null — client's goal / problem / opportunity in 1-3 sentences",
    "deliverables": [
      {"name": "short name", "description": "what was discussed"}
    ] or [],
    "timeline": {
      "start_date": "YYYY-MM-DD or null",
      "target_end_date": "YYYY-MM-DD or null",
      "hard_deadline": {"name": "event name", "date": "YYYY-MM-DD"} or null
    } or null,
    "custom_exclusions": "string or null — constraints, materials they reject, brand rules, out-of-scope asks",
    "engagement_types": ["merchandise"|"brand_identity"|"website"|"campaign"|"social_program"|"environmental"|"retainer"|"other"],
    "catalyst": "client_reached_out"|"we_pitched"|"referral"|"follow_up"|"seasonal"|"renewal"|null
  },
  "sources": {
    "client_problem": [{"quote": "verbatim transcript snippet", "timestamp": "MM:SS or null"}],
    "deliverables": [{"quote": "...", "timestamp": null}],
    "timeline": [{"quote": "...", "timestamp": null}],
    "custom_exclusions": [{"quote": "...", "timestamp": null}],
    "engagement_types": [{"quote": "...", "timestamp": null}],
    "catalyst": [{"quote": "...", "timestamp": null}]
  }
}

Rules:
- Only extract what is clearly supported by the transcript. Prefer null / [] over guessing.
- Always attach a short VERBATIM quote for every non-empty answer field.
- Focus on proposal-relevant content: goals, deliverables, budget signals (fold into client_problem),
  timeline/deadlines, constraints, engagement type. Skip small talk.
- If the call is a follow-up / discovery after meeting the client, catalyst is often "follow_up".
- If seasonal event / conference timing drives the work, catalyst may be "seasonal".
- engagement_types: only values from the allowed list; empty list if unclear.
- deliverables: one object per distinct product/service discussed; empty list if none.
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


def _normalize_deliverables(value: Any) -> list[dict[str, str]]:
    if not value:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [{"name": text[:80], "description": text}] if text else []
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append({"name": item.strip()[:80], "description": item.strip()})
            continue
        if not isinstance(item, dict):
            continue
        name = _strip(item.get("name")) or _strip(item.get("description"))
        description = _strip(item.get("description")) or name
        if name or description:
            out.append({"name": name[:120] or "Deliverable", "description": description})
    return out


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


def _normalize_sources(
    sources_raw: Any,
    *,
    meeting_meta: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(sources_raw, dict):
        sources_raw = {}
    default_meeting_id = meeting_meta[0]["meeting_db_id"] if meeting_meta else None
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in _ANSWER_KEYS}
    for key in _ANSWER_KEYS:
        items = sources_raw.get(key) or []
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str) and item.strip():
                out[key].append(
                    {
                        "quote": item.strip()[:500],
                        "timestamp": None,
                        "meeting_db_id": default_meeting_id,
                    }
                )
                continue
            if not isinstance(item, dict):
                continue
            quote = _strip(item.get("quote"))
            if not quote:
                continue
            ts = _strip(item.get("timestamp")) or None
            mid = item.get("meeting_db_id")
            if mid is None:
                mid = default_meeting_id
            out[key].append(
                {
                    "quote": quote[:500],
                    "timestamp": ts,
                    "meeting_db_id": mid,
                }
            )
    return out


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
        "answers": dict,          # partial interview answers
        "sources": dict,          # per-field source quotes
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
            "sources": {},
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
            "sources": {},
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
            "sources": {k: [] for k in _ANSWER_KEYS},
            "meetings": meeting_meta,
        }

    transcript_block = _build_transcript_block(ordered)
    human = (
        "Extract proposal interview fields from these meeting transcript(s).\n\n"
        f"{transcript_block}"
    )

    try:
        from ai_agents.agents.base import get_llm

        llm = get_llm(fast=True, temperature=0.1, max_tokens=4000)
        response = llm.invoke(
            [SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=human)]
        )
        parsed = _parse_llm_json_object(response.content)
    except Exception as exc:
        logger.warning("Fireflies interview extraction failed: %s", exc)
        return {
            "success": False,
            "error": f"Extraction failed: {exc}",
            "answers": {},
            "sources": {k: [] for k in _ANSWER_KEYS},
            "meetings": meeting_meta,
        }

    answers = _normalize_answers(parsed.get("answers") or parsed)
    # Default catalyst when we clearly have discovery content from a recorded call
    if answers and "catalyst" not in answers:
        answers["catalyst"] = "follow_up"

    sources = _normalize_sources(parsed.get("sources"), meeting_meta=meeting_meta)
    # Drop sources for fields we did not keep
    for key in list(sources.keys()):
        if key not in answers:
            sources[key] = []

    return {
        "success": True,
        "answers": answers,
        "sources": sources,
        "meetings": meeting_meta,
        "error": None,
        "note": (
            "Partial interview answers only. User must complete remaining Q&A fields "
            "before submit / section generation."
        ),
    }

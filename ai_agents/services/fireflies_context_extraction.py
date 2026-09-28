"""
LLM extraction of actionable items from Fireflies transcripts for context injection.

Uses DB-backed prompt templates and structured JSON output per SPEC §3–4.
"""

from __future__ import annotations

import json
import logging
import re
import uuid

from django.utils import timezone

from ai_agents.constants import ActionTypeChoices
from ai_agents.services.fireflies_context_item_order import parse_display_timestamp
from ai_agents.services.fireflies_context_prompts import (
    get_extraction_prompt_for_object,
)
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
)
from integration.services.fireflies_service import FirefliesService

logger = logging.getLogger(__name__)

ACTION_TYPES = frozenset(ActionTypeChoices.values)

JSON_OUTPUT_INSTRUCTION = """
Return a JSON array of extracted items. Each item must have:
- statement: paraphrased actionable statement (not verbatim transcript)
- speaker: speaker name from transcript
- timestamp: display time like "14:22" or empty string
- timestamp_seconds: integer seconds into meeting or null
- action_type: one of approval, rejection, status_change, task_creation, scope_change,
  revision_request, follow_up, information, budget_signal, timeline_signal,
  personnel_change, vendor_confirmation
- reference_text: short phrase describing what Scout object is referenced
  (e.g. "charcoal hoodie", "PO-087")
- extraction_confidence: 0.0-1.0 confidence this is genuinely actionable
- audio_quality_low: boolean, true if audio was unclear for this segment
- client_name_hint: optional client/brand name if clearly implied (e.g. "Hattie B's", "MSB")
- estimated_hours: number or null
- task_type: one of production, design, photography, video_edit, warehouse, social_post, system or null
- deadline: ISO date YYYY-MM-DD or null
- needs_visual_context: boolean, true when referencing visuals not resolved from transcript

Do NOT extract: small talk, unresolved questions, repeated duplicates.
When the same topic is discussed more than once and the decision changes, only extract the FINAL decision.
Return [] when nothing actionable. No markdown. JSON array only.
"""

CHUNK_SECONDS = 900  # ~15 minutes per chunk
CHUNK_TEXT_CHARS = 12000  # fallback when sentence timestamps are unavailable


class LLMExtractionError(Exception):
    """LLM provider call failed for a transcript chunk."""


class ExtractionParseError(Exception):
    """LLM response could not be parsed as a JSON item array."""


class FirefliesContextExtractionService:
    """Extract structured items from a meeting transcript for an injection target."""

    @classmethod
    def extract_for_injection(cls, injection_id: int) -> dict:
        injection = (
            FirefliesContextInjection.objects.select_related(
                "meeting",
                "content_type",
            ).get(pk=injection_id)
        )
        target = injection.target_object
        if target is None:
            return cls._fail(injection, "Target object not found.")

        meeting = injection.meeting
        cls._ensure_transcript(meeting)

        prompt_base = get_extraction_prompt_for_object(target)
        if not prompt_base:
            return cls._fail(injection, "No extraction prompt for target type.")

        transcript_text = cls._transcript_body(meeting)
        if not transcript_text.strip():
            return cls._fail(injection, "Meeting has no transcript text.")

        chunks = cls._chunk_transcript(meeting, transcript_text)
        all_items: list[dict] = []
        chunk_errors: list[dict[str, str]] = []
        successful_chunks = 0

        for chunk_text in chunks:
            prompt = cls._build_chunk_prompt(
                prompt_base,
                meeting,
                chunk_text,
            )
            try:
                raw_items = cls._call_llm(prompt)
                successful_chunks += 1
                all_items.extend(raw_items)
            except LLMExtractionError as exc:
                chunk_errors.append({"type": "llm_error", "message": str(exc)})
            except ExtractionParseError as exc:
                chunk_errors.append({"type": "parse_error", "message": str(exc)})

        if successful_chunks == 0 and chunk_errors:
            first = chunk_errors[0]
            return cls._fail(
                injection,
                f"Extraction failed ({first['type']}): {first['message']}",
            )

        deduped = cls._dedupe_items(all_items)
        normalized = [cls._normalize_item(item) for item in deduped]

        injection.extracted_items = normalized
        injection.status = FirefliesContextInjectionStatus.EXTRACTED
        meta = injection.metadata or {}
        meta["extraction_completed_at"] = timezone.now().isoformat()
        meta.pop("processing_error", None)
        meta["extraction_chunk_count"] = len(chunks)
        if chunk_errors:
            meta["extraction_warnings"] = chunk_errors
        else:
            meta.pop("extraction_warnings", None)
        injection.metadata = meta
        injection.save(
            update_fields=["extracted_items", "status", "metadata", "updated_at"],
        )
        return {"status": "success", "item_count": len(normalized)}

    @classmethod
    def _ensure_transcript(cls, meeting) -> None:
        needs_fetch = not (meeting.transcript_text and meeting.transcript_text.strip())
        if not needs_fetch and cls._get_transcript_sentences(meeting):
            return
        if meeting.fireflies_id and not str(meeting.fireflies_id).startswith("md-"):
            raw = FirefliesService.fetch_transcript(meeting.fireflies_id)
            if raw:
                from integration.services.fireflies_meeting_persistence import (
                    upsert_meeting_from_parsed_data,
                )

                parsed = FirefliesService.parse_transcript_data(raw)
                upsert_meeting_from_parsed_data(
                    meeting.fireflies_id,
                    parsed,
                    ingestion_source=meeting.ingestion_source or "link_attach",
                )
                meeting.refresh_from_db()

    @classmethod
    def _get_transcript_sentences(cls, meeting) -> list[dict]:
        payload = meeting.transcript_json
        if isinstance(payload, list):
            return [s for s in payload if isinstance(s, dict)]
        if isinstance(payload, dict):
            sentences = payload.get("sentences") or []
            if isinstance(sentences, list):
                return [s for s in sentences if isinstance(s, dict)]
        return []

    @classmethod
    def _transcript_body(cls, meeting) -> str:
        if meeting.transcript_text:
            return meeting.transcript_text
        sentences = cls._get_transcript_sentences(meeting)
        if sentences:
            lines = []
            for s in sentences:
                speaker = s.get("speaker_name") or s.get("speaker") or "Speaker"
                text = s.get("text") or ""
                start = s.get("start_time")
                prefix = f"[{speaker}]"
                if start is not None:
                    prefix = f"[{cls._format_seconds(start)} {speaker}]"
                lines.append(f"{prefix} {text}")
            return "\n".join(lines)
        return meeting.summary or ""

    @classmethod
    def _chunk_transcript(cls, meeting, transcript_text: str) -> list[str]:
        sentences = cls._get_transcript_sentences(meeting)
        if sentences:
            chunks: list[str] = []
            current_lines: list[str] = []
            chunk_start = 0.0

            for s in sentences:
                start = float(s.get("start_time") or 0)
                if start - chunk_start >= CHUNK_SECONDS and current_lines:
                    chunks.append("\n".join(current_lines))
                    current_lines = []
                    chunk_start = start
                speaker = s.get("speaker_name") or s.get("speaker") or "Speaker"
                text = s.get("text") or ""
                current_lines.append(
                    f"[{cls._format_seconds(start)} {speaker}] {text}",
                )

            if current_lines:
                chunks.append("\n".join(current_lines))
            if chunks:
                return chunks

        return cls._chunk_transcript_text(transcript_text)

    @classmethod
    def _chunk_transcript_text(cls, transcript_text: str) -> list[str]:
        lines = [line for line in transcript_text.splitlines() if line.strip()]
        if not lines:
            return [transcript_text]

        chunks: list[str] = []
        current_lines: list[str] = []
        current_size = 0

        for line in lines:
            line_size = len(line) + 1
            if current_lines and current_size + line_size > CHUNK_TEXT_CHARS:
                chunks.append("\n".join(current_lines))
                current_lines = [line]
                current_size = line_size
            else:
                current_lines.append(line)
                current_size += line_size

        if current_lines:
            chunks.append("\n".join(current_lines))
        return chunks or [transcript_text]

    @classmethod
    def _format_seconds(cls, seconds: float) -> str:
        total = int(seconds)
        mins, secs = divmod(total, 60)
        return f"{mins}:{secs:02d}"

    @classmethod
    def _build_chunk_prompt(cls, base_prompt: str, meeting, chunk_text: str) -> str:
        meta_lines = [
            f"Meeting title: {meeting.title or 'Untitled'}",
            f"Meeting date: {meeting.meeting_date or 'unknown'}",
            "",
            "Transcript segment:",
            chunk_text,
            "",
            JSON_OUTPUT_INSTRUCTION.strip(),
        ]
        return f"{base_prompt}\n\n" + "\n".join(meta_lines)

    @classmethod
    def _call_llm(cls, prompt: str) -> list[dict]:
        from ai_agents.agents.base import get_llm
        from ai_agents.observability.invoke import invoke_with_trace

        llm = get_llm(fast=False, temperature=0.2, max_tokens=8000)
        try:
            response = invoke_with_trace(
                llm,
                prompt,
                operation_name="fireflies_context_extract",
                agent_name="fireflies_context_extraction",
                phase="llm",
                fast=False,
            )
            text = response.content if hasattr(response, "content") else str(response)
        except Exception as exc:
            logger.error("Fireflies context LLM extraction failed: %s", exc)
            raise LLMExtractionError(str(exc)) from exc
        return cls._parse_json_array(text)

    @classmethod
    def _parse_json_array(cls, response: str) -> list[dict]:
        text = (response or "").strip()
        if not text:
            raise ExtractionParseError("Empty LLM response")

        fence_match = re.search(
            r"```(?:json)?\s*(.*?)\s*```",
            text,
            re.DOTALL | re.IGNORECASE,
        )
        if fence_match:
            text = fence_match.group(1).strip()

        candidates = [text]
        array_match = re.search(r"\[.*\]", text, re.DOTALL)
        if array_match:
            candidates.append(array_match.group(0))

        object_match = re.search(r"\{.*\}", text, re.DOTALL)
        if object_match:
            candidates.append(object_match.group(0))

        last_error: Exception | None = None
        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
            except (json.JSONDecodeError, ValueError) as exc:
                last_error = exc
                continue

            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
            if isinstance(parsed, dict):
                for key in ("items", "results", "extracted_items", "data"):
                    nested = parsed.get(key)
                    if isinstance(nested, list):
                        return [item for item in nested if isinstance(item, dict)]

        if last_error is not None:
            logger.warning("Failed to parse extraction JSON: %s", last_error)
            raise ExtractionParseError(f"Invalid JSON: {last_error}") from last_error
        raise ExtractionParseError("LLM response did not contain a JSON array")

    @classmethod
    def _dedupe_items(cls, items: list[dict]) -> list[dict]:
        seen: set[str] = set()
        result: list[dict] = []
        for item in items:
            key = (
                (item.get("statement") or "").strip().lower()[:120],
                (item.get("reference_text") or "").strip().lower(),
            )
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result

    @classmethod
    def _normalize_timestamp_seconds(cls, raw: dict, timestamp: str) -> int | None:
        value = raw.get("timestamp_seconds")
        if value is not None and value != "":
            try:
                seconds = int(float(value))
            except (TypeError, ValueError):
                seconds = None
            else:
                if seconds >= 0:
                    return seconds
        return parse_display_timestamp(timestamp)

    @classmethod
    def _normalize_item(cls, raw: dict) -> dict:
        action_type = str(raw.get("action_type") or "information").lower()
        if action_type not in ACTION_TYPES:
            action_type = "information"
        confidence = float(raw.get("extraction_confidence", 0.7))
        confidence = max(0.0, min(1.0, confidence))
        timestamp = str(raw.get("timestamp") or "").strip()
        return {
            "item_id": str(uuid.uuid4()),
            "statement": str(raw.get("statement") or "").strip(),
            "speaker": str(raw.get("speaker") or "").strip(),
            "timestamp": timestamp,
            "timestamp_seconds": cls._normalize_timestamp_seconds(raw, timestamp),
            "action_type": action_type,
            "reference_text": str(raw.get("reference_text") or "").strip(),
            "extraction_confidence": confidence,
            "audio_quality_low": bool(raw.get("audio_quality_low", False)),
            "client_name_hint": str(raw.get("client_name_hint") or "").strip(),
            "estimated_hours": raw.get("estimated_hours"),
            "task_type": str(raw.get("task_type") or "").strip(),
            "deadline": raw.get("deadline"),
            "needs_visual_context": bool(raw.get("needs_visual_context", False)),
        }

    @classmethod
    def _fail(cls, injection: FirefliesContextInjection, error: str) -> dict:
        injection.status = FirefliesContextInjectionStatus.FAILED
        meta = injection.metadata or {}
        meta["processing_error"] = error
        injection.metadata = meta
        injection.save(update_fields=["status", "metadata", "updated_at"])
        return {"status": "error", "error": error}

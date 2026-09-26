"""
Opt-in Fireflies historical backfill.

Isolated from webhook intake and context-injection pipelines.
Uses FirefliesService.fetch_transcript / parse_transcript_data for full
transcript payloads and upsert_meeting_from_parsed_data for persistence
(status=processed — no intake badges / extraction).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timezone
from typing import Any, Optional

import requests

from integration.services.fireflies_meeting_persistence import (
    upsert_meeting_from_parsed_data,
)
from integration.services.fireflies_service import FirefliesService

logger = logging.getLogger(__name__)

# Reuse an existing choice so we do not need a model/migration change.
# Rows are still marked status=processed via upsert_meeting_from_parsed_data.
BACKFILL_INGESTION_SOURCE = "link_attach"

# Fireflies docs: page size max is typically 50.
_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 50


@dataclass
class FirefliesBackfillResult:
    listed: int = 0
    created: int = 0
    updated: int = 0
    skipped_existing: int = 0
    failed: int = 0
    dry_run_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _to_iso_start(d: date) -> str:
    return datetime.combine(d, dt_time.min, tzinfo=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )


def _to_iso_end(d: date) -> str:
    return datetime.combine(d, dt_time.max, tzinfo=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.999Z"
    )


def _graphql(query: str, variables: dict[str, Any]) -> Optional[dict]:
    api_key = FirefliesService.get_api_key()
    if not api_key:
        logger.error("Fireflies API key not configured")
        return None

    try:
        response = requests.post(
            FirefliesService.BASE_URL,
            json={"query": query, "variables": variables},
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            timeout=60,
        )
    except requests.RequestException as exc:
        logger.error("Fireflies backfill list request failed: %s", exc)
        return None

    if response.status_code != 200:
        logger.error(
            "Fireflies backfill list HTTP %s: %s",
            response.status_code,
            response.text[:500],
        )
        return None

    data = response.json()
    if data.get("errors"):
        logger.error("Fireflies backfill GraphQL errors: %s", data["errors"])
        return None
    return data.get("data")


def list_transcript_summaries(
    *,
    from_date: Optional[date] = None,
    to_date: Optional[date] = None,
    limit: int = 200,
    skip: int = 0,
    page_size: int = _DEFAULT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """
    List transcript metadata from Fireflies (id/title/date only).

    Paginates with skip/limit until ``limit`` rows are collected or the API
    returns a short page.
    """
    query = """
    query ListTranscripts(
      $fromDate: DateTime
      $toDate: DateTime
      $limit: Int
      $skip: Int
    ) {
      transcripts(
        fromDate: $fromDate
        toDate: $toDate
        limit: $limit
        skip: $skip
      ) {
        id
        title
        date
        duration
        organizer_email
      }
    }
    """

    collected: list[dict[str, Any]] = []
    page = max(1, min(page_size, _MAX_PAGE_SIZE))
    cursor = max(0, skip)
    remaining = max(0, limit)

    variables_base: dict[str, Any] = {}
    if from_date is not None:
        variables_base["fromDate"] = _to_iso_start(from_date)
    if to_date is not None:
        variables_base["toDate"] = _to_iso_end(to_date)

    while remaining > 0:
        batch_size = min(page, remaining)
        variables = {
            **variables_base,
            "limit": batch_size,
            "skip": cursor,
        }
        data = _graphql(query, variables)
        if data is None:
            break

        batch = data.get("transcripts") or []
        if not isinstance(batch, list):
            logger.error("Unexpected transcripts payload type: %s", type(batch))
            break

        collected.extend(batch)
        remaining -= len(batch)
        cursor += len(batch)

        if len(batch) < batch_size:
            break

    return collected[:limit]


def pull_past_meetings(
    *,
    from_date: Optional[date] = None,
    to_date: Optional[date] = None,
    limit: int = 200,
    skip: int = 0,
    skip_existing: bool = True,
    force: bool = False,
    dry_run: bool = False,
    sleep_seconds: float = 0.25,
) -> FirefliesBackfillResult:
    """
    List past Fireflies transcripts and upsert full meeting rows locally.

    Does not enqueue webhook intake, extraction, or participant indexing.
    """
    from integration.models import FirefliesMeeting

    result = FirefliesBackfillResult()

    if not FirefliesService.get_api_key():
        result.errors.append("FIREFLIES_API_KEY not configured")
        return result

    summaries = list_transcript_summaries(
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        skip=skip,
    )
    result.listed = len(summaries)

    if not summaries:
        return result

    fireflies_ids = [s.get("id") for s in summaries if s.get("id")]
    existing_ids: set[str] = set()
    if skip_existing and not force and fireflies_ids:
        existing_ids = set(
            FirefliesMeeting.objects.filter(
                fireflies_id__in=fireflies_ids
            ).values_list("fireflies_id", flat=True)
        )

    for summary in summaries:
        fireflies_id = summary.get("id")
        if not fireflies_id:
            result.failed += 1
            result.errors.append("Transcript summary missing id")
            continue

        title = summary.get("title") or "(untitled)"

        if fireflies_id in existing_ids and not force:
            result.skipped_existing += 1
            logger.info(
                "Backfill skip existing fireflies_id=%s title=%s",
                fireflies_id,
                title,
            )
            continue

        if dry_run:
            result.dry_run_ids.append(fireflies_id)
            continue

        raw = FirefliesService.fetch_transcript(fireflies_id)
        if not raw:
            result.failed += 1
            result.errors.append(f"fetch failed for {fireflies_id} ({title})")
            continue

        try:
            parsed = FirefliesService.parse_transcript_data(raw)
            _meeting, created = upsert_meeting_from_parsed_data(
                fireflies_id,
                parsed,
                ingestion_source=BACKFILL_INGESTION_SOURCE,
            )
            if created:
                result.created += 1
            else:
                result.updated += 1
        except Exception as exc:
            result.failed += 1
            result.errors.append(f"upsert failed for {fireflies_id}: {exc}")
            logger.exception("Backfill upsert failed for %s", fireflies_id)

        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

    return result


__all__ = [
    "BACKFILL_INGESTION_SOURCE",
    "FirefliesBackfillResult",
    "list_transcript_summaries",
    "pull_past_meetings",
]

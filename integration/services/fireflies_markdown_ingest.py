"""
Minimal Markdown transcript ingest for Fireflies context injection (Phase 1).

Supported: UTF-8 .md body text, optional first ``# heading`` as title.
Not supported: Fireflies export header/metadata parsing, participant extraction.
"""

from __future__ import annotations

from dataclasses import dataclass


class MarkdownIngestError(ValueError):
    """Raised when uploaded markdown cannot be ingested."""


@dataclass(frozen=True)
class ParsedMarkdownTranscript:
    text: str
    title: str | None


def parse_markdown_transcript(
    raw: bytes | str,
    *,
    title: str | None = None,
) -> ParsedMarkdownTranscript:
    """
    Decode and normalize markdown transcript bytes/text.

    Title resolution order:
    1. Explicit ``title`` argument (non-empty)
    2. First markdown H1 line (``# Heading``)
    3. ``None`` (caller may leave meeting title blank)
    """
    try:
        if isinstance(raw, bytes):
            text = raw.decode("utf-8")
        else:
            text = str(raw)
    except UnicodeDecodeError as exc:
        raise MarkdownIngestError("File must be valid UTF-8 text") from exc

    text = (text or "").strip()
    if not text:
        raise MarkdownIngestError("Transcript file is empty")

    resolved_title = (title or "").strip() or None
    if not resolved_title:
        resolved_title = _first_heading(text)

    return ParsedMarkdownTranscript(text=text, title=resolved_title)


def _first_heading(text: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            heading = stripped[2:].strip()
            return heading or None
    return None

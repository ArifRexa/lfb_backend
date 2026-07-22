"""
BravoReply — typed envelope for every client-facing Bravo agent turn.

Every reply rendered in the client portal chat bar carries:

- `text`        — the prose Bravo says.
- `chips`       — 0-4 tap-to-send suggestions (2-5 words each).
- `quick_actions` — optional non-conversational buttons (open drawer, download).
- `escape_chip` — optional "Back to dashboard" / "Not sure" chip; always last.

The spec requires: "Chips appear after every Bravo response. Never a blank
input only." — this schema is how we enforce that on the server side.

The envelope is produced by parsing a JSON fence the agent appends to its
output. `parse_bravo_reply()` is the single entry point orchestrator code
uses. If no fence is present, callers get `(content, None)` and fall back
to the legacy plain-text frame.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

logger = logging.getLogger(__name__)


_CHIP_LABEL_WORD_MIN = 1  # Allow one-word chips like "Approve", "Reorder"
_CHIP_LABEL_WORD_MAX = 5  # Spec §1.2: "2-5 words per chip"
_CHIP_COUNT_MAX = 4        # Spec §1.2: "Maximum 4 chips per message"


class Chip(BaseModel):
    """One tappable suggestion chip.

    Clicking a chip sends `prompt` as the user's next message. `id` is a
    stable key the frontend can use for analytics / dedup.
    """

    id: str = Field(description="Stable short key, e.g. 'review-proposal'")
    label: str = Field(description="Button text the user sees (1-5 words)")
    prompt: str = Field(description="User message sent when tapped")
    icon: str = Field(default="", description="Optional icon name")

    @field_validator("label")
    @classmethod
    def _label_word_count(cls, v: str) -> str:
        words = [w for w in v.strip().split() if w]
        if len(words) < _CHIP_LABEL_WORD_MIN:
            raise ValueError(
                f"chip label must be at least {_CHIP_LABEL_WORD_MIN} word, got {len(words)}: {v!r}"
            )
        # LLMs often embed project names and blow past 5 words. Truncate
        # rather than rejecting the whole envelope — rejection drops chips
        # for the turn and can leave the raw fence visible to clients.
        if len(words) > _CHIP_LABEL_WORD_MAX:
            logger.info(
                "bravo_reply: truncating chip label from %d to %d words: %r",
                len(words),
                _CHIP_LABEL_WORD_MAX,
                v,
            )
            v = " ".join(words[:_CHIP_LABEL_WORD_MAX])
        return v.strip()

    @field_validator("prompt")
    @classmethod
    def _prompt_non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("chip prompt must be non-empty")
        return v.strip()

    @field_validator("id")
    @classmethod
    def _id_non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("chip id must be non-empty")
        return v.strip()


class QuickAction(BaseModel):
    """Non-conversational action the chat surface can trigger directly.

    Used when the right UX isn't a next user message but an inline UI
    transition — open a drawer, download a file, launch an approval card.
    """

    id: str = Field(description="Stable action key")
    label: str = Field(description="Button text")
    kind: Literal[
        "open_drawer",
        "download_file",
        "open_approval",
        "open_summary",
    ] = Field(description="What the frontend should do when clicked")
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="Kind-specific payload, e.g. {'drawer': 'timeline', 'project_id': 42}",
    )


class BravoReply(BaseModel):
    """The structured envelope for one agent turn to a CLIENT user."""

    text: str = Field(description="What Bravo says, as prose")
    chips: list[Chip] = Field(
        default_factory=list,
        description="0-4 tap-to-send suggestions",
    )
    quick_actions: list[QuickAction] = Field(
        default_factory=list,
        description="Optional non-conversational buttons",
    )
    escape_chip: Optional[Chip] = Field(
        default=None,
        description="'Back to dashboard' / 'Not sure' — always appended last if present",
    )

    @field_validator("chips")
    @classmethod
    def _chip_count(cls, v: list[Chip]) -> list[Chip]:
        if len(v) > _CHIP_COUNT_MAX:
            logger.warning(
                "bravo_reply: too many chips (%d), trimming to %d — spec §1.2",
                len(v),
                _CHIP_COUNT_MAX,
            )
            return v[:_CHIP_COUNT_MAX]
        return v

    @model_validator(mode="after")
    def _unique_chip_ids(self) -> "BravoReply":
        seen: set[str] = set()
        all_chips: list[Chip] = list(self.chips)
        if self.escape_chip is not None:
            all_chips.append(self.escape_chip)
        for c in all_chips:
            if c.id in seen:
                raise ValueError(f"duplicate chip id: {c.id!r}")
            seen.add(c.id)
        return self

    def all_chips(self) -> list[Chip]:
        """Return chips + escape_chip, in render order."""
        out = list(self.chips)
        if self.escape_chip is not None:
            out.append(self.escape_chip)
        return out


# ---------------------------------------------------------------------------
# Parsing — extract a BravoReply JSON fence from agent output
# ---------------------------------------------------------------------------
#
# Agents are prompted to append a fenced block like:
#
#     Some prose reply.
#
#     ```bravo_reply
#     {"chips": [{"id": "...", "label": "...", "prompt": "..."}]}
#     ```
#
# `parse_bravo_reply` strips the fence from the visible text and returns
# the parsed envelope. If parsing fails or the fence is absent, callers
# get `(original_content, None)` and should fall back to the legacy
# plain-text frame — never raise.


# The closing ``` is OPTIONAL: LLMs frequently emit the opening fence + JSON
# but drop the closing fence. We must still strip/parse it, so the body runs
# to a closing fence OR end-of-string (whichever comes first).
_FENCE_RE = re.compile(
    r"```bravo_reply[ \t]*\n(?P<body>.*?)(?:\n[ \t]*```|\s*\Z)",
    re.DOTALL | re.IGNORECASE,
)


def parse_bravo_reply(content: str) -> tuple[str, Optional[BravoReply]]:
    """Extract a BravoReply envelope from agent text.

    Returns `(cleaned_text, reply_or_none)`. The returned text has the
    fenced block removed so it can be shown as-is in the legacy
    `message` frame without leaking JSON into the UI.

    On any parse/validation error: logs a warning and returns the
    original content with `None` — agents are never blocked by a
    malformed envelope.
    """
    if not content:
        return content, None

    match = _FENCE_RE.search(content)
    if not match:
        # Accept a second form: the agent's entire output is a JSON
        # object starting with `{"text":`. This is the "native" shape
        # for agents that emit BravoReply directly without prose prefix.
        stripped = content.strip()
        if stripped.startswith("{") and '"text"' in stripped[:32]:
            try:
                data = json.loads(stripped)
                reply = BravoReply.model_validate(data)
                return reply.text, reply
            except (json.JSONDecodeError, ValidationError) as exc:
                logger.debug("bravo_reply: bare-JSON parse failed: %s", exc)
        return content, None

    body = match.group("body").strip()
    cleaned = (content[: match.start()] + content[match.end() :]).strip()

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        logger.warning("bravo_reply: JSON decode failed: %s — body=%r", exc, body[:200])
        return cleaned or content, None

    # Agent may omit `text` when it's already in the prose prefix.
    if "text" not in data:
        data["text"] = cleaned

    try:
        reply = BravoReply.model_validate(data)
    except ValidationError as exc:
        logger.warning("bravo_reply: validation failed: %s — body=%r", exc, body[:200])
        return cleaned or content, None

    return reply.text, reply


def serialize_for_frame(reply: BravoReply) -> dict[str, Any]:
    """Return the wire shape for the `agent_reply_v2` WS frame."""
    payload = reply.model_dump()
    # Collapse escape_chip into chips for easier frontend rendering,
    # but keep the flag so the frontend can style it distinctly.
    out_chips: list[dict[str, Any]] = []
    for c in reply.chips:
        out_chips.append({**c.model_dump(), "is_escape": False})
    if reply.escape_chip is not None:
        out_chips.append({**reply.escape_chip.model_dump(), "is_escape": True})
    payload["chips"] = out_chips
    payload.pop("escape_chip", None)
    return payload

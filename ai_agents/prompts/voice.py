"""
Voice loader — reads `{VAULT_PATH}/voice.md` and exposes the body as a prompt.

Called at system-prompt build time so edits to voice.md take effect on the
next conversation turn (mtime-cached — no disk read when unchanged).

If voice.md is missing, logs a warning once and returns an empty string so
agents degrade gracefully.
"""
import logging
from pathlib import Path
from typing import Optional

import frontmatter
from django.conf import settings

logger = logging.getLogger(__name__)

_cache: dict[str, object] = {
    "mtime": None,
    "body": "",
    "warned_missing": False,
}


def _voice_path() -> Path:
    return Path(getattr(settings, "VAULT_PATH", "/opt/lfb-vault")) / "voice.md"


def get_voice_prompt() -> str:
    """Return the current voice.md body (frontmatter stripped), mtime-cached."""
    path = _voice_path()
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        if not _cache["warned_missing"]:
            logger.warning("voice.md not found at %s — agents will run without voice doctrine", path)
            _cache["warned_missing"] = True
        _cache["mtime"] = None
        _cache["body"] = ""
        return ""

    # Reset the missing-warning if the file reappears.
    _cache["warned_missing"] = False

    if _cache["mtime"] == mtime:
        return _cache["body"]  # type: ignore[return-value]

    try:
        post = frontmatter.load(str(path))
        body = (post.content or "").strip()
    except Exception as exc:
        logger.warning("Failed to parse voice.md: %s", exc)
        body = ""

    # Wrap as a leading section so it prepends cleanly.
    prompt = f"## Voice Doctrine\n{body}\n\n" if body else ""
    _cache["mtime"] = mtime
    _cache["body"] = prompt
    return prompt


# Module-level constant for callers that want a snapshot at import time.
VOICE_PROMPT: str = get_voice_prompt()

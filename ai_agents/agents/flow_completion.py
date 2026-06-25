"""
Flow-completion detection for delegated creation flows.

When the Bravo Brain delegates a hop of a multi-step plan (e.g. quote → proposal)
to a dedicated agent, it needs to know when that agent's flow has actually
FINISHED so it can hand control back and run the next hop
(`brain.resume_after_delegation`). The handback only fires when a turn resolves
to `done` (`engine.py` checks `response_type == "done" or decision.get("done")`).

Most creation agents finish with a plain `text` confirmation, so the brain never
resumes. This helper lets an agent mark its turn as `done` once its primary
"create" tool has succeeded — WITHOUT discarding the LLM's rich confirmation
message (we only set the `done` flags; `ai_message`/`response_type` are left
intact, so the user still sees the full formatted summary).

It also fixes a latent issue for standalone (non-delegated) use: these flows
previously stayed sticky forever after creating; now they cleanly return to the
supervisor.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger(__name__)


@dataclass
class CompletionSpec:
    """Declares that a successful call of ``tool_name`` completes the flow."""

    tool_name: str
    done_reason: str
    # done_data key -> key in the tool result. Lets the brain's _summarize_done
    # pick up entity identifiers (quote_number, proposal_number, …).
    data_keys: dict[str, str] = field(default_factory=dict)
    # Optional: pull a nested value, e.g. ("financials", "total").
    nested_keys: dict[str, tuple[str, str]] = field(default_factory=dict)


def _parse(content) -> Optional[dict]:
    if isinstance(content, dict):
        return content
    if isinstance(content, str):
        try:
            return json.loads(content)
        except Exception:
            return None
    return None


def _is_failure(data: dict) -> bool:
    if data.get("error") or data.get("rejected") or data.get("is_duplicate"):
        return True
    if data.get("success") is False:
        return True
    return False


def detect_completion(
    tool_results: list,
    specs: list[CompletionSpec],
    decision: dict,
) -> dict:
    """If a completion tool succeeded this turn, mark ``decision`` done.

    Only acts when the turn already resolved to a final text answer (not a
    pending tool call) so we never cut off a legitimate follow-up tool. Leaves
    ``ai_message``/``response_type`` untouched — the rich LLM confirmation still
    reaches the user; we only add the ``done`` flags that trigger the handback.
    """
    if decision.get("response_type") == "tool_calls":
        return decision  # the agent wants to do more — don't end the flow yet

    by_name = {s.tool_name: s for s in specs}
    for tr in tool_results:
        name = getattr(tr, "name", None)
        spec = by_name.get(name)
        if spec is None:
            continue
        data = _parse(getattr(tr, "content", None))
        if not isinstance(data, dict) or _is_failure(data):
            continue

        done_data: dict = {}
        for dk, rk in spec.data_keys.items():
            val = data.get(rk)
            if val is not None:
                done_data[dk] = val
        for dk, (outer, inner) in spec.nested_keys.items():
            section = data.get(outer)
            if isinstance(section, dict) and section.get(inner) is not None:
                done_data[dk] = section.get(inner)

        decision["done"] = True
        decision["done_reason"] = spec.done_reason
        decision["done_data"] = done_data
        logger.info(
            "[flow_completion] %s succeeded -> marking turn done (%s)",
            name, spec.done_reason,
        )
        return decision

    return decision

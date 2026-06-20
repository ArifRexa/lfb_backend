"""BrainExecutor — phase 3/4 of the Bravo Brain.

Runs the typed BrainPlan one step at a time against the existing orchestrator
primitives. Each step routes through ``orchestrator._tool_loop`` exactly like a
normal agent turn, so:

- gather (read) steps auto-execute,
- execute (write) steps pass through the existing per-tool HITL approval,

without the executor needing to re-implement any of that. The executor's own
job is: feed prior-step context into each step, capture each step's output,
and compose ONE coherent final answer (real synthesis, not concatenation).

Clarify steps and the plan-preview gate are driven by ``brain.py`` — the
executor only runs gather/execute steps.
"""

import logging
from typing import Any, Dict, List, Optional

from asgiref.sync import sync_to_async

from ai_agents.agents.base import get_llm
from ai_agents.brain.schemas import BrainPlan, BrainStep, StepResult
from ai_agents.orchestrator.summarizer import summarize_for_context

logger = logging.getLogger(__name__)


class BrainExecutor:
    """Executes BrainPlan steps via the orchestrator and synthesizes results."""

    def __init__(self, orchestrator) -> None:
        self.orch = orchestrator

    # -- step running -----------------------------------------------------
    def ready_steps(self, remaining: List[BrainStep], done_ok: set[int]) -> List[BrainStep]:
        """Steps whose dependencies have all completed successfully, in order."""
        return [s for s in remaining if all(d in done_ok for d in s.depends_on)]

    async def run_step(
        self,
        step: BrainStep,
        query: str,
        results: List[StepResult],
        state: dict | None = None,
    ) -> StepResult:
        """Run a single gather/execute step through the orchestrator tool loop."""
        callbacks = self.orch.callbacks
        plan_event = getattr(callbacks, "on_plan_event", None)
        if plan_event:
            await plan_event(
                {"type": "brain_step_start", "n": step.n, "kind": step.kind,
                 "agent": step.agent, "intent": step.intent}
            )

        step_query = self._build_step_query(step, query, results)
        capture: Dict[str, Any] = {"parts": [], "errored": False, "error": ""}

        # Fully isolate the step. ``_tool_loop`` drives turn-terminal callbacks
        # (on_status "complete", the agent_reply_v2 envelope, etc.) that would
        # otherwise leak to the socket and end the turn mid-plan. We capture the
        # text, swallow the rest, and let ONLY on_approval_request through so
        # write steps still surface real HITL cards to the user.
        def _append(text):
            text = (text or "").strip()
            if text and text not in capture["parts"]:
                capture["parts"].append(text)

        orig = {
            "on_response": callbacks.on_response,
            "on_error": callbacks.on_error,
            "on_status": callbacks.on_status,
            "on_agent_reply": getattr(callbacks, "on_agent_reply", None),
            "on_interactive": getattr(callbacks, "on_interactive", None),
        }

        async def cap_response(content: str = "", agent: str = "", **_kw):
            _append(content)

        async def cap_error(err: Any = "", **_kw):
            capture["errored"] = True
            capture["error"] = str(err)

        async def cap_status(*_a, **_kw):
            pass  # swallow intermediate routing/complete statuses

        async def cap_agent_reply(data: Any = None, *_a, **_kw):
            if isinstance(data, dict):
                _append(data.get("text") or data.get("content"))

        async def cap_interactive(data: Any = None, *_a, **_kw):
            capture["interactive"] = data  # swallow but remember

        callbacks.on_response = cap_response
        callbacks.on_error = cap_error
        callbacks.on_status = cap_status
        if orig["on_agent_reply"] is not None:
            callbacks.on_agent_reply = cap_agent_reply
        if orig["on_interactive"] is not None:
            callbacks.on_interactive = cap_interactive

        # Suppress per-step history writes. `_tool_loop` finalizes each step's
        # text via `_finalize_response`, which would persist intermediate step
        # output as assistant messages and pollute the conversation. We want
        # history to read [user] -> [final synthesized answer], so no-op the
        # assistant save during the step; the brain saves only the final.
        sm = self.orch.session_manager
        orig_save = sm.save_message

        def _noop_save(*_a, **_k):
            return None

        sm.save_message = _noop_save

        prior_active = getattr(self.orch, "active_agent", None)
        try:
            agent = await sync_to_async(self.orch.supervisor.get_agent)(step.agent)
            if not agent:
                return self._failed(step, "agent not found")
            self.orch.active_agent = agent
            # Pass the REAL conversation state (history + focus) so the domain
            # agent can resolve pronouns / scope to focused entities, exactly as
            # it would under normal _route_to_agent. Falls back to empty only if
            # the brain didn't supply state.
            step_state = state if state is not None else {"messages": []}
            decision = await sync_to_async(agent.get_llm_decision)(step_query, step_state)
            await self.orch._tool_loop(decision, step.agent)
        except Exception as exc:
            logger.exception("[brain] step %d (%s) crashed", step.n, step.agent)
            capture["errored"] = True
            capture["error"] = str(exc)
        finally:
            self.orch.active_agent = prior_active
            sm.save_message = orig_save
            callbacks.on_response = orig["on_response"]
            callbacks.on_error = orig["on_error"]
            callbacks.on_status = orig["on_status"]
            if orig["on_agent_reply"] is not None:
                callbacks.on_agent_reply = orig["on_agent_reply"]
            if orig["on_interactive"] is not None:
                callbacks.on_interactive = orig["on_interactive"]

        raw = "\n".join(capture["parts"]).strip()
        success = bool(raw) and not capture["errored"]
        summary = await self._summarize(raw) if success else (raw or capture["error"])

        result = StepResult(
            n=step.n, kind=step.kind, agent=step.agent, tool=step.tool,
            success=success, output=raw, summary=summary,
        )
        if plan_event:
            await plan_event(
                {"type": "brain_step_done", "n": step.n, "success": success}
            )
        return result

    # -- synthesis --------------------------------------------------------
    async def synthesize(self, query: str, plan: BrainPlan, results: List[StepResult]) -> str:
        """Compose ONE coherent, user-facing answer from all step outputs."""
        if not results:
            return "I wasn't able to complete that."

        # Single successful step: just return its output verbatim — no extra LLM.
        successful = [r for r in results if r.success]
        if len(results) == 1 and successful:
            return successful[0].output or successful[0].summary

        blocks = []
        for r in results:
            tag = r.agent if r.success else f"{r.agent} (failed)"
            blocks.append(f"[{r.n} · {tag}] {r.summary or r.output or '(no output)'}")
        joined = "\n".join(blocks)

        prompt = (
            "You are Bravo. Compose ONE concise, direct reply to the user's request "
            "using the step results below. Speak as the assistant that did the work "
            "(\"I found…\", \"I created…\"). Do not mention steps, agents, or tools. "
            "If something failed, say so plainly.\n\n"
            "After the prose, append a fenced block of 2-4 next-step suggestion "
            "chips the user is likely to want next, EXACTLY in this form:\n"
            "```bravo_reply\n"
            '{"chips": [{"id": "short-key", "label": "2-5 words", "prompt": "the message sent when tapped"}]}\n'
            "```\n"
            "Chip labels are 2-5 words; prompts are full natural-language follow-ups. "
            "Omit the block entirely if no useful follow-up exists.\n\n"
            f"User request: {query}\n\n"
            f"Step results:\n{joined}"
        )
        try:
            llm = get_llm(fast=True, temperature=0.2, max_tokens=800)
            resp = await sync_to_async(llm.invoke)(prompt)
            from ai_agents.utils.llm_content import coerce_to_text

            text = coerce_to_text(resp.content if hasattr(resp, "content") else resp)
            return (text or "").strip() or joined
        except Exception as exc:
            logger.warning("[brain] synthesis failed, falling back to join: %s", exc)
            return joined

    # -- helpers ----------------------------------------------------------
    def _build_step_query(self, step: BrainStep, query: str, results: List[StepResult]) -> str:
        lines = [step.intent, "", f"(Original request: {query})"]
        if step.tool:
            lines.append(f"(Preferred tool: {step.tool})")
        deps = [r for r in results if r.n in step.depends_on and r.success]
        if deps:
            lines.append("\nContext from earlier steps:")
            for r in deps:
                lines.append(f"- {r.summary or r.output}")
        return "\n".join(lines)

    @staticmethod
    async def _summarize(raw: str) -> str:
        if len(raw) < 400:
            return raw
        try:
            return await sync_to_async(summarize_for_context)(raw)
        except Exception:
            return raw[:600]

    @staticmethod
    def _failed(step: BrainStep, reason: str) -> StepResult:
        return StepResult(
            n=step.n, kind=step.kind, agent=step.agent, tool=step.tool,
            success=False, output="", summary=reason,
        )

"""BravoBrain — the conductor.

Single entrypoint (``BravoBrain(orchestrator).run(message, state)``) that wires
the brain phases together against the existing orchestrator:

  PERCEIVE → (fast-lane | clarify) → DISCOVER → PLAN → drive steps
             (gather → preview-gate → execute) → REFLECT → SYNTHESIZE

Pausing (clarify question, or plan-preview confirmation) is persisted in the
session metadata under ``brain_pause`` and resumed on the user's next message,
so a paused plan survives across turns without restarting.

Everything is gated behind ``settings.BRAVO_BRAIN_ENABLED``. ``run`` returns
True when the brain handled the turn, or False to fall back to the existing
orchestrator routing.
"""

import asyncio
import logging
import time
from typing import List, Optional

from asgiref.sync import sync_to_async
from django.conf import settings
from langchain_core.messages import AIMessage

from ai_agents.agents.supervisor_agent import get_registry_for_user
from ai_agents.brain.catalog import get_catalog
from ai_agents.brain.executor import BrainExecutor
from ai_agents.brain.perceive import Perceiver
from ai_agents.brain.planner import BrainPlanner
from ai_agents.brain.schemas import BrainPlan, IntentFrame, StepResult

logger = logging.getLogger(__name__)

_AFFIRMATIVE = {
    "yes", "y", "yeah", "yep", "yup", "ok", "okay", "sure", "go", "go ahead",
    "do it", "proceed", "confirm", "confirmed", "please do", "sounds good",
}
_NEGATIVE = {"no", "n", "nope", "cancel", "stop", "abort", "don't", "dont"}

# Agents that own a genuine MULTI-TURN flow — they collect inputs across several
# turns before a write (wizards) or run a guided create. While one of these is
# active the brain must stay OUT (re-perceiving "blue, size L" mid-collection
# would derail the flow). It hands back via the `done` signal on completion.
# Every OTHER sticky agent is a stateless read/Q&A specialist: the brain
# re-engages each turn so chips stay consistent and complex/cross-domain
# follow-ups get orchestrated instead of being answered by whoever is sticky.
_FLOW_AGENTS = frozenset({
    "project_creation",
    "project_intake",
    "task_planner",
    "client_team_onboarding",
    "quote_management",
    "proposal_management",
    "opportunity_management",
    "order_management",
    # CLIENT-facing conversational agent — owns the whole client portal chat;
    # the brain must not re-engage over it.
    "client_portal",
})


class BravoBrain:
    def __init__(self, orchestrator) -> None:
        self.orch = orchestrator
        self.executor = BrainExecutor(orchestrator)

    # -- public entrypoint ------------------------------------------------
    async def run(self, user_message: str, state: dict) -> bool:
        if not getattr(settings, "BRAVO_BRAIN_ENABLED", False):
            return False

        active = state.get("current_agent", "supervisor")

        # Resume a paused plan if one exists for this session (takes priority).
        pause = await self._load_pause()
        if pause:
            # A delegated flow that's still running owns the turn — stay out of
            # its way entirely until it completes (the engine hands back to the
            # brain on completion via resume_after_delegation).
            if pause.get("kind") == "delegate" and active and active != "supervisor":
                return False
            return await self._resume(user_message, pause, state)

        # Stay out of a genuine multi-turn flow that's mid-collection, so we
        # don't derail it: a wizard/guided-create agent, or ANY agent waiting on
        # a HITL approval (the approve→resume path owns that turn). For every
        # other sticky agent — the stateless read/Q&A specialists — the brain
        # RE-ENGAGES each turn instead of leaving the user trapped in one agent:
        # simple follow-ups fast-lane back to the right agent, complex ones get
        # planned, and chips stay consistent.
        if active and active != "supervisor":
            if active in _FLOW_AGENTS or await self._has_pending_approval():
                return False
            logger.info("[brain] re-engaging over sticky read agent '%s'", active)

        registry = await sync_to_async(get_registry_for_user)(self.orch.user)

        # Belt-and-suspenders: project creation is the headline dedicated flow.
        # Hand it off deterministically so it can NEVER be micro-executed
        # tool-by-tool, even if perception later misclassifies it.
        if self._is_project_creation(user_message):
            agent = self._project_flow_agent()
            logger.info("[brain] deterministic delegate -> %s (project creation)", agent)
            await self._delegate(agent, None, user_message, state)
            return True

        # Context: focus (resolved entities) + recent turns + cross-session
        # memory so perception/planning can bind pronouns, stay continuous, and
        # "remember" prior work instead of guessing.
        focus_text = self._focus_text(state)
        history_text = self._history_text(state)
        memory_text = await self._memory_text()
        role = getattr(self.orch.user, "role", None)
        flow_cards = await sync_to_async(get_catalog().discover_flows)(
            f"{user_message}", role=role
        )
        flows_text = "\n".join(c.to_prompt_line() for c in flow_cards)

        # [1] PERCEIVE
        frame = await sync_to_async(Perceiver().perceive)(
            user_message, registry, focus_text, history_text, flows_text, memory_text
        )
        await self._emit({
            "type": "brain_perceived",
            "mode": frame.mode,
            "summary": frame.summary,
            "domains": frame.candidate_domains,
        })

        # Fast-lane: a one-hop command behaves exactly like today's routing.
        if frame.mode == "direct" and frame.direct_agent:
            logger.info("[brain] fast-lane -> %s", frame.direct_agent)
            await self.orch._route_to_agent(frame.direct_agent, user_message, state)
            return True

        # Delegate-lane: a single dedicated flow covers the whole goal. Hand the
        # multi-turn flow off and step aside — do NOT micro-execute its tools.
        if frame.mode == "delegate" and frame.delegate_agent:
            agent = self._resolve_flow_agent(frame.delegate_agent, state)
            logger.info("[brain] delegate-lane -> %s (wf=%s)", agent, frame.delegate_workflow)
            await self._delegate(agent, frame.delegate_workflow, user_message, state)
            return True

        # Ask up-front when the request is unworkable without more info.
        if frame.needs_clarification and frame.clarifying_question:
            await self.orch.callbacks.on_response(frame.clarifying_question, "bravo")
            await self.orch.callbacks.on_status("complete")
            return True

        # [2] DISCOVER → [3] PLAN
        plan = await self._build_plan(user_message, frame, registry, focus_text)
        if plan is None:
            logger.info("[brain] no plan; falling back to existing routing")
            return False

        # [4..8] drive the plan
        await self._drive(user_message, frame, plan, [], preview_ok=False, state=state)
        return True

    # -- context helpers --------------------------------------------------
    @staticmethod
    def _focus_text(state: dict) -> str:
        """Readable focus summary (client/project/task/order in scope)."""
        try:
            focus = (state.get("agent_context") or {}).get("focus") or {}
            if not focus:
                return ""
            from ai_agents.context.focus import format_focus_for_prompt

            return format_focus_for_prompt(focus)
        except Exception as exc:
            logger.debug("[brain] focus_text failed: %s", exc)
            return ""

    async def _memory_text(self, max_summaries: int = 3) -> str:
        """Cross-session memory: a few recent session summaries so Bravo stays
        continuous across conversations ('remembers' what you were doing)."""
        user = getattr(self.orch, "user", None)
        if user is None or not getattr(user, "id", None):
            return ""

        def _read():
            from ai_agents.services.user_context_service import UserContextService

            svc = UserContextService(user.id)
            return svc.get_recent_session_summaries()

        try:
            summaries = await sync_to_async(_read)()
        except Exception as exc:
            logger.debug("[brain] memory_text failed: %s", exc)
            return ""
        if not summaries:
            return ""
        lines: List[str] = []
        for s in summaries[-max_summaries:]:
            summary = (s.get("summary") or "").strip()
            if not summary:
                continue
            topics = ", ".join(s.get("topics") or [])
            lines.append(f"- {summary}" + (f" (topics: {topics})" if topics else ""))
        return "\n".join(lines)

    @staticmethod
    def _history_text(state: dict, max_turns: int = 6) -> str:
        """Last few human/assistant turns as plain text for perception."""
        msgs = state.get("messages") or []
        lines: List[str] = []
        for m in msgs[-max_turns:]:
            role = getattr(m, "type", None) or getattr(m, "role", None) or ""
            content = getattr(m, "content", None)
            if isinstance(content, list):
                content = " ".join(str(c) for c in content)
            content = (content or "").strip()
            if not content:
                continue
            who = "User" if role in ("human", "user") else "Bravo"
            lines.append(f"{who}: {content[:300]}")
        return "\n".join(lines)

    # -- planning ---------------------------------------------------------
    async def _build_plan(
        self, user_message: str, frame: IntentFrame, registry: dict, focus_text: str = ""
    ) -> Optional[BrainPlan]:
        role = getattr(self.orch.user, "role", None)
        discover_text = f"{frame.summary} {user_message}"
        cards = await sync_to_async(get_catalog().discover)(
            discover_text, role=role, boost_agents=frame.candidate_domains
        )
        flow_cards = await sync_to_async(get_catalog().discover_flows)(
            discover_text, role=role
        )
        try:
            return await sync_to_async(BrainPlanner().plan)(
                user_message, frame, cards, registry, focus_text, flow_cards
            )
        except Exception as exc:
            logger.warning("[brain] planning failed: %s", exc)
            return None

    # -- the step driver --------------------------------------------------
    async def _drive(
        self,
        query: str,
        frame: IntentFrame,
        plan: BrainPlan,
        results: List[StepResult],
        preview_ok: bool,
        state: dict,
        replans_left: Optional[int] = None,
    ) -> None:
        if replans_left is None:
            replans_left = int(getattr(settings, "BRAIN_MAX_REPLANS", 2))

        # Only a genuine multi-write BATCH earns an up-front "here's my plan,
        # proceed?" briefing. A single write relies on its own per-write HITL
        # card (still confirms before the DB write), and delegate steps carry
        # their own workflow HITL — so neither triggers a brain preview.
        needs_preview = plan.write_count > 1
        done_ok = {r.n for r in results if r.success}
        seen = {r.n for r in results}
        remaining = [s for s in plan.steps if s.n not in seen]

        # (Re)broadcast the plan as a checklist so the UI can render "here's
        # what I'm doing" — fires on first run, on resume, and on replan, with
        # each step's current status so completed steps stay ticked.
        await self._emit_plan(plan, results)
        await self.orch.callbacks.on_status("thinking")

        while remaining:
            ready = self.executor.ready_steps(remaining, done_ok)
            if not ready:
                logger.warning("[brain] dependency deadlock on steps %s",
                               [s.n for s in remaining])
                break

            # Run ALL ready gather (read) steps CONCURRENTLY. Anything that
            # depends on a gather isn't "ready" until it finishes, so this stays
            # dependency-safe — it just stops independent reads from queuing
            # behind each other (the 75s-briefing fix).
            ready_gathers = [s for s in ready if s.kind == "gather"]
            if ready_gathers:
                for s in ready_gathers:
                    await self._emit({
                        "type": "brain_step_start", "n": s.n, "kind": "gather",
                        "agent": s.agent, "intent": s.intent,
                    })
                batch = await asyncio.gather(*[
                    self.executor.run_gather_fast(s, query, results, state)
                    for s in ready_gathers
                ])
                ids = {s.n for s in ready_gathers}
                for r in batch:
                    results.append(r)
                    await self._emit({
                        "type": "brain_step_done", "n": r.n, "success": r.success,
                        "summary": (r.summary or "")[:240],
                    })
                    if r.success:
                        done_ok.add(r.n)
                remaining = [s for s in remaining if s.n not in ids]
                # REFLECT: if a failed gather blocks remaining steps, replan once.
                failed = [r for r in batch if not r.success]
                if failed and replans_left > 0 and any(
                    r.n in s.depends_on for r in failed for s in remaining
                ):
                    revised = await self._replan(query, frame, results, state)
                    if revised is not None:
                        logger.info("[brain] replanning after gather failure (%d left)",
                                    replans_left - 1)
                        await self._drive(query, frame, revised, results,
                                          preview_ok=preview_ok, state=state,
                                          replans_left=replans_left - 1)
                        return
                continue

            # Only non-gather steps remain ready — handle one at a time
            # (they pause, branch, hand off, or write).
            step = ready[0]

            if step.kind == "clarify":
                await self._pause_clarify(query, frame, plan, results, step.question)
                return

            if step.kind == "delegate":
                # Hand the whole sub-goal to its dedicated multi-turn flow. If
                # anything downstream still depends on this, persist the plan so
                # the engine can hand control back to the brain when the flow
                # completes; otherwise it's a clean one-shot hand-off.
                agent = self._resolve_flow_agent(step.agent, state)
                downstream = [s for s in remaining if s.n != step.n]
                if downstream:
                    await self._save_pause(
                        "delegate", query, frame, plan, results,
                        extra={"awaiting_agent": agent, "awaiting_step": step.n},
                    )
                logger.info(
                    "[brain] delegate step %s -> %s (downstream=%d)",
                    step.n, agent, len(downstream),
                )
                await self._emit({
                    "type": "brain_step_start", "n": step.n, "kind": "delegate",
                    "agent": agent, "intent": step.intent,
                })
                # Hand the flow a SCOPED instruction (this step's goal + context
                # from completed dependencies) — NOT the full original request,
                # so it does only its step and doesn't run ahead into later ones.
                await self._delegate(
                    agent, step.workflow, self._delegate_message(step, results), state
                )
                return

            if step.kind == "conditional":
                await self._emit({
                    "type": "brain_step_start", "n": step.n, "kind": "conditional",
                    "agent": step.agent, "intent": step.intent,
                })
                met, reason, result = await self.executor.evaluate_condition(
                    step, query, results, state=state
                )
                results.append(result)
                await self._emit({
                    "type": "brain_step_done", "n": step.n, "success": met,
                    "summary": (result.summary or "")[:240],
                })
                remaining = [s for s in remaining if s.n != step.n]
                if met:
                    done_ok.add(step.n)  # dependent action steps become ready
                else:
                    # Condition false → skip everything that depended on it.
                    pruned = self._descendants(step.n, plan)
                    if pruned:
                        logger.info("[brain] condition %s false — pruning steps %s",
                                    step.n, sorted(pruned))
                    remaining = [s for s in remaining if s.n not in pruned]
                continue

            if step.kind == "synthesize":
                # Terminal step — composing the final answer is handled once by
                # _finish() after the loop. Never run it as an executable step
                # (doing so recorded a spurious failed result that flipped the
                # plan's overall "ok" to false even when every real step passed).
                remaining = [s for s in remaining if s.n != step.n]
                continue

            if step.kind == "execute" and needs_preview and not preview_ok:
                await self._pause_preview(query, frame, plan, results)
                return

            result = await self.executor.run_step(step, query, results, state=state)

            # If the step handed off to HITL (a write tool opened an approval
            # card), STOP driving the plan. The standard approve→resume flow
            # (process_approval → _resume_after_approval) now owns execution and
            # continuation — synthesizing here would talk over a live approval.
            if await self._has_pending_approval():
                logger.info("[brain] step %s opened HITL approval — handing off", step.n)
                return

            results.append(result)
            remaining = [s for s in remaining if s.n != step.n]
            if result.success:
                done_ok.add(step.n)
            else:
                # REFLECT: if a failed step blocks others, try one bounded replan.
                blocks_others = any(step.n in s.depends_on for s in remaining)
                if blocks_others and replans_left > 0:
                    revised = await self._replan(query, frame, results, state)
                    if revised is not None:
                        logger.info("[brain] replanning (%d left)", replans_left - 1)
                        await self._drive(query, frame, revised, results,
                                          preview_ok=preview_ok, state=state,
                                          replans_left=replans_left - 1)
                        return

        await self._finish(query, plan, results)

    @staticmethod
    def _descendants(step_n: int, plan: BrainPlan) -> set[int]:
        """All steps that transitively depend on ``step_n`` (to prune when a
        conditional is false)."""
        pruned: set[int] = set()
        changed = True
        while changed:
            changed = False
            for s in plan.steps:
                if s.n in pruned:
                    continue
                if step_n in s.depends_on or any(d in pruned for d in s.depends_on):
                    pruned.add(s.n)
                    changed = True
        return pruned

    async def _finish(self, query: str, plan: BrainPlan, results: List[StepResult]) -> None:
        final = await self.executor.synthesize(query, plan, results)
        await self._emit({
            "type": "brain_plan_complete",
            "ok": all(r.success for r in results) if results else False,
        })
        # Route the final answer through the SAME finalize path agents use, so a
        # brain reply gets: history save, CLIENT redaction (security), bravo_reply
        # chip parsing -> agent_reply_v2, interactive parsing, and status complete.
        decision = {"ai_message": AIMessage(content=final), "response_type": "text"}
        await self.orch._finalize_response(decision, agent_name="bravo")
        await self._clear_pause()

    async def _has_pending_approval(self) -> bool:
        try:
            pending = await sync_to_async(
                self.orch.session_manager.get_pending_approvals
            )()
            return bool(pending)
        except Exception:
            return False

    # -- delegation (hand a whole flow to a dedicated agent) --------------
    def _is_project_creation(self, message: str) -> bool:
        try:
            return bool(self.orch._is_project_creation_intent(message))
        except Exception:
            return False

    def _is_client(self) -> bool:
        try:
            from user.constants import UserRoleChoices

            return getattr(self.orch.user, "role", None) == UserRoleChoices.CLIENT
        except Exception:
            return False

    def _project_flow_agent(self) -> str:
        """CLIENTs use the scoped intake wizard; staff use the creation wizard
        (mirrors the existing engine fast-path)."""
        return "project_intake" if self._is_client() else "project_creation"

    def _resolve_flow_agent(self, agent: str, state: dict) -> str:
        """Pick the role-correct variant for project creation; pass others through."""
        if agent in ("project_creation", "project_intake"):
            return self._project_flow_agent()
        return agent

    async def _delegate(
        self, agent: str, workflow: Optional[str], user_message: str, state: dict
    ) -> None:
        """Hand the turn to a dedicated wizard/workflow via the proven sticky
        path. ``_route_to_agent`` makes the agent sticky and runs its first turn
        (its own first question/HITL); the brain then steps aside on subsequent
        turns until the flow completes."""
        agent = self._resolve_flow_agent(agent, state)
        await self.orch._route_to_agent(agent, user_message, state)

    @staticmethod
    def _delegate_message(step, results: List[StepResult]) -> str:
        """Scoped instruction for a delegate step: the step's own goal plus a
        short carry-over from completed dependencies (e.g. the quote a proposal
        builds on). Deliberately omits the full original request so the flow
        stays inside its lane."""
        lines = [step.intent]
        deps = [r for r in results if r.n in step.depends_on and r.success]
        if deps:
            lines.append("\nContext from earlier steps:")
            for r in deps:
                lines.append(f"- {r.summary or r.output}")
        lines.append(
            "\n(Do ONLY this. Any later/related actions are handled separately "
            "by Bravo — don't run ahead.)"
        )
        return "\n".join(lines)

    async def has_delegation_pause_for(self, agent_name: str) -> bool:
        """True if the brain is waiting on ``agent_name``'s flow to finish."""
        pause = await self._load_pause()
        return bool(
            pause
            and pause.get("kind") == "delegate"
            and pause.get("awaiting_agent") == agent_name
        )

    async def resume_after_delegation(
        self, completed_agent: str, done_data: Optional[dict], state: dict
    ) -> bool:
        """Called by the engine when a delegated flow completes. Records the
        flow's result against the paused plan and advances to the next step
        (which may be another delegate, or the final synthesis). Returns True
        if the brain took over the continuation."""
        pause = await self._load_pause()
        if not pause or pause.get("kind") != "delegate":
            return False
        if pause.get("awaiting_agent") != completed_agent:
            return False
        try:
            frame = IntentFrame.model_validate(pause["frame"])
            plan = BrainPlan.model_validate(pause["plan"])
            results = [StepResult.model_validate(r) for r in pause.get("results", [])]
        except Exception as exc:
            logger.warning("[brain] corrupt delegate pause, clearing: %s", exc)
            await self._clear_pause()
            return False

        query = pause.get("query", "")
        n = pause.get("awaiting_step")
        await self._clear_pause()

        # The completed flow left itself sticky; reset to supervisor so that if
        # the chain ends in synthesis we don't strand a stale active agent. The
        # next delegate step (if any) re-stickies via _route_to_agent.
        await sync_to_async(self.orch.session_manager.update_current_agent)("supervisor")
        self.orch.active_agent = None

        # If the delegated flow actually FAILED (e.g. project save error), do NOT
        # march the chain forward onto a missing dependency. Record the failure
        # and synthesize an honest partial summary instead.
        if self._delegation_failed(done_data):
            reason = self._failure_reason(completed_agent, done_data)
            results.append(StepResult(
                n=n, kind="delegate", agent=completed_agent,
                success=False, output=reason, summary=reason,
            ))
            logger.warning(
                "[brain] delegated %s FAILED — stopping chain at step %s: %s",
                completed_agent, n, reason,
            )
            await self._finish(query, plan, results)
            return True

        summary = self._summarize_done(completed_agent, done_data)
        results.append(StepResult(
            n=n, kind="delegate", agent=completed_agent,
            success=True, output=summary, summary=summary,
        ))
        logger.info(
            "[brain] resuming plan after %s completed (step %s done)",
            completed_agent, n,
        )
        await self._drive(query, frame, plan, results, preview_ok=True, state=state)
        return True

    @staticmethod
    def _delegation_failed(done_data: Optional[dict]) -> bool:
        """True if a completed flow's result signals it did NOT succeed."""
        if not done_data:
            return False
        if done_data.get("project_created") is False:
            return True
        if done_data.get("success") is False:
            return True
        if done_data.get("error") or done_data.get("project_save_error"):
            return True
        return False

    @staticmethod
    def _failure_reason(agent: str, done_data: Optional[dict]) -> str:
        err = (done_data or {}).get("project_save_error") or (done_data or {}).get("error")
        base = f"The {agent.replace('_', ' ')} flow did not complete"
        return f"{base}: {err}" if err else f"{base}."

    @staticmethod
    def _summarize_done(agent: str, done_data: Optional[dict]) -> str:
        """One-line result of a completed flow for the next step + synthesis."""
        if not done_data:
            return f"The {agent.replace('_', ' ')} flow completed."
        bits = []
        for key in ("project_code", "quote_number", "quote_total",
                    "proposal_number", "proposal_id", "opportunity_code",
                    "opportunity_id", "invoice_number", "order_code", "order_id",
                    "project_name", "client_name"):
            val = done_data.get(key)
            if val:
                bits.append(f"{key}={val}")
        detail = ", ".join(bits) if bits else "completed"
        return f"The {agent.replace('_', ' ')} flow finished ({detail})."

    async def _emit_plan(self, plan: BrainPlan, results: List[StepResult]) -> None:
        done = {r.n for r in results if r.success}
        failed = {r.n for r in results if not r.success}
        await self._emit({
            "type": "brain_plan_created",
            "reasoning": plan.reasoning,
            "steps": [
                {
                    "n": s.n,
                    "kind": s.kind,
                    "agent": s.agent,
                    "intent": s.intent,
                    "status": ("done" if s.n in done else "failed" if s.n in failed else "pending"),
                }
                for s in plan.steps
            ],
        })

    async def _emit(self, event: dict) -> None:
        cb = getattr(self.orch.callbacks, "on_plan_event", None)
        if cb is None:
            return
        try:
            await cb(event)
        except Exception as exc:
            logger.debug("[brain] plan_event emit failed: %s", exc)

    async def _replan(
        self, query: str, frame: IntentFrame, results: List[StepResult], state: dict
    ) -> Optional[BrainPlan]:
        failed = [r for r in results if not r.success]
        note = "; ".join(f"step {r.n} ({r.agent}) failed: {r.summary}" for r in failed)
        augmented = (
            f"{query}\n\n(Previous attempt had failures: {note}. "
            f"Plan only the remaining work to still satisfy the request.)"
        )
        registry = await sync_to_async(get_registry_for_user)(self.orch.user)
        new_frame = frame.model_copy(update={"summary": augmented})
        return await self._build_plan(augmented, new_frame, registry, self._focus_text(state))

    # -- pause / resume ---------------------------------------------------
    async def _resume(self, user_message: str, pause: dict, state: dict) -> bool:
        kind = pause.get("kind")
        query = pause.get("query", "")
        try:
            frame = IntentFrame.model_validate(pause["frame"])
            plan = BrainPlan.model_validate(pause["plan"])
            results = [StepResult.model_validate(r) for r in pause.get("results", [])]
        except Exception as exc:
            logger.warning("[brain] corrupt pause state, clearing: %s", exc)
            await self._clear_pause()
            return False

        if kind == "preview":
            ans = user_message.strip().lower()
            if ans in _NEGATIVE or ans.startswith(("no", "cancel", "stop")):
                await self._clear_pause()
                await self.orch.callbacks.on_response(
                    "Okay — I've cancelled that. Nothing was changed.", "bravo"
                )
                await self.orch.callbacks.on_status("complete")
                return True
            if ans not in _AFFIRMATIVE and not ans.startswith(("yes", "y", "ok", "go", "do", "proceed", "confirm", "sure")):
                # Not a clear yes/no — re-show the briefing and keep waiting.
                await self.orch.callbacks.on_response(
                    "Just to confirm — should I go ahead with the plan above? (yes / no)",
                    "bravo",
                )
                await self.orch.callbacks.on_status("complete")
                return True
            await self._clear_pause()
            await self._drive(query, frame, plan, results, preview_ok=True, state=state)
            return True

        if kind == "clarify":
            # Treat the message as the answer; re-perceive + re-plan with it.
            await self._clear_pause()
            augmented = f"{query}\n\n(User clarification: {user_message})"
            registry = await sync_to_async(get_registry_for_user)(self.orch.user)
            focus_text = self._focus_text(state)
            history_text = self._history_text(state)
            new_frame = await sync_to_async(Perceiver().perceive)(
                augmented, registry, focus_text, history_text
            )
            if new_frame.mode == "direct" and new_frame.direct_agent:
                await self.orch._route_to_agent(new_frame.direct_agent, augmented, state)
                return True
            new_plan = await self._build_plan(augmented, new_frame, registry, focus_text)
            if new_plan is None:
                return False
            await self._drive(augmented, new_frame, new_plan, [], preview_ok=False, state=state)
            return True

        if kind == "delegate":
            # We only reach here on a FRESH user message while a delegate pause
            # is set AND no flow is active (active == supervisor) — i.e. the
            # flow ended without the engine handing back (abnormal/cancelled).
            # Drop the stale chain and treat this message normally rather than
            # force-resuming a write the user may have abandoned.
            logger.info("[brain] dropping stale delegate chain; routing fresh")
            await self._clear_pause()
            return False

        await self._clear_pause()
        return False

    async def _pause_clarify(
        self, query: str, frame: IntentFrame, plan: BrainPlan,
        results: List[StepResult], question: Optional[str]
    ) -> None:
        await self._save_pause("clarify", query, frame, plan, results)
        await self.orch.callbacks.on_response(
            question or "I need one more detail to continue — could you clarify?", "bravo"
        )
        await self.orch.callbacks.on_status("complete")

    async def _pause_preview(
        self, query: str, frame: IntentFrame, plan: BrainPlan, results: List[StepResult]
    ) -> None:
        await self._save_pause("preview", query, frame, plan, results)
        lines = ["Here's my plan:"]
        for i, s in enumerate(plan.steps, 1):
            verb = "✏️" if s.kind == "execute" else "🔍"
            lines.append(f"  {i}. {verb} {s.intent}")
        text = "\n".join(lines) + "\n\nProceed?"
        await self.orch.callbacks.on_response(text, "bravo")
        # Tappable Yes/No so the frontend renders confirm buttons, not free text.
        await self._emit_preview_chips(text)
        await self.orch.callbacks.on_status("awaiting_confirmation")

    async def _emit_preview_chips(self, text: str) -> None:
        cb = getattr(self.orch.callbacks, "on_agent_reply", None)
        if cb is None:
            return
        try:
            from ai_agents.schemas.bravo_response import BravoReply, Chip, serialize_for_frame

            reply = BravoReply(
                text=text,
                chips=[
                    Chip(id="brain-proceed", label="Yes, proceed", prompt="yes"),
                    Chip(id="brain-cancel", label="No, cancel", prompt="no"),
                ],
            )
            await cb(serialize_for_frame(reply), "bravo")
        except Exception as exc:
            logger.debug("[brain] preview chips emit failed: %s", exc)

    # -- pause persistence (session metadata) -----------------------------
    async def _load_pause(self) -> Optional[dict]:
        def _read():
            meta = getattr(self.orch.session_manager.session, "metadata", None) or {}
            return meta.get("brain_pause")
        try:
            pause = await sync_to_async(_read)()
        except Exception:
            return None
        if not pause:
            return None
        # Expire stale pauses so a long-abandoned preview/clarify can't resume
        # against an outdated plan and mis-execute a write much later.
        ttl = int(getattr(settings, "BRAIN_PAUSE_TTL_SECONDS", 1800))
        saved_at = pause.get("saved_at", 0)
        if saved_at and (time.time() - saved_at) > ttl:
            logger.info("[brain] discarding stale pause (age > %ss)", ttl)
            await self._clear_pause()
            return None
        return pause

    async def _save_pause(
        self, kind: str, query: str, frame: IntentFrame,
        plan: BrainPlan, results: List[StepResult],
        extra: Optional[dict] = None,
    ) -> None:
        payload = {
            "kind": kind,
            "query": query,
            "saved_at": time.time(),
            "frame": frame.model_dump(),
            "plan": plan.model_dump(),
            "results": [r.model_dump() for r in results],
        }
        if extra:
            payload.update(extra)
        await sync_to_async(self.orch.session_manager.update_metadata)(brain_pause=payload)

    async def _clear_pause(self) -> None:
        await sync_to_async(self.orch.session_manager.update_metadata)(brain_pause=None)

"""
AgentOrchestrator — extracted business logic from BusinessAssistantConsumer.

The orchestrator owns the tool loop, routing, approval handling, and agent
lifecycle. It communicates with the transport layer (WebSocket consumer)
exclusively through callbacks.

Design:
- Orchestrator: business logic (routing, tool loop, HITL, context)
- Consumer: WebSocket I/O (connect, disconnect, send, receive, auth)
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine

from asgiref.sync import sync_to_async
from django.conf import settings
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ai_agents.agents.supervisor_agent import (
    AGENT_REGISTRY,
    SupervisorAgent,
    get_registry_for_user,
)
from ai_agents.hitl import HITLManager
from ai_agents.models import BusinessMessage, BusinessOperation
from ai_agents.orchestrator.delegation import (
    is_delegation,
    get_delegation_target,
    push_delegation,
    pop_delegation,
    has_parent,
    clear_delegation_stack,
    delegation_depth,
    MAX_DELEGATION_DEPTH,
)
from ai_agents.orchestrator.redaction import redact_for_client
from ai_agents.schemas.bravo_response import (
    BravoReply,
    Chip,
    parse_bravo_reply,
    serialize_for_frame,
)
from ai_agents.session.business_manager import BusinessSessionManager
from ai_agents.tools._scope import (
    is_client,
    reset_acting_persona,
    reset_acting_user,
    set_acting_persona,
    set_acting_user,
)
from ai_agents.tools.agent_handoff import is_handoff_tool
from ai_agents.utils.llm_content import coerce_to_text
from ai_agents.observability.context import clear_trace_context, set_trace_context
from ai_agents.observability.traceable import trace_llm_operation
from app.utils import format_money
from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)

# Maximum iterations of the consumer tool loop to prevent infinite cycles
MAX_TOOL_LOOP_ITERATIONS = 10
TOOL_TIMEOUT_SECONDS = 30

# Tool-loop guard: after this many identical failed (tool_name, args) calls
# in the same user turn, the orchestrator short-circuits with an explicit
# "stop retrying" error so the LLM can't keep producing the same HITL.
# 2 = one free retry, then guard.
FAILED_TOOL_CALL_THRESHOLD = 2

# Keywords that indicate user wants to create a new project (fast-path detection)
PROJECT_CREATION_KEYWORDS = [
    "create a new project",
    "new project",
    "create project",
    "start a project",
    "start new project",
    "i want to create a project",
]

# For CLIENT users only: "ordering" means a project/merch request, not a sales order.
# Staff "create an order" → order_management via shortcuts.
PROJECT_CREATION_KEYWORDS_CLIENT_ONLY = [
    "i want to order",
    "place an order",
    "start a new order",
    "new order",
    "create an order",
]

# CLIENT-only: team setup / invite flows must reach client_team_onboarding.
# Without this, the CLIENT fast-path always sticks on client_portal.
TEAM_ONBOARDING_KEYWORDS = [
    "add my colleague",
    "add a colleague",
    "add colleague",
    "add my coworkers",
    "add my coworker",
    "add teammate",
    "add a teammate",
    "add team member",
    "add a team member",
    "add my team",
    "invite my team",
    "invite a teammate",
    "invite teammate",
    "onboard my team",
    "set up my team",
    "setup my team",
    "add my colleagues",
    "add someone to this portal",
    "add someone to the portal",
    "invite someone to the portal",
]

# Domain-escape signals: if the active agent does NOT own the entity mentioned
# in the message, bypass the sticky-agent logic and let the LLM router decide.
# This prevents task/order agents from trying to answer billing/client questions.
import re as _re

_BILLING_ESCAPE = _re.compile(
    r"\b(invoice|invoices|billing|bill\b|payment|accounts?\s+receivable|AR\b|outstanding\s+balance|bill\s+to\s+pay|how\s+much\s+(do\s+we|owe|are\s+we\s+owed))\b",
    _re.I,
)
_CLIENT_CONTACT_ESCAPE = _re.compile(
    r"\b(who\s+do\s+i\s+contact|who\s+should\s+i\s+contact|contact\s+(at|for)\b.*\b(client|customer|acme|company)|get\s+in\s+touch|reach\s+out\s+to)\b",
    _re.I,
)

# Agents that own billing — they should NOT escape on billing signals
_BILLING_OWNERS = {"billing_management"}
# Agents that own client contact data
_CLIENT_OWNERS = {"client_management"}


def _should_escape_active_agent(message: str, active_agent_name: str) -> bool:
    """
    Returns True when the message clearly belongs to a different domain
    than the currently active agent. Escaping forces the LLM router to
    pick the correct specialist rather than the sticky agent answering
    a cross-domain question directly.

    Each signal only escapes when the active agent does NOT already own
    that domain — so billing_management never escapes for billing signals,
    but DOES escape for client-contact signals (it doesn't own client data).
    """
    if _BILLING_ESCAPE.search(message) and active_agent_name not in _BILLING_OWNERS:
        return True
    if _CLIENT_CONTACT_ESCAPE.search(message) and active_agent_name not in _CLIENT_OWNERS:
        return True
    return False


# Internal control markers agents embed for the orchestrator that must NEVER
# reach the user. Stripped centrally in _finalize_response.
_INTERNAL_MARKERS = ("READY_TO_CREATE_PROJECT",)
_INTERNAL_MARKER_RE = _re.compile(
    r"`{0,3}\s*(?:" + "|".join(_re.escape(m) for m in _INTERNAL_MARKERS) + r")\s*`{0,3}"
)


def _strip_internal_markers(text: str) -> str:
    """Remove internal control tokens (and any code-fence wrapping them) from a
    user-facing string, collapsing the whitespace they leave behind."""
    if not text:
        return text
    cleaned = _INTERNAL_MARKER_RE.sub("", text)
    # Collapse blank lines / stray fences left after removal.
    lines = [ln for ln in cleaned.splitlines() if ln.strip() not in ("", "```")]
    return "\n".join(lines).strip() if lines else cleaned.strip()


def _loads_lenient(body: str) -> dict:
    """json.loads that tolerates trailing text after the JSON object.

    When an agent drops the closing ``` fence, the regex body can capture
    extra prose after the object. Try a clean parse first; on failure, fall
    back to the outermost ``{ … }`` slice so a valid object still parses.
    """
    body = (body or "").strip()
    try:
        return json.loads(body)
    except Exception:
        start = body.find("{")
        end = body.rfind("}")
        if start != -1 and end > start:
            return json.loads(body[start : end + 1])
        raise


USER_CONTEXT_TOOLS = {"remember_preference"}

# Tools where user_id should DEFAULT to the current user if the LLM didn't
# pass one, but should be kept as-is if the LLM explicitly provided a
# user_id (enables cross-user queries like "show me Kate's badges").
# Separate from USER_CONTEXT_TOOLS, which always overwrites.
USER_DEFAULT_TOOLS = {"get_badges", "get_badge_count"}


def _is_badge_manager(user) -> bool:
    """Owners/PMs/admins see every badge by default (mirrors
    `BadgeViewSet.get_queryset`). Regular employees default to their own
    queue. Used to skip the auto user_id scoping for managers so they can
    ask "show me all open badges" without rewriting the filter."""
    from user.constants import UserRoleChoices

    role = getattr(user, "role", None)
    return role in {
        UserRoleChoices.SUPER_ADMIN,
        UserRoleChoices.ADMIN,
        UserRoleChoices.OWNER,
        UserRoleChoices.PROJECT_MANAGER,
    }

_EMAIL_LIST_TOOLS = frozenset(
    {
        "search_emails",
        "get_emails_by_project",
        "get_emails_by_client",
        "get_recent_emails",
    }
)

_EMAIL_TOOL_TITLES = {
    "search_emails": "Email Search Results",
    "get_emails_by_project": "Project Emails",
    "get_emails_by_client": "Client Emails",
    "get_recent_emails": "Recent Emails",
}


# ---------------------------------------------------------------------------
# Data-table interactive UI configs (additive — read-only tools only)
# ---------------------------------------------------------------------------
# Each entry declares how to turn a tool's JSON result into a `data_table`
# interactive_ui payload for the frontend. If a tool is NOT in this map, the
# legacy markdown response flows through unchanged. If `_build_table_interactive`
# raises on unexpected data, we silently skip the table and fall back to markdown.
#
# Shape:
#   rows_key:      key in tool_result that contains the list of rows
#   title:         display title
#   empty_message: optional empty-state hint
#   columns:       list of {key, label, kind?, truncate?}
#   row_actions:   list of {label, value, icon?, variant?}
#                  (value supports {id} placeholder substituted from row)
# ---------------------------------------------------------------------------

_TABLE_TOOL_CONFIGS: dict[str, dict] = {
    "get_badges": {
        "rows_key": "badges",
        "title": "Badges",
        "empty_message": "No open badges.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "badge_type", "label": "Type", "kind": "status"},
            {"key": "rule_key", "label": "Rule", "kind": "badge"},
            {"key": "description", "label": "Issue", "truncate": 60},
            {"key": "owner", "label": "Owner"},
            {"key": "hours_open", "label": "Hrs", "kind": "number"},
        ],
        "row_actions": [
            {"label": "Resolve", "value": "resolve badge {id}", "icon": "resolve", "variant": "primary"},
        ],
    },
    "get_blocking_badges": {
        "rows_key": "badges",
        "title": "Blocking badges",
        "empty_message": "Nothing blocking — ready to advance.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "rule_key", "label": "Rule", "kind": "badge"},
            {"key": "description", "label": "Issue", "truncate": 60},
            {"key": "owner", "label": "Owner"},
            {"key": "hours_open", "label": "Hrs", "kind": "number"},
        ],
        "row_actions": [
            {"label": "Resolve", "value": "resolve badge {id}", "icon": "resolve", "variant": "primary"},
        ],
    },
    "get_bravo_help_badges": {
        "rows_key": "badges",
        "title": "Bravo-Can-Help badges",
        "empty_message": "No Bravo-help badges pending.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "rule_key", "label": "Rule", "kind": "badge"},
            {"key": "description", "label": "Issue", "truncate": 60},
            {"key": "suggested_action", "label": "Suggested action", "truncate": 60},
            {"key": "hours_open", "label": "Hrs", "kind": "number"},
        ],
    },
    "search_inventory_products": {
        "rows_key": "products",
        "title": "Products",
        "empty_message": "No products matched.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "name", "label": "Name", "truncate": 50},
            {"key": "sku", "label": "SKU", "kind": "badge"},
            {"key": "brand", "label": "Brand"},
            {"key": "total_quantity", "label": "Qty", "kind": "number"},
            {"key": "unit_price", "label": "Price", "kind": "number"},
        ],
    },
    "get_low_stock_products": {
        "rows_key": "low_stock_products",
        "title": "Low-stock products",
        "empty_message": "No products below threshold.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "name", "label": "Name", "truncate": 50},
            {"key": "sku", "label": "SKU", "kind": "badge"},
            {"key": "current_quantity", "label": "On hand", "kind": "number"},
            {"key": "alert_threshold", "label": "Alert at", "kind": "number"},
        ],
    },
    "search_inventory_locations": {
        "rows_key": "locations",
        "title": "Locations",
        "empty_message": "No locations found.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "name", "label": "Name"},
            {"key": "ordering", "label": "Order", "kind": "number"},
            {"key": "is_active", "label": "Active", "kind": "status"},
        ],
    },
    "get_stock_movements": {
        "rows_key": "movements",
        "title": "Stock movements",
        "empty_message": "No movements recorded.",
        "columns": [
            {"key": "id", "label": "ID", "kind": "id"},
            {"key": "movement_type", "label": "Type", "kind": "status"},
            {"key": "quantity_delta", "label": "Δ Qty", "kind": "number"},
            {"key": "source", "label": "Source", "kind": "badge"},
            {"key": "staff", "label": "By"},
            {"key": "performed_at", "label": "When", "kind": "date"},
        ],
    },
    "get_production_stage_by_purchase_order": {
        "rows_key": "tasks",
        "title": "Production stages for PO",
        "empty_message": "No tasks linked to this PO.",
        "columns": [
            {"key": "id", "label": "Task ID", "kind": "id"},
            {"key": "name", "label": "Task", "truncate": 50},
            {"key": "status", "label": "Status", "kind": "status"},
            {"key": "production_stage", "label": "Stage", "kind": "status"},
            {"key": "production_stage_updated_at", "label": "Updated", "kind": "date"},
        ],
    },
}


@dataclass
class OrchestratorCallbacks:
    """
    Callback interface between orchestrator and transport (WebSocket consumer).

    All communication to the client goes through these callbacks.
    """

    on_status: Callable[..., Coroutine] = None
    on_response: Callable[..., Coroutine] = None
    on_error: Callable[..., Coroutine] = None
    on_approval_request: Callable[..., Coroutine] = None
    on_interactive: Callable[..., Coroutine] = None
    on_project_created: Callable[..., Coroutine] = None
    on_upload_prompt: Callable[..., Coroutine] = None
    on_plan_event: Callable[..., Coroutine] = None
    # New: structured envelope for CLIENT portal (Phase 1 of the client portal plan).
    # Fires alongside on_response when the agent emitted a `bravo_reply` fence.
    # Optional — transports that don't support it simply don't attach a handler.
    on_agent_reply: Callable[..., Coroutine] = None


class AgentOrchestrator:
    """
    Owns the business logic for multi-agent routing, tool execution,
    HITL approval handling, and response finalization.

    Transport-agnostic: communicates via OrchestratorCallbacks.
    """

    def __init__(
        self,
        session_manager: BusinessSessionManager,
        user: Any,
        callbacks: OrchestratorCallbacks,
    ):
        self.session_manager = session_manager
        self.user = user
        self.callbacks = callbacks

        self.supervisor = SupervisorAgent()
        self.hitl_manager = HITLManager()
        self.active_agent = None

        self._cancelled = False
        self._processing = False
        self._reroute_depth = 0
        self._cached_user_context: list | None = None
        self._pending_email_list: dict | None = None
        # Additive: holds a data_table interactive payload to emit at finalize
        # time. If None, the legacy markdown response flows through unchanged.
        self._pending_table: dict | None = None
        # Additive: holds an interactive payload produced by the
        # `present_interactive` tool (choice/confirmation/form), emitted at
        # finalize time. Replaces fragile JSON-in-prose for agents that adopt it.
        self._pending_interactive: dict | None = None
        # Idempotency guard: recent (parent, child, reason_hash) handoffs
        # completed in this session turn — blocks re-delegation loops.
        self._recent_handoffs: set[tuple[str, str, str]] = set()

        # Phase D circuit-breaker: hash of the last fallback message emitted
        # in this session. If the same hash tries to emit twice in a row, the
        # second is replaced with a specific-gap template.
        self._last_fallback_hash: str | None = None

        # Tool-loop guard: tracks (tool_name, args_hash) -> count of failed
        # attempts within the current user turn. After the threshold, we
        # short-circuit with a guard-rail error so the LLM can't loop
        # forever retrying the same failing call. Cleared per user message.
        self._failed_tool_calls: dict[tuple[str, str], int] = {}

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    @trace_llm_operation("bravo_process_message", "orchestrator")
    async def process_message(self, user_message: str):
        """
        Process a user message through the tool loop.

        Flow:
        1. Check for pending approvals (block new messages if any)
        2. If active domain agent -> delegate directly
        3. If project creation intent -> fast-path route
        4. Otherwise -> supervisor routes to correct agent
        5. Enter unified tool loop
        """
        self._cancelled = False
        self._processing = True
        self._reroute_depth = 0
        self._pending_email_list = None
        self._pending_table = None
        self._recent_handoffs = set()
        self._failed_tool_calls = {}

        session = await sync_to_async(lambda: getattr(self.session_manager, "session", None))()
        set_trace_context(
            session_id=str(getattr(session, "id", None) or self.session_id or "none"),
            user_id=getattr(self.user, "id", None) if self.user else "system",
        )

        # Bind persona for the full turn so every agent's system prompt picks
        # up the right tone via `get_voice_prompt()`. Staff sessions get None
        # (base voice unchanged). Cached 1h per user inside detect_persona.
        persona_token = set_acting_persona(self._resolve_persona())

        # Reset per-turn capability cache so stale permissions don't carry
        # over if membership was changed since the last turn.
        try:
            from ai_agents.services.client_permissions import clear_capabilities_cache

            clear_capabilities_cache()
        except Exception:
            pass

        try:
            # Guard: block new messages while approvals are pending
            pending = await sync_to_async(self.session_manager.get_pending_approvals)()
            if pending:
                await self.callbacks.on_response(
                    "Please resolve the pending approval(s) before sending a new message.",
                    "system",
                )
                return

            await self.callbacks.on_status("thinking")

            # Save user message
            await sync_to_async(self.session_manager.save_message)(
                role="user",
                content=user_message,
            )

            if self._cancelled:
                return

            # Load current state
            state = await self.load_state()

            # Context resolution: resolve entity codes and pronouns before routing
            if getattr(settings, "USE_WORKFLOW_ENGINE", False):
                from ai_agents.orchestrator.context_resolver import resolve_context
                state = await sync_to_async(resolve_context)(user_message, state)

            current_agent_name = state.get("current_agent", "supervisor")

            if self._cancelled:
                return

            # If a domain agent is active, delegate directly (all roles).
            # Exception 1: if the client is in client_portal but expresses a
            # project creation intent, transfer to project_intake so the guided
            # wizard starts instead of the portal trying to handle it.
            # Exception 2: if the message clearly belongs to a DIFFERENT domain
            # (domain-escape), bypass the sticky agent so the LLM router can
            # pick the correct specialist instead of the agent answering a
            # cross-domain question with incomplete tools.
            if (
                current_agent_name != "supervisor"
                and current_agent_name in AGENT_REGISTRY
            ):
                if (
                    current_agent_name == "client_portal"
                    and self._is_project_creation_intent(user_message)
                ):
                    logger.debug(
                        "CLIENT in client_portal expressed project creation intent "
                        "— transferring to project_intake"
                    )
                    await self._route_to_agent("project_intake", user_message, state)
                    return

                if (
                    current_agent_name == "client_portal"
                    and self._is_team_onboarding_intent(user_message)
                ):
                    logger.debug(
                        "CLIENT in client_portal expressed team onboarding intent "
                        "— transferring to client_team_onboarding"
                    )
                    await self._route_to_agent(
                        "client_team_onboarding", user_message, state
                    )
                    return

                # Domain-escape: skip sticky agent when message is clearly for
                # a different specialist (e.g. billing while task_mgmt is active)
                if _should_escape_active_agent(user_message, current_agent_name):
                    logger.debug(
                        "Domain escape: bypassing active agent '%s' for cross-domain message",
                        current_agent_name,
                    )
                    # Fall through to shortcuts → LLM router below
                else:
                    logger.debug("Continuing with active agent: %s", current_agent_name)
                    self.active_agent = await sync_to_async(self.supervisor.get_agent)(
                        current_agent_name
                    )
                    if self.active_agent:
                        decision = await sync_to_async(self.active_agent.get_llm_decision)(
                            user_message, state
                        )
                        await self._tool_loop(decision, current_agent_name)
                        return
                    else:
                        await sync_to_async(self.session_manager.update_current_agent)(
                            "supervisor"
                        )

            # Fast-path: project creation intent. CLIENTs land in the
            # client-scoped intake agent; staff use the internal creation
            # agent. Both wrap the same underlying conversation; the intake
            # variant just locks client_id to the caller.
            if self._is_project_creation_intent(user_message):
                is_client_user = (
                    self.user is not None
                    and getattr(self.user, "role", None) == UserRoleChoices.CLIENT
                )
                intake_agent = "project_intake" if is_client_user else "project_creation"
                logger.debug(
                    "Project creation intent detected - routing to %s", intake_agent
                )
                await self._route_to_agent(intake_agent, user_message, state)
                return

            # CLIENT team-onboarding fast-path (before generic client_portal).
            if (
                self.user is not None
                and getattr(self.user, "role", None) == UserRoleChoices.CLIENT
                and self._is_team_onboarding_intent(user_message)
            ):
                logger.debug("CLIENT team onboarding intent → client_team_onboarding")
                await self._route_to_agent(
                    "client_team_onboarding", user_message, state
                )
                return

            # CLIENT fast-path: skip supervisor and all LLM routers entirely.
            # Must come before BRAVO_NEW_ROUTER so the LLM router never fires
            # for CLIENT users (it doesn't know about client_portal).
            if (
                self.user is not None
                and getattr(self.user, "role", None) == UserRoleChoices.CLIENT
            ):
                logger.debug("CLIENT user fast-path → client_portal")
                await self._route_to_agent("client_portal", user_message, state)
                return

            # Shortcut routing: zero-cost regex fast-path — runs BEFORE the LLM
            # router so common high-confidence intents never pay an LLM call.
            if getattr(settings, "USE_WORKFLOW_ENGINE", False):
                from ai_agents.orchestrator.shortcuts import match_shortcut

                shortcut = match_shortcut(user_message)
                if shortcut:
                    agent_name, workflow_id = shortcut
                    if workflow_id:
                        started = await self._start_workflow(
                            workflow_id, agent_name, user_message, state
                        )
                        if started:
                            return
                    logger.debug("Shortcut routing to %s", agent_name)
                    await self._route_to_agent(agent_name, user_message, state)
                    return

            # --- NEW UNIFIED ROUTER PATH (staff only — CLIENT already handled above) ---
            if getattr(settings, "BRAVO_NEW_ROUTER", False):
                if await self._route_via_llm_router(user_message, state, current_agent_name):
                    return
                # Router declined / fell through → continue to legacy path below

            # Planner path: multi-domain queries get a plan + executor
            if getattr(settings, "BRAVO_USE_PLANNER", False):
                from ai_agents.orchestrator.engine_planner import maybe_run_planner
                if await maybe_run_planner(self, user_message, state):
                    return

            # Ask supervisor to route
            logger.debug("Routing via supervisor: %s...", user_message[:50])
            decision = await sync_to_async(self.supervisor.get_llm_decision)(
                user_message, state
            )

            response_type = decision["response_type"]

            if response_type == "route":
                route_to = decision["route_to"]
                await self._route_to_agent(route_to, user_message, state)
            elif response_type == "text":
                await self._finalize_response(decision, agent_name="supervisor")
            else:
                logger.warning("Unexpected supervisor response_type: %s", response_type)
                await self._finalize_response(decision, agent_name="supervisor")

        except Exception as e:
            if not self._cancelled:
                logger.error("Error processing message: %s", e, exc_info=True)
                error_msg = str(e)
                # Provide user-friendly messages for common API errors
                if "429" in error_msg or "insufficient_quota" in error_msg or "rate_limit" in error_msg.lower():
                    error_msg = "Bravo's AI service is temporarily unavailable due to rate limits. Please try again in a moment."
                elif "401" in error_msg or "invalid_api_key" in error_msg:
                    error_msg = "Bravo's AI service is not configured properly. Please contact an administrator."
                elif "timeout" in error_msg.lower() or "timed out" in error_msg.lower():
                    error_msg = "The request took too long. Please try again or simplify your request."
                else:
                    error_msg = f"Something went wrong while processing your request. Please try again."
                await self.callbacks.on_error(error_msg)
                await self.callbacks.on_status("error")
        finally:
            self._processing = False
            reset_acting_persona(persona_token)
            clear_trace_context()

    def _resolve_persona(self) -> str | None:
        """Detect the persona for this turn.

        Returns a persona string for CLIENT users, or None for staff (the
        base voice prompt is unchanged for internal roles).
        """
        from user.constants import UserRoleChoices

        if self.user is None:
            return None
        if getattr(self.user, "role", None) != UserRoleChoices.CLIENT:
            return None
        try:
            from ai_agents.services.client_persona import detect_persona

            return detect_persona(self.user).persona
        except Exception as exc:
            logger.warning("persona detection failed: %s", exc)
            return None

    async def process_approval(self, data: dict):
        """Handle user's approval/rejection response."""
        approval_id = data.get("approval_id")
        approved = data.get("approved", False)
        edited_args = data.get("edited_args")
        reason = data.get("reason", "")

        if not approval_id:
            await self.callbacks.on_error("Missing approval_id")
            return

        try:
            approval_id_int = int(approval_id)
        except (ValueError, TypeError):
            await self.callbacks.on_error("Invalid approval_id")
            return

        operation = await sync_to_async(self.session_manager.resolve_approval)(
            operation_id=approval_id_int,
            approved=approved,
            user=self.user,
            edited_args=edited_args,
            reason=reason,
        )

        if not operation:
            await self.callbacks.on_error(
                "Approval request not found or already resolved"
            )
            return

        # Re-resolve the agent that owns the tool BEFORE executing. The approval
        # arrives on a later message, by which point the in-memory active_agent
        # may have been cleared or restored (e.g. the Bravo Brain executor
        # restores active_agent after each step). Rebuilding from the operation's
        # agent_name guarantees _execute_tool finds the tool regardless.
        if operation.agent_name and operation.agent_name in AGENT_REGISTRY:
            owner = await sync_to_async(self.supervisor.get_agent)(operation.agent_name)
            if owner is not None:
                self.active_agent = owner

        if approved:
            # --- Workflow approval ---
            # If this is a workflow HITL, execute the final workflow step
            # instead of calling a regular tool.
            if operation.tool_name.startswith("__workflow__"):
                await self._handle_workflow_approval(operation)
                return

            await self.callbacks.on_status("executing", tool=operation.tool_name)

            final_args = dict(operation.tool_input)
            tool_call_id = final_args.pop("_tool_call_id", "")

            result = await self._execute_tool(operation.tool_name, final_args)

            is_error = isinstance(result, dict) and bool(result.get("error"))
            await sync_to_async(self.session_manager.complete_operation)(
                operation=operation,
                tool_output=result
                if isinstance(result, dict)
                else {"result": str(result)},
                success=not is_error,
            )

            # If the tool returned an error after approval, surface it directly
            # to the user instead of passing it to the LLM. Passing an error
            # to the LLM causes it to retry the same HITL tool, creating an
            # infinite approval loop.
            if is_error:
                error_msg = result["error"]
                await self.callbacks.on_response(
                    f"The action could not be completed: {error_msg}\n\n"
                    "Please check the details and try again.",
                    operation.agent_name or "system",
                )
                await self.callbacks.on_status("complete")
                # Clear pending context so the session is not stuck
                await sync_to_async(self.session_manager.update_metadata)(
                    _pending_context={},
                )
                return

            tool_result_msg = ToolMessage(
                content=json.dumps(result, default=str) if isinstance(result, dict) else str(result),
                tool_call_id=tool_call_id,
            )

            await self._resume_after_approval(tool_result_msg)

        else:
            tool_input = dict(operation.tool_input)
            tool_call_id = tool_input.pop("_tool_call_id", "")

            rejection_msg = ToolMessage(
                content=json.dumps({"rejected": True, "reason": reason}),
                tool_call_id=tool_call_id,
            )

            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.APPROVAL_RESPONSE,
                agent_name="user",
                tool_name=operation.tool_name,
                tool_input={"rejected": True, "reason": reason},
                success=True,
            )

            await self._resume_after_approval(rejection_msg)

    async def cancel(self, reason: str = "User requested stop"):
        """Handle stop/cancel request."""
        self._cancelled = True

        # Reject all pending approvals
        pending_ops = await sync_to_async(self.session_manager.get_pending_approvals)()
        for op in pending_ops:
            await sync_to_async(self.session_manager.resolve_approval)(
                operation_id=op.id,
                approved=False,
                user=self.user,
                reason="Cancelled by user",
            )

        # Clear pending context and delegation stack
        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        agent_context = (metadata or {}).get("agent_context", {})
        agent_context = clear_delegation_stack(agent_context)
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={},
            agent_context=agent_context,
        )

        # Reset to supervisor
        await sync_to_async(self.session_manager.update_current_agent)("supervisor")
        self.active_agent = None

        # Log (session property may trigger DB query, so wrap in sync_to_async)
        session = await sync_to_async(lambda: self.session_manager.session)()
        if session:
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="user",
                tool_input={"action": "stop", "reason": reason},
            )

        await self.callbacks.on_status("cancelled", reason=reason)
        await self.callbacks.on_response(
            f"Stopped. {reason}\n\nWhat would you like to do instead?",
            "supervisor",
        )

        self._processing = False

    def generate_greeting(self, name: str = "") -> str:
        """Generate initial greeting from the supervisor."""
        return self.supervisor.generate_greeting(name=name)

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    @property
    def is_processing(self) -> bool:
        return self._processing

    # -------------------------------------------------------------------------
    # Internal: Routing & Tool Loop
    # -------------------------------------------------------------------------

    def _is_project_creation_intent(self, message: str) -> bool:
        """Fast-path detection for project creation intent."""
        message_lower = message.lower().strip()
        if any(keyword in message_lower for keyword in PROJECT_CREATION_KEYWORDS):
            return True
        # "ordering" = project/merch request for CLIENT users only.
        # For staff, "create an order" routes to order_management via shortcuts.
        if (
            self.user is not None
            and getattr(self.user, "role", None) == UserRoleChoices.CLIENT
            and any(keyword in message_lower for keyword in PROJECT_CREATION_KEYWORDS_CLIENT_ONLY)
        ):
            return True
        return False

    def _is_team_onboarding_intent(self, message: str) -> bool:
        """Fast-path detection for CLIENT team invite / onboarding intent."""
        message_lower = message.lower().strip()
        return any(keyword in message_lower for keyword in TEAM_ONBOARDING_KEYWORDS)

    def _client_chip_fallback(self, content: str) -> BravoReply:
        """Build a BravoReply with persona/default chips when the LLM omitted them.

        Andy's Week 3 acceptance criteria require chips on every CLIENT turn.
        Prompts already demand a `bravo_reply` fence, but the model still skips
        it on short redirects and intake turns — this is defense-in-depth,
        parallel to `redact_for_client`.
        """
        chips: list[Chip] = []
        try:
            from ai_agents.services.client_chips import get_chips

            payload = get_chips(self.user, limit=3)
            for raw in payload.get("chips") or []:
                label = (raw.get("label") or "").strip()
                prompt = (raw.get("prompt") or "").strip()
                cid = (raw.get("id") or "chip").strip() or "chip"
                if not label or not prompt:
                    continue
                words = [w for w in label.split() if w]
                if len(words) > 5:
                    label = " ".join(words[:5])
                try:
                    chips.append(
                        Chip(
                            id=cid[:64],
                            label=label,
                            prompt=prompt,
                            icon=raw.get("icon") or "",
                        )
                    )
                except Exception:
                    continue
        except Exception as exc:
            logger.debug("client chip fallback get_chips failed: %s", exc)

        if not chips:
            chips = [
                Chip(
                    id="show-projects",
                    label="Show my projects",
                    prompt="Show me my projects",
                ),
                Chip(
                    id="start-project",
                    label="Start a project",
                    prompt="I want to start a new project",
                ),
                Chip(
                    id="billing-summary",
                    label="Billing summary",
                    prompt="What's my billing situation right now?",
                ),
            ]

        logger.info(
            "[chips] CLIENT fallback injected %d chip(s) for user=%s",
            len(chips),
            getattr(self.user, "id", "?"),
        )
        return BravoReply(text=content or "", chips=chips[:4])

    def _parse_delegation_context(self, context_str: str, focus: dict) -> dict:
        """
        Parse a delegation context string and update focus with entity data.

        Accepts two formats:
        1. JSON  – {"entities": {"project_id": 5, "client_name": "Acme"},
                    "summary": "...", "from_agent": "order_management"}
        2. Legacy key=value – "client_id=123, project_id=456"

        JSON is preferred; agents should always pass JSON context for richer
        handoffs.  Legacy parsing is kept for backwards compatibility.
        """
        if not context_str:
            return focus

        focus = dict(focus)

        import json
        import re

        # --- Try JSON first ---
        raw = context_str.strip()
        if raw.startswith("{"):
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                data = {}

            entities = data.get("entities") or {}
            # Store the human-readable summary so receiving agent prompts can use it
            if data.get("summary"):
                focus["_handoff_summary"] = data["summary"]
            if data.get("from_agent"):
                focus["_handoff_from"] = data["from_agent"]

            id_map = {
                "client": ("client_id", "client_name"),
                "project": ("project_id", "project_name", "project_code"),
                "order": ("order_id", "order_code"),
                "task": ("task_id",),
                "quote": ("quote_id", "quote_code"),
                "opportunity": ("opportunity_id",),
                "badge": ("badge_id",),
            }
            for entity, keys in id_map.items():
                for key in keys:
                    val = entities.get(key)
                    if val is None:
                        continue
                    focus.setdefault(entity, {})
                    if key.endswith("_id") and str(val).isdigit():
                        focus[entity]["id"] = int(val)
                    elif key.endswith("_name"):
                        focus[entity].setdefault("name", str(val))
                    elif key.endswith("_code"):
                        focus[entity].setdefault("code", str(val))

            # Badge delegations carry a rich badge_context payload so the
            # domain agent's first message has full context without extra fetches.
            if data.get("badge_context"):
                focus["badge_context"] = data["badge_context"]

            return focus

        # --- Legacy key=value fallback ---
        patterns = {
            "client": (r"client_id=(\d+)", r"client_name=([^,\n]+)", r"client=([^,\n]+)"),
            "project": (r"project_id=(\d+)", r"project_name=([^,\n]+)", r"project=([^,\n]+)"),
            "order": (r"order_id=(\d+)",),
            "task": (r"task_id=(\d+)",),
            "meeting": (r"meeting_id=(\d+)",),
        }
        for entity_type, regexes in patterns.items():
            for regex in regexes:
                match = re.search(regex, context_str, re.IGNORECASE)
                if match:
                    value = match.group(1).strip()
                    focus.setdefault(entity_type, {})
                    if value.isdigit():
                        focus[entity_type]["id"] = int(value)
                    else:
                        focus[entity_type]["name"] = value
                    break

        return focus

    def _merge_extracted_into_focus(
        self, extracted, focus: dict, agent_context: dict
    ) -> dict:
        """
        Merge router-extracted entities into focus without overwriting richer
        existing data.  Only writes a key if focus doesn't already have an id
        for that entity, so a known project_id is never replaced by a bare code.
        Accepts either a Pydantic ExtractedEntities model or a plain dict.
        """
        focus = dict(focus)

        # Normalise to dict regardless of whether it's a Pydantic model or dict
        if hasattr(extracted, "model_dump"):
            extracted = extracted.model_dump(exclude_none=True)
        if not isinstance(extracted, dict):
            return focus

        code_to_entity = {
            "project_code": "project",
            "order_code": "order",
            "task_code": "task",
            "quote_code": "quote",
        }
        name_to_entity = {
            "client_name": "client",
            "project_name": "project",
        }

        for key, entity in code_to_entity.items():
            value = extracted.get(key)
            if value and not (focus.get(entity) or {}).get("id"):
                focus.setdefault(entity, {})["code"] = value

        for key, entity in name_to_entity.items():
            value = extracted.get(key)
            if value and not (focus.get(entity) or {}).get("id"):
                focus.setdefault(entity, {})["name"] = value

        return focus

    # ------------------------------------------------------------------
    # Workflow engine integration
    # ------------------------------------------------------------------

    async def _start_workflow(
        self,
        workflow_id: str,
        agent_name: str,
        user_message: str,
        state: dict,
    ) -> bool:
        """
        Start a guided workflow. Auto-runs deterministic steps, then
        routes to the agent for LLM steps. Returns True if the workflow
        was started and handled, False if it should fall through.
        """
        from ai_agents.orchestrator.workflow_integration import (
            get_workflow_config,
            run_deterministic_steps,
            build_llm_step_context,
        )
        from ai_agents.workflows.engine import WorkflowEngine

        config = get_workflow_config(workflow_id)
        if not config:
            logger.warning("Workflow '%s' not found in registry", workflow_id)
            return False

        session = await sync_to_async(lambda: self.session_manager.session)()
        engine = WorkflowEngine(session=session, user=self.user)

        try:
            draft = await sync_to_async(engine.start_workflow)(config)
        except PermissionError as exc:
            await self.callbacks.on_response(str(exc), "system")
            await self.callbacks.on_status("complete")
            return True

        logger.info(
            "Workflow started: %s (draft_id=%d) for agent %s",
            workflow_id, draft.id, agent_name,
        )

        # Store active workflow in session metadata
        await sync_to_async(self.session_manager.update_metadata)(
            _active_workflow={
                "draft_id": draft.id,
                "workflow_id": workflow_id,
                "agent_name": agent_name,
            },
        )

        # Run deterministic steps until we hit an LLM/HITL step
        result = await sync_to_async(run_deterministic_steps)(engine, draft, config)

        if result["status"] == "error":
            error_msg = result.get("description") or result.get("data", {}).get("error", "Unknown error")
            await self.callbacks.on_response(
                f"Could not start the workflow: {error_msg}", "system"
            )
            await self.callbacks.on_status("complete")
            return True

        if result["status"] == "completed":
            return await self._handle_workflow_completed(draft, agent_name)

        if result["status"] == "needs_llm":
            # Route to agent with workflow context injected
            step_config = {"name": result["step_name"], "description": result["description"]}
            workflow_context = build_llm_step_context(draft, step_config)

            # Inject workflow context into user message
            augmented_message = user_message + workflow_context
            await self._route_to_agent(agent_name, augmented_message, state)
            return True

        if result["status"] == "needs_confirmation":
            await self._handle_workflow_hitl(draft, config, agent_name)
            return True

        return False

    async def _handle_workflow_completed(
        self, draft: "WorkflowDraft", agent_name: str
    ) -> bool:
        """Handle a workflow that completed all steps (including final execute)."""
        result = draft.draft_payload.get("result", {})
        message = result.get("message", "Workflow completed successfully.")

        await self.callbacks.on_response(message, agent_name)
        await self.callbacks.on_status("complete")

        # Clear active workflow from session metadata
        await sync_to_async(self.session_manager.update_metadata)(
            _active_workflow={},
        )
        return True

    async def _handle_workflow_hitl(
        self,
        draft: "WorkflowDraft",
        config: dict,
        agent_name: str,
    ):
        """
        Present a workflow HITL confirmation. Uses the existing HITL
        approval system by creating a synthetic approval request.
        """
        from ai_agents.orchestrator.workflow_integration import (
            build_workflow_hitl_preview,
        )

        preview_data = build_workflow_hitl_preview(draft)
        preview = preview_data.get("preview", {})
        entities = preview_data.get("collected_entities", {})

        # Build a human-readable summary
        summary_parts = [f"**{config.get('name', draft.workflow_type)}**"]
        if entities.get("client_name"):
            summary_parts.append(f"Client: {entities['client_name']}")
        if entities.get("title"):
            summary_parts.append(f"Title: {entities['title']}")
        if preview.get("est_price"):
            summary_parts.append(f"Est. Price: ${format_money(preview['est_price'])}")
        if preview.get("total_chars"):
            summary_parts.append(f"Content: {preview['total_chars']:,} chars generated")

        section_previews = preview.get("section_previews", {})
        if section_previews:
            summary_parts.append("\n**Sections:**")
            for name, snippet in section_previews.items():
                summary_parts.append(f"  • {name}: {snippet}")

        summary = "\n".join(summary_parts)

        # Create a pending approval via the existing HITL system
        session = await sync_to_async(lambda: self.session_manager.session)()
        from ai_agents.models import BusinessOperation

        operation = await sync_to_async(BusinessOperation.objects.create)(
            session=session,
            operation_type=BusinessOperation.OperationType.APPROVAL_REQUEST,
            agent_name=agent_name,
            tool_name=f"__workflow__{draft.workflow_type}",
            tool_input={
                "_tool_call_id": f"wf-{draft.id}",
                "_workflow_draft_id": draft.id,
                "_workflow_id": config["id"],
            },
            approval_status=BusinessOperation.ApprovalStatus.PENDING,
        )

        # Build editable fields from collected entities
        editable_fields = []
        read_only_fields = []
        for key, val in entities.items():
            if key.startswith("resolved_") or key.startswith("_"):
                read_only_fields.append({"name": key, "value": str(val)})
            else:
                editable_fields.append({
                    "name": key,
                    "type": "text",
                    "value": str(val) if val is not None else "",
                    "label": key.replace("_", " ").title(),
                })

        approval_payload = {
            "approval_id": str(operation.id),
            "tool_name": f"__workflow__{draft.workflow_type}",
            "tool_call_id": f"wf-{draft.id}",
            "summary": summary,
            "editable_fields": editable_fields,
            "read_only_fields": read_only_fields,
            "agent": agent_name,
        }

        # Save pending context for resumption
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={
                "read_results": [],
                "pending_ids": [operation.id],
                "has_pending_tools": True,
                "agent_name": agent_name,
                "ai_tool_calls": [],
                "ai_content": "",
                "_is_workflow": True,
                "_workflow_draft_id": draft.id,
                "_workflow_id": config["id"],
            },
        )

        await self.callbacks.on_approval_request(approval_payload)
        await self.callbacks.on_status("awaiting_approval")

    async def _handle_workflow_tool_intercept(
        self,
        draft: "WorkflowDraft",
        tool_name: str,
        tool_args: dict,
        tool_call_id: str,
        agent_name: str,
        decision: dict,
    ) -> bool:
        """
        Intercept a tool call during an active workflow. Instead of
        executing the tool directly, harvest args into draft entities,
        advance past the LLM step, run remaining deterministic steps,
        and present HITL if needed.

        Returns True if intercepted, False to let normal tool flow proceed.
        """
        from ai_agents.orchestrator.workflow_integration import (
            get_workflow_config,
            get_workflow_target_tool,
            populate_entities_from_tool_args,
            advance_past_llm_step,
        )
        from ai_agents.workflows.engine import WorkflowEngine

        config = get_workflow_config(draft.workflow_type)
        if not config:
            return False

        target_tool = get_workflow_target_tool(config)
        if tool_name != target_tool:
            return False

        logger.info(
            "Workflow intercept: agent called '%s' during workflow '%s' — "
            "harvesting args and advancing workflow steps",
            tool_name, draft.workflow_type,
        )

        # Harvest tool args into draft entities
        await sync_to_async(populate_entities_from_tool_args)(draft, tool_args)

        # Advance past the LLM step and run remaining deterministic steps
        session = await sync_to_async(lambda: self.session_manager.session)()
        engine = WorkflowEngine(session=session, user=self.user)

        result = await sync_to_async(advance_past_llm_step)(engine, draft, config)

        if result["status"] == "error":
            error_msg = result.get("description") or result.get("data", {}).get("error", "Unknown error")
            # Send error as tool result so agent can react
            tool_result = ToolMessage(
                content=json.dumps({"error": error_msg}),
                tool_call_id=tool_call_id,
            )
            state = decision.get("state", {})
            new_decision = await sync_to_async(
                self.active_agent.continue_with_tool_results
            )([tool_result], state)
            await self._tool_loop(new_decision, agent_name)
            return True

        if result["status"] == "completed":
            # Workflow fully done — send success as tool result
            final_result = draft.draft_payload.get("result", {"success": True})
            tool_result = ToolMessage(
                content=json.dumps(final_result, default=str),
                tool_call_id=tool_call_id,
            )

            # Clear active workflow
            await sync_to_async(self.session_manager.update_metadata)(
                _active_workflow={},
            )

            state = decision.get("state", {})
            new_decision = await sync_to_async(
                self.active_agent.continue_with_tool_results
            )([tool_result], state)
            await self._tool_loop(new_decision, agent_name)
            return True

        if result["status"] == "needs_confirmation":
            # Send a "processing" tool result so the agent knows something happened,
            # then show HITL
            tool_result = ToolMessage(
                content=json.dumps({
                    "status": "awaiting_confirmation",
                    "message": "Proposal preview generated. Waiting for user approval.",
                }),
                tool_call_id=tool_call_id,
            )
            # We don't continue the tool loop — instead show HITL
            await self._handle_workflow_hitl(draft, config, agent_name)
            return True

        return False

    async def _handle_workflow_approval(self, operation):
        """Execute the final workflow step after user approves the HITL preview."""
        from ai_agents.orchestrator.workflow_integration import (
            get_workflow_config,
            run_deterministic_steps,
        )
        from ai_agents.workflows.engine import WorkflowEngine
        from ai_agents.models import WorkflowDraft

        tool_input = dict(operation.tool_input)
        draft_id = tool_input.get("_workflow_draft_id")
        workflow_id = tool_input.get("_workflow_id")
        agent_name = operation.agent_name or "system"

        await self.callbacks.on_status("executing", tool=f"workflow:{workflow_id}")

        draft = await sync_to_async(
            WorkflowDraft.objects.filter(id=draft_id).first
        )()
        if not draft:
            await self.callbacks.on_response(
                "Workflow draft not found. It may have expired.", "system"
            )
            await self.callbacks.on_status("complete")
            return

        config = get_workflow_config(workflow_id)
        if not config:
            await self.callbacks.on_response(
                f"Workflow '{workflow_id}' not found in registry.", "system"
            )
            await self.callbacks.on_status("complete")
            return

        # Mark HITL step as completed and advance
        draft.completed_steps = list(draft.completed_steps) + [draft.current_step]
        await sync_to_async(draft.save)(update_fields=["completed_steps", "updated_at"])

        session = await sync_to_async(lambda: self.session_manager.session)()
        engine = WorkflowEngine(session=session, user=self.user)

        next_step = await sync_to_async(engine.advance_step)(draft, config)
        if next_step is None:
            # No more steps — workflow was already completed
            await sync_to_async(engine.complete_workflow)(draft)
            result = draft.draft_payload.get("result", {})
            message = result.get("message", "Workflow completed successfully.")

            await sync_to_async(self.session_manager.complete_operation)(
                operation=operation,
                tool_output=result,
                success=True,
            )
            await sync_to_async(self.session_manager.update_metadata)(
                _pending_context={},
                _active_workflow={},
            )
            await self.callbacks.on_response(message, agent_name)
            await self.callbacks.on_status("complete")
            return

        # Run remaining deterministic steps (e.g. execute_create)
        result = await sync_to_async(run_deterministic_steps)(engine, draft, config)

        if result["status"] == "error":
            error_msg = result.get("description") or result.get("data", {}).get("error", "Unknown error")
            await sync_to_async(self.session_manager.complete_operation)(
                operation=operation,
                tool_output={"error": error_msg},
                success=False,
            )
            await sync_to_async(self.session_manager.update_metadata)(
                _pending_context={},
                _active_workflow={},
            )
            await self.callbacks.on_response(
                f"The workflow could not be completed: {error_msg}", agent_name
            )
            await self.callbacks.on_status("complete")
            return

        # Success — workflow completed
        final_result = draft.draft_payload.get("result", {"success": True})
        message = final_result.get("message", "Done!")

        await sync_to_async(self.session_manager.complete_operation)(
            operation=operation,
            tool_output=final_result,
            success=True,
        )
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={},
            _active_workflow={},
        )
        await self.callbacks.on_response(message, agent_name)
        await self.callbacks.on_status("complete")

    async def _route_to_agent(self, agent_name: str, user_message: str, state: dict):
        """Route to a domain agent and enter its tool loop."""
        # Role gate: CLIENT users can only be routed to client-allowlisted
        # agents. Any other target (hallucinated by the LLM, or triggered
        # by a deterministic path that ignored role) is refused here so
        # the gate is closed even if upstream filtering is bypassed.
        allowed_registry = get_registry_for_user(self.user)
        if agent_name not in allowed_registry:
            logger.warning(
                "Blocked route to '%s' for user %s (role=%s) — not in allowed registry",
                agent_name,
                getattr(self.user, "id", "?"),
                getattr(self.user, "role", "?"),
            )
            await self.callbacks.on_response(
                "I can't help with that from your portal. If you need this, "
                "please reach out to your LFB contact.",
                "supervisor",
            )
            await self.callbacks.on_status("complete")
            return

        await self.callbacks.on_status("routing", agent=agent_name)

        self.active_agent = await sync_to_async(self.supervisor.get_agent)(agent_name)
        if not self.active_agent:
            await self.callbacks.on_error(f"Agent '{agent_name}' not available")
            await self.callbacks.on_status("error")
            return

        await sync_to_async(self.session_manager.update_current_agent)(agent_name)

        # For project intake/creation, record the message index where the intake
        # conversation starts. This lets the inner project manager filter out prior
        # messages from other agents (e.g. client_portal) so the LLM only sees its
        # own Q&A and cannot mistake an intent message for a project confirmation.
        if agent_name in ("project_intake", "project_creation"):
            ctx = dict(state.get("agent_context") or {})
            if "intake_start_idx" not in ctx:
                ctx["intake_start_idx"] = len(state.get("messages", []))
                await sync_to_async(self.session_manager.update_metadata)(
                    agent_context=ctx
                )
                state = dict(state)
                state["agent_context"] = ctx

        decision = await sync_to_async(self.active_agent.get_llm_decision)(
            user_message, state
        )

        await self._tool_loop(decision, agent_name)

    async def _tool_loop(self, decision: dict, agent_name: str):
        """
        Unified tool loop that works with any agent.

        Handles:
        - "done" -> return to supervisor (_handle_agent_done)
        - "text" -> finalize response
        - "route" -> re-route (shouldn't happen from domain agents)
        - "tool_calls" -> classify read/write, execute, loop
        """
        for iteration in range(MAX_TOOL_LOOP_ITERATIONS):
            if self._cancelled:
                return

            response_type = decision["response_type"]
            _tc = decision.get("tool_calls", [])
            logger.debug(
                "[_tool_loop] iter=%d agent=%s type=%s tool_calls=%s",
                iteration, agent_name, response_type,
                [tc.get("name") for tc in _tc],
            )

            # --- Agent done: return to supervisor ---
            if response_type == "done" or decision.get("done"):
                await self._handle_agent_done(decision, agent_name)
                return

            # --- Text response: done ---
            if response_type == "text":
                await self._finalize_response(decision, agent_name=agent_name)
                return

            # --- Route (from supervisor or domain agent signaling wrong domain) ---
            if response_type == "route":
                route_to = decision.get("route_to")
                if route_to:
                    user_message = self._get_last_user_message(
                        decision.get("state", {})
                    )
                    await self._route_to_agent(
                        route_to, user_message, decision.get("state", {})
                    )
                return

            # --- Tool calls: classify and handle ---
            if response_type == "tool_calls":
                tool_calls = decision["tool_calls"]
                state = decision["state"]

                # Classify into read vs write
                read_calls = []
                write_calls = []
                for tc in tool_calls:
                    tool_name = tc["name"]
                    tool_args = tc.get("args", {})
                    if self.hitl_manager.needs_approval(tool_name, tool_args):
                        write_calls.append(tc)
                    else:
                        read_calls.append(tc)

                # --- Workflow tool interception ---
                # If a guided workflow is active and the agent called
                # the target tool, intercept it: harvest the args into
                # the workflow draft, run remaining deterministic steps
                # (AI content generation, etc.), and present HITL.
                if write_calls and getattr(settings, "USE_WORKFLOW_ENGINE", False):
                    from ai_agents.orchestrator.workflow_integration import (
                        get_active_workflow_draft,
                    )
                    session = await sync_to_async(
                        lambda: self.session_manager.session
                    )()
                    active_draft = await sync_to_async(
                        get_active_workflow_draft
                    )(session)
                    if active_draft:
                        for wc in write_calls:
                            intercepted = await self._handle_workflow_tool_intercept(
                                draft=active_draft,
                                tool_name=wc["name"],
                                tool_args=wc.get("args", {}),
                                tool_call_id=wc["id"],
                                agent_name=agent_name,
                                decision=decision,
                            )
                            if intercepted:
                                return

                # --- Handoff tool interception ---
                # If the LLM called a handoff_to_* tool, execute it and
                # trigger delegation BEFORE processing other tools.
                handoff_call = next(
                    (tc for tc in read_calls if is_handoff_tool(tc["name"])),
                    None,
                )
                if handoff_call:
                    result = await self._execute_tool(
                        handoff_call["name"], handoff_call["args"]
                    )
                    # --- Self-handoff guard ---
                    # If the agent tried to route to itself, reject the handoff
                    # and feed an instruction back via a ToolMessage so the LLM
                    # retries using its OWN domain tools instead of looping.
                    if (
                        isinstance(result, dict)
                        and result.get("_handoff")
                        and result.get("target_agent") == agent_name
                    ):
                        logger.warning(
                            "Self-handoff blocked: %s -> %s (LLM should use its own tools)",
                            agent_name,
                            result.get("target_agent"),
                        )
                        current_state = await self.load_state()
                        current_state.setdefault("messages", []).append(
                            ToolMessage(
                                content=(
                                    "Self-handoff rejected. You ARE the "
                                    f"'{agent_name}' agent. Do not call "
                                    "route_to_agent with your own name. "
                                    "Call your own domain tools directly to "
                                    "fulfill the user's request, or ask a "
                                    "clarifying question if you lack info."
                                ),
                                tool_call_id=handoff_call["id"],
                            )
                        )
                        # Remove handoff call so it isn't processed again
                        read_calls = [
                            tc for tc in read_calls if tc["id"] != handoff_call["id"]
                        ]
                        # Get a new decision from the agent with the corrective message
                        decision = await sync_to_async(
                            self.active_agent.get_llm_decision
                        )("", current_state) if self.active_agent else decision
                        continue

                    if isinstance(result, dict) and result.get("_handoff"):
                        target_agent = result["target_agent"]
                        handoff_reason = result.get("reason", "")
                        handoff_context = result.get("context", "")

                        # --- Idempotency guard ---
                        # If this exact handoff (parent -> target with the same
                        # reason) already completed in this turn, reject it and
                        # feed the result back to the LLM so it concludes or
                        # moves on instead of looping.
                        if self._was_handoff_completed(
                            agent_name, target_agent, handoff_reason
                        ):
                            logger.warning(
                                "Repeat handoff blocked: %s -> %s (reason already "
                                "completed this turn: %s...)",
                                agent_name,
                                target_agent,
                                handoff_reason[:80],
                            )
                            current_state = await self.load_state()
                            current_state.setdefault("messages", []).append(
                                ToolMessage(
                                    content=(
                                        f"Handoff rejected: this same sub-task "
                                        f"('{handoff_reason[:120]}') was ALREADY "
                                        f"delegated to '{target_agent}' and "
                                        f"completed in this turn. Do NOT call "
                                        f"route_to_agent again for the same "
                                        f"request. Either move on to a distinct "
                                        f"remaining sub-task, or finish with "
                                        f"[DONE:completed]."
                                    ),
                                    tool_call_id=handoff_call["id"],
                                )
                            )
                            read_calls = [
                                tc for tc in read_calls
                                if tc["id"] != handoff_call["id"]
                            ]
                            decision = await sync_to_async(
                                self.active_agent.get_llm_decision
                            )("", current_state) if self.active_agent else decision
                            continue
                        user_message_for_child = (
                            handoff_reason
                            + (f"\n{handoff_context}" if handoff_context else "")
                        ).strip()

                        current_state = await self.load_state()
                        metadata = await sync_to_async(
                            lambda: self.session_manager.session.metadata
                        )()
                        agent_context = (metadata or {}).get("agent_context", {})

                        # Parse delegation context and update focus
                        current_focus = agent_context.get("focus", {})
                        updated_focus = self._parse_delegation_context(
                            handoff_context, current_focus
                        )
                        if updated_focus != current_focus:
                            agent_context["focus"] = updated_focus
                            logger.info(
                                "Updated focus from delegation context: %s",
                                updated_focus,
                            )

                        current_depth = delegation_depth(agent_context)
                        if (
                            current_depth < MAX_DELEGATION_DEPTH
                            and self._reroute_depth < 5
                        ):
                            self._reroute_depth += 1
                            original_message = self._get_last_user_message(
                                current_state
                            )
                            agent_context = push_delegation(
                                agent_context,
                                parent_agent=agent_name,
                                original_user_message=original_message,
                                task_description=handoff_reason,
                            )
                            await sync_to_async(
                                self.session_manager.update_metadata
                            )(agent_context=agent_context)

                            # Send transitional message if the LLM included text
                            ai_message = decision.get("ai_message")
                            if ai_message and ai_message.content:
                                await self.callbacks.on_response(
                                    coerce_to_text(ai_message.content), agent_name
                                )

                            logger.info(
                                "Handoff tool: %s -> %s (reason: %s)",
                                agent_name,
                                target_agent,
                                handoff_reason[:80],
                            )
                            await self._route_to_agent(
                                target_agent,
                                user_message_for_child or original_message,
                                current_state,
                            )
                            return

                    # Handoff tool didn't produce valid result — remove from
                    # read_calls so it isn't double-executed, fall through
                    read_calls = [
                        tc for tc in read_calls if tc["id"] != handoff_call["id"]
                    ]

                # Auto-execute read-only tools
                read_results = []
                for tc in read_calls:
                    result = await self._execute_tool(tc["name"], tc["args"])
                    read_results.append(
                        ToolMessage(
                            content=json.dumps(result, default=str)
                            if isinstance(result, dict)
                            else str(result),
                            tool_call_id=tc["id"],
                        )
                    )
                    if tc["name"] == "remember_preference":
                        self._cached_user_context = None

                    # Capture email list results for consumer-side interactive rendering
                    if (
                        tc["name"] in _EMAIL_LIST_TOOLS
                        and isinstance(result, dict)
                        and result.get("emails")
                    ):
                        self._pending_email_list = self._build_email_list_interactive(
                            result, tc["name"]
                        )

                    # Capture an interactive card produced by present_interactive.
                    if (
                        isinstance(result, dict)
                        and result.get("_interactive_ui")
                    ):
                        self._pending_interactive = result["_interactive_ui"]

                    # Capture data-table-friendly tool results. Any failure in
                    # the builder falls back silently to the markdown reply.
                    if (
                        tc["name"] in _TABLE_TOOL_CONFIGS
                        and isinstance(result, dict)
                    ):
                        try:
                            table_payload = self._build_table_interactive(
                                result, tc["name"]
                            )
                            if table_payload:
                                self._pending_table = table_payload
                        except Exception as table_err:
                            logger.debug(
                                "Table interactive build skipped for %s: %s",
                                tc["name"],
                                table_err,
                            )

                # Extract and persist focus context updates from tool results
                if read_results:
                    await self._process_context_updates(read_results, agent_name)

                # If write tools exist: send approval forms and wait
                if write_calls:
                    await self._request_approvals(
                        write_calls=write_calls,
                        read_results=read_results,
                        decision=decision,
                        agent_name=agent_name,
                    )
                    return

                # Only read tools: feed results back to the active agent and loop
                if read_results:
                    decision = await sync_to_async(
                        self.active_agent.continue_with_tool_results
                    )(read_results, state)
                    continue

            # Unexpected response type
            logger.warning("Unexpected response_type: %s", response_type)
            await self.callbacks.on_status("complete")
            return

        # Max iterations reached
        logger.warning(
            "Max tool loop iterations (%d) reached", MAX_TOOL_LOOP_ITERATIONS
        )
        ai_message = decision.get("ai_message")
        if ai_message and ai_message.content:
            await self._finalize_response(decision, agent_name=agent_name)
        else:
            await self.callbacks.on_response(
                "I made several queries but couldn't complete the request. Could you try rephrasing?",
                agent_name,
            )
            await self.callbacks.on_status("complete")

    async def _handle_agent_done(self, decision: dict, agent_name: str):
        """
        Handle an agent signaling it's done.

        Three possible outcomes:
        1. Delegation: push parent onto stack, route to child agent
        2. Return-to-parent: pop stack, resume parent agent with updated context
        3. Normal done: reset to supervisor
        """
        done_data = decision.get("done_data", {})
        done_reason = decision.get("done_reason", "completed")

        logger.info("Agent '%s' done: %s", agent_name, done_reason)

        # For project creation: create the project in the database.
        # Both `project_creation` (staff) and `project_intake` (CLIENT-scoped
        # subclass that locks client_id to the caller) wrap the same inner
        # conversation graph and share the same completion contract.
        if (
            agent_name in ("project_creation", "project_intake")
            and done_reason == "conversation_complete"
        ):
            project_result = await self._create_project_from_conversation(decision)
            if project_result and "error" not in project_result:
                done_data["project_id"] = project_result["project_id"]
                done_data["project_code"] = project_result["project_code"]
                done_data["project_name"] = project_result.get("project_name", "")
                done_data["project_created"] = True
                done_reason = "project_created"
            else:
                # Save failed — surface the error to the user and mark the
                # conversation as incomplete so they know the project was NOT
                # created (previously this was silently dropped).
                error_msg = (
                    project_result.get("error")
                    if isinstance(project_result, dict)
                    else "Unknown error while saving project."
                )
                done_data["project_created"] = False
                done_data["project_save_error"] = error_msg
                done_reason = "project_save_failed"
                # Replace the agent's "all done!" message with the real error
                decision["ai_message"] = AIMessage(
                    content=(
                        f"⚠️ {error_msg}\n\n"
                        "I have all your project details — please let me know if "
                        "you'd like me to retry, or adjust any information."
                    )
                )
                logger.warning(
                    "Project creation failed for session %s: %s",
                    self.session_manager.session_id,
                    error_msg,
                )

        # Save done_data to agent_context, preserving focus AND delegation stack
        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        existing_context = metadata.get("agent_context", {}) if metadata else {}
        agent_context = done_data.copy()
        agent_context["last_agent"] = agent_name
        agent_context["done_reason"] = done_reason
        if "focus" in existing_context and "focus" not in agent_context:
            agent_context["focus"] = existing_context["focus"]
        # Preserve delegation stack across agent completions
        if "delegation_stack" in existing_context and "delegation_stack" not in agent_context:
            agent_context["delegation_stack"] = existing_context["delegation_stack"]

        # When project_creation/project_intake succeeds, publish the new
        # project into focus.project so the parent agent (e.g. order_management
        # waiting to create a sales order) sees it on resume via
        # _build_resume_message.
        if done_reason == "project_created" and done_data.get("project_id"):
            focus = agent_context.get("focus") or {}
            focus["project"] = {
                "id": done_data["project_id"],
                "code": done_data.get("project_code", ""),
                "name": done_data.get("project_name", ""),
                "updated_by": agent_name,
            }
            agent_context["focus"] = focus
        await sync_to_async(self.session_manager.update_metadata)(
            agent_context=agent_context,
        )

        # --- Delegation: agent explicitly requests another agent handle a sub-task ---
        if done_reason == "delegate" and is_delegation(decision):
            current_depth = delegation_depth(agent_context)
            if current_depth < MAX_DELEGATION_DEPTH and self._reroute_depth < 5:
                delegate_to, context = get_delegation_target(decision)
                self._reroute_depth += 1
                state = await self.load_state()
                user_message = context or self._get_last_user_message(state)

                if delegate_to and user_message and not self._cancelled:
                    # Push current agent onto stack so we can return after child completes
                    original_message = self._get_last_user_message(state)
                    agent_context = push_delegation(
                        agent_context,
                        parent_agent=agent_name,
                        original_user_message=original_message,
                        task_description=context or "",
                    )
                    await sync_to_async(self.session_manager.update_metadata)(
                        agent_context=agent_context,
                    )

                    logger.info(
                        "Delegation from '%s' to '%s' (stack depth=%d): %s...",
                        agent_name,
                        delegate_to,
                        delegation_depth(agent_context),
                        user_message[:80],
                    )

                    # Send the agent's transitional message (if any), then delegate
                    ai_message = decision.get("ai_message")
                    if ai_message and ai_message.content:
                        await self.callbacks.on_response(coerce_to_text(ai_message.content), agent_name)

                    await self._route_to_agent(delegate_to, user_message, state)
                    return

        # --- Auto-reroute: bulk task generation → task_generator agent ---
        if done_reason == "needs_bulk_generation" and self._reroute_depth < 2:
            self._reroute_depth += 1
            await sync_to_async(self.session_manager.update_current_agent)("supervisor")
            self.active_agent = None
            state = await self.load_state()
            user_message = self._get_last_user_message(state)
            if user_message and not self._cancelled:
                logger.info("Routing to task_generator for bulk task creation")
                await self._route_to_agent("task_generator", user_message, state)
                return

        # --- Return-to-parent: check delegation stack before resetting to supervisor ---
        if done_reason not in ("delegate",) and has_parent(agent_context):
            # A parent agent is waiting — pop and resume it
            parent_frame, agent_context = pop_delegation(agent_context)
            if parent_frame:
                await sync_to_async(self.session_manager.update_metadata)(
                    agent_context=agent_context,
                )

                parent_agent_name = parent_frame["agent_name"]
                original_message = parent_frame.get("original_user_message", "")

                logger.info(
                    "Returning to parent agent '%s' after '%s' completed (stack depth=%d)",
                    parent_agent_name,
                    agent_name,
                    delegation_depth(agent_context),
                )

                # Send the child agent's final message first
                ai_message = decision.get("ai_message")
                if ai_message and ai_message.content:
                    await self.callbacks.on_response(coerce_to_text(ai_message.content), agent_name)

                # Build a resume message for the parent that includes what happened
                resume_message = self._build_resume_message(
                    original_message=original_message,
                    child_agent=agent_name,
                    child_result=done_data,
                    focus=agent_context.get("focus", {}),
                    done_reason=done_reason,
                )

                # Mark this handoff as completed so the parent can't re-delegate
                # the same sub-task in a loop (idempotency guard).
                self._record_completed_handoff(
                    parent_agent_name, agent_name, parent_frame.get("task_description", "")
                )

                state = await self.load_state()
                await self._route_to_agent(parent_agent_name, resume_message, state)
                return

        # --- Auto-reroute on wrong_domain ---
        if done_reason == "wrong_domain" and self._reroute_depth < 2:
            self._reroute_depth += 1
            # Reset to supervisor for re-routing
            await sync_to_async(self.session_manager.update_current_agent)("supervisor")
            self.active_agent = None
            state = await self.load_state()
            user_message = self._get_last_user_message(state)

            if user_message and not self._cancelled:
                logger.debug(
                    "Auto-rerouting after wrong_domain (depth=%d): %s...",
                    self._reroute_depth,
                    user_message[:50],
                )
                await self.callbacks.on_status("routing")

                # Inject session focus into the message so supervisor can route
                # context-bound follow-ups like "give me details of the task"
                # when the active project/client is already known.
                focus = (existing_context or {}).get("focus", {}) or {}
                focus_hint = self._format_focus_hint(focus)
                routing_msg = (
                    f"{user_message}\n\n[active context: {focus_hint}]"
                    if focus_hint
                    else user_message
                )

                supervisor_decision = await sync_to_async(
                    self.supervisor.get_llm_decision
                )(routing_msg, state)

                if supervisor_decision["response_type"] == "route":
                    route_to = supervisor_decision["route_to"]
                    # Pass the enriched message so the next agent inherits focus
                    await self._route_to_agent(route_to, routing_msg, state)
                    return
                elif supervisor_decision["response_type"] == "text":
                    # Suppress: we don't want the user to see "I'll route you"
                    # AND the previous agent's "I can't help" text. Better to
                    # silently fall through to the default supervisor path with
                    # the original message and focus context.
                    logger.debug(
                        "[wrong_domain] supervisor returned text; finalizing with focus-enriched message"
                    )
                    await self._finalize_response(
                        supervisor_decision, agent_name="supervisor"
                    )
                    return

        # --- Normal done: no parent, no delegation, no reroute ---
        # Reset to supervisor
        await sync_to_async(self.session_manager.update_current_agent)("supervisor")
        self.active_agent = None

        await self._finalize_response(decision, agent_name=agent_name)

        # After project creation, send project_created event and upload prompt
        if done_reason == "project_created" and done_data.get("project_id"):
            await self.callbacks.on_project_created(
                {
                    "project_id": done_data["project_id"],
                    "project_code": done_data.get("project_code"),
                }
            )
            await self.callbacks.on_upload_prompt(
                {
                    "project_id": done_data["project_id"],
                    "content_type": "project.project",
                    "message": "Would you like to upload any reference files or images for this project?",
                }
            )

        # --- Bravo Brain hand-back (Phase 2 chaining) ---
        # If the brain delegated this flow as one step of a multi-step plan
        # (e.g. the proposal pipeline: quote → proposal), let it record the
        # result and advance to the next step instead of ending here. The
        # flow's own completion message + events have already been emitted
        # above; the brain takes over from the now-supervisor state.
        if getattr(settings, "BRAVO_BRAIN_ENABLED", False) and not self._cancelled:
            try:
                from ai_agents.brain.brain import BravoBrain

                brain = BravoBrain(self)
                if await brain.has_delegation_pause_for(agent_name):
                    st = await self.load_state()
                    await brain.resume_after_delegation(agent_name, done_data, st)
            except Exception as exc:
                logger.warning("[brain] delegation hand-back failed: %s", exc)

    @staticmethod
    def _handoff_key(parent: str, target: str, reason: str) -> tuple[str, str, str]:
        """Normalized idempotency key for a parent→child handoff."""
        normalized = " ".join((reason or "").lower().split())[:200]
        return (parent or "", target or "", normalized)

    def _record_completed_handoff(
        self, parent: str, target: str, reason: str
    ) -> None:
        self._recent_handoffs.add(self._handoff_key(parent, target, reason))

    def _was_handoff_completed(
        self, parent: str, target: str, reason: str
    ) -> bool:
        return self._handoff_key(parent, target, reason) in self._recent_handoffs

    def _build_resume_message(
        self,
        original_message: str,
        child_agent: str,
        child_result: dict,
        focus: dict,
        done_reason: str | None = None,
    ) -> str:
        """
        Build a context-rich message for the parent agent when resuming
        after a child delegation completes.

        Surfaces the child's outcome (success / duplicate / failure) so the
        parent doesn't re-delegate the same sub-task in a loop.
        """
        parts = []
        child_result = child_result or {}

        # Summarize what the child did
        parts.append(f"[SYSTEM: The {child_agent} agent just completed a sub-task.]")

        # --- Outcome signal: critical so parent doesn't re-delegate -------
        outcome_lines: list[str] = []
        if done_reason == "duplicate_order_detected" or child_result.get("is_duplicate"):
            existing_id = (
                child_result.get("existing_order_id")
                or child_result.get("order_id")
                or "unknown"
            )
            outcome_lines.append(
                f"⚠️ DUPLICATE DETECTED: Order #{existing_id} already exists for this "
                "request. DO NOT call route_to_agent for order_management again with "
                "the same items. Treat this sub-task as DONE."
            )
        elif done_reason == "order_created" and child_result.get("order_id"):
            outcome_lines.append(
                f"✅ Order #{child_result['order_id']} was created successfully. "
                "DO NOT re-create the same order. Move on to the next distinct "
                "sub-task or complete."
            )
        elif done_reason == "project_created" and child_result.get("project_id"):
            outcome_lines.append(
                f"✅ Project (ID: {child_result['project_id']}) was created "
                "successfully. Do not re-create it."
            )
        elif done_reason and done_reason not in ("conversation_complete",):
            outcome_lines.append(f"Child agent completed with: {done_reason}")

        if outcome_lines:
            parts.extend(outcome_lines)

        # Include focus context so parent knows what was created/found
        if focus.get("client"):
            c = focus["client"]
            parts.append(
                f"Client available: {c.get('name', '')} (ID: {c.get('id', '')})"
            )
        if focus.get("project"):
            p = focus["project"]
            parts.append(
                f"Project available: {p.get('name', p.get('code', ''))} (ID: {p.get('id', '')})"
            )
        if focus.get("order"):
            o = focus["order"]
            parts.append(
                f"Order available: {o.get('code', '')} (ID: {o.get('id', '')})"
            )

        # Include the original user intent
        if original_message:
            parts.append(f"Original request: {original_message}")
            parts.append(
                "Please continue with the original request using the context above. "
                "If a sub-task already completed (see outcome above), skip it and "
                "either move on to a distinct remaining sub-task or conclude with "
                "[DONE:completed]. Do NOT re-issue the same route_to_agent call."
            )

        return "\n".join(parts)

    async def _create_project_from_conversation(self, decision: dict) -> dict | None:
        """Create a project in the database from the completed conversation.

        Returns dict with project_id/project_code on success, or dict with
        "error" key on failure (so the caller can surface the failure to the
        user instead of silently dropping it).
        """
        try:
            await self.callbacks.on_status("creating_project")

            # Get the LLM from the active agent
            llm = None
            if self.active_agent and hasattr(self.active_agent, "_inner"):
                llm = self.active_agent._inner.llm
            elif self.active_agent and hasattr(self.active_agent, "llm"):
                llm = self.active_agent.llm

            if not llm:
                from ai_agents.agents.base import get_llm

                llm = get_llm(
                    fast=False,
                    temperature=0.1,
                    max_tokens=4000,
                )

            state = decision.get("state", {})
            messages = state.get("messages", [])

            if not messages:
                loaded_state = await self.load_state()
                messages = loaded_state.get("messages", [])

            if not messages:
                logger.warning("No messages found for project creation")
                return {"error": "No conversation messages found to extract project data from."}

            # Resolve client_id from focus context (set by parent agent before
            # delegation, e.g. order_management setting focus.client.id). The
            # service will fall back to extracting from conversation if this
            # is None.
            client_id = None
            try:
                metadata = await sync_to_async(
                    lambda: self.session_manager.session.metadata
                )()
                focus = (metadata or {}).get("agent_context", {}).get("focus", {})
                client_focus = focus.get("client") or {}
                client_id = client_focus.get("id")
                if client_id:
                    logger.info(
                        "Project creation using client_id=%s from focus context",
                        client_id,
                    )
            except Exception as focus_err:
                logger.warning(
                    "Could not read focus.client.id from metadata: %s", focus_err
                )

            # CLIENT-role users: lock client_id to the acting user. They can
            # only create projects for themselves — overrides anything the LLM
            # extracted or anything in focus context.
            from user.constants import UserRoleChoices

            if (
                self.user is not None
                and getattr(self.user, "role", None) == UserRoleChoices.CLIENT
            ):
                client_id = self.user.id

            from ai_agents.services.project_creator import ProjectCreationService

            service = ProjectCreationService(llm)
            result = await sync_to_async(service.create_from_conversation)(
                messages=messages,
                user=self.user,
                client_id=client_id,
            )

            logger.info(
                "Project created: %s (ID: %s)",
                result["project_code"],
                result["project_id"],
            )
            return result

        except Exception as e:
            logger.error("Error creating project: %s", e, exc_info=True)
            err_msg = (
                f"I gathered all the project details, but saving the project "
                f"to the database failed: {type(e).__name__}: {str(e)}"
            )
            await self.callbacks.on_error(err_msg)
            return {"error": err_msg}

    # -------------------------------------------------------------------------
    # Tool Execution
    # -------------------------------------------------------------------------

    async def _execute_tool(self, name: str, args: dict):
        """Execute a tool by name via the active agent's tool registry, with shared fallback."""
        tool = None
        if self.active_agent:
            tool = self.active_agent.get_tool_by_name(name)

        # Fallback: check shared tool registry for cross-domain read tools.
        # CLIENT users are restricted to their agent's curated tool list —
        # shared-registry fallback is internal-staff only.
        if not tool and not is_client(self.user):
            from ai_agents.tools.shared_registry import get_shared_tool

            tool = get_shared_tool(name)
            if tool:
                logger.debug("Using shared tool '%s' (not on active agent)", name)

        if not tool:
            return {"error": f"Tool '{name}' not found"}

        if name in USER_CONTEXT_TOOLS and self.user:
            args = {**args, "user_id": self.user.id}
        elif (
            name in USER_DEFAULT_TOOLS
            and self.user
            and not args.get("user_id")
            and not _is_badge_manager(self.user)
        ):
            # Scope badge reads to the current user by default for regular
            # employees ("show me my badges" UX). Managers/owners get the
            # full view by default (matches BadgeViewSet.get_queryset) so
            # questions like "all task badges" return everyone's. The LLM
            # can still override by explicitly passing a user_id.
            args = {**args, "user_id": self.user.id}

        # Loop guard: if the agent has already failed this exact call
        # FAILED_TOOL_CALL_THRESHOLD times in this turn, short-circuit
        # instead of letting it retry yet again. Protects against the
        # "same HITL approval every time" failure mode.
        call_sig = self._tool_call_signature(name, args)
        prior_failures = self._failed_tool_calls.get(call_sig, 0)
        if prior_failures >= FAILED_TOOL_CALL_THRESHOLD:
            logger.warning(
                "Tool-loop guard tripped for '%s' (%d prior failures)",
                name, prior_failures,
            )
            return {
                "error": (
                    f"Tool '{name}' has failed {prior_failures} times with the "
                    f"same arguments in this turn. Stop retrying this call. "
                    f"Ask the user for guidance or call a different tool."
                ),
                "_loop_guard_tripped": True,
                "tool_name": name,
            }

        # Bind the acting user into the tool context so client-safe tools
        # can call scope_queryset_for_user() without threading `user` through
        # every signature. Token is reset in `finally` to leave no trace.
        scope_token = set_acting_user(self.user)
        try:
            result = await asyncio.wait_for(
                sync_to_async(tool._run)(**args),
                timeout=TOOL_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.error("Tool '%s' timed out after %ds", name, TOOL_TIMEOUT_SECONDS)
            result = {"error": f"Tool '{name}' timed out"}
        except Exception as e:
            result = {"error": str(e)}
        finally:
            reset_acting_user(scope_token)

        # Track failures for the loop guard. Any dict result with an
        # "error" key or explicit {"success": False} counts as a failure.
        if self._tool_result_is_failure(result):
            self._failed_tool_calls[call_sig] = prior_failures + 1
        else:
            # Successful call clears the counter so a later unrelated
            # failure can legitimately retry once.
            self._failed_tool_calls.pop(call_sig, None)

        return result

    @staticmethod
    def _tool_call_signature(name: str, args: dict) -> tuple[str, str]:
        """Stable (tool_name, args_hash) key for loop-guard tracking."""
        try:
            args_json = json.dumps(args, sort_keys=True, default=str)
        except Exception:
            args_json = repr(sorted(args.items())) if isinstance(args, dict) else repr(args)
        return (name, args_json)

    @staticmethod
    def _tool_result_is_failure(result) -> bool:
        if not isinstance(result, dict):
            return False
        if "error" in result and result["error"]:
            return True
        if result.get("success") is False:
            return True
        return False

    # -------------------------------------------------------------------------
    # HITL Approval
    # -------------------------------------------------------------------------

    async def _request_approvals(
        self,
        write_calls: list[dict],
        read_results: list[ToolMessage],
        decision: dict,
        agent_name: str = "supervisor",
    ):
        """Create DB-backed pending approvals and send editable forms to frontend."""
        session = await sync_to_async(lambda: self.session_manager.session)()
        # Focus context lets the HITL manager validate session-scoped
        # entities (e.g. task_planner draft must belong to this session +
        # current focused project, otherwise the LLM hallucinated a stale id).
        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        focus = ((metadata or {}).get("agent_context") or {}).get("focus") or {}

        serialized_read_results = []
        for rm in read_results:
            serialized_read_results.append(
                {
                    "content": rm.content,
                    "tool_call_id": rm.tool_call_id,
                }
            )

        pending_ids = []
        approval_payloads = []

        for tc in write_calls:
            tool_name = tc["name"]
            tool_args = tc["args"]
            tool_call_id = tc["id"]

            operation = await sync_to_async(self.hitl_manager.create_pending_db)(
                session=session,
                tool_name=tool_name,
                tool_args=tool_args,
                tool_call_id=tool_call_id,
                agent_name=agent_name,
                focus=focus,
            )
            pending_ids.append(operation.id)

            editable_fields, read_only_fields = await sync_to_async(
                self.hitl_manager.generate_editable_fields
            )(tool_name, tool_args, session=session, focus=focus)
            summary = self.hitl_manager.generate_summary(tool_name, tool_args)

            approval_payloads.append(
                {
                    "approval_id": str(operation.id),
                    "tool_name": tool_name,
                    "tool_call_id": tool_call_id,
                    "summary": summary,
                    "editable_fields": editable_fields,
                    "read_only_fields": read_only_fields,
                    "agent": agent_name,
                }
            )

        # Serialize the AIMessage's tool_calls for resumption
        ai_message = decision.get("ai_message")
        serialized_ai_tool_calls = []
        if ai_message and hasattr(ai_message, "tool_calls") and ai_message.tool_calls:
            for tc in ai_message.tool_calls:
                serialized_ai_tool_calls.append(
                    {
                        "name": tc["name"],
                        "args": tc["args"],
                        "id": tc["id"],
                    }
                )

        # Save _pending_context BEFORE firing on_approval_request callbacks so that
        # any synchronous auto-approval (e.g. in tests) that calls process_approval
        # immediately finds the correct agent_name and tool context.
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={
                "read_results": serialized_read_results,
                "pending_ids": pending_ids,
                "has_pending_tools": True,
                "agent_name": agent_name,
                "ai_tool_calls": serialized_ai_tool_calls,
                "ai_content": coerce_to_text(ai_message.content) if ai_message else "",
            }
        )

        for payload in approval_payloads:
            await self.callbacks.on_approval_request(payload)

        await self.callbacks.on_status("awaiting_approval")

    async def _resume_after_approval(self, new_tool_result: ToolMessage):
        """Check if all approvals are resolved. If so, resume the tool loop."""
        remaining = await sync_to_async(self.session_manager.get_pending_approvals)()
        if remaining:
            # Send feedback so user knows their approval was processed
            count = len(remaining)
            await self.callbacks.on_response(
                f"Approved! {count} more approval{'s' if count > 1 else ''} remaining.",
                "system",
            )
            await self.callbacks.on_status("awaiting_approval")
            return

        self._processing = True
        try:
            await self.callbacks.on_status("thinking")

            session = await sync_to_async(lambda: self.session_manager.session)()
            metadata = await sync_to_async(lambda: session.metadata)()
            pending_context = metadata.get("_pending_context", {})

            agent_name = pending_context.get("agent_name", "supervisor")

            if agent_name != "supervisor" and agent_name in AGENT_REGISTRY:
                self.active_agent = await sync_to_async(self.supervisor.get_agent)(
                    agent_name
                )
            else:
                self.active_agent = None

            # Rebuild read results
            all_tool_results = []
            for sr in pending_context.get("read_results", []):
                all_tool_results.append(
                    ToolMessage(
                        content=sr["content"],
                        tool_call_id=sr["tool_call_id"],
                    )
                )

            # Collect results from resolved operations
            resolved_ops = await sync_to_async(list)(
                BusinessOperation.objects.filter(
                    session=session,
                    operation_type=BusinessOperation.OperationType.APPROVAL_REQUEST,
                    approval_status__in=[
                        BusinessOperation.ApprovalStatus.APPROVED,
                        BusinessOperation.ApprovalStatus.REJECTED,
                    ],
                    id__in=pending_context.get("pending_ids", []),
                )
            )

            for op in resolved_ops:
                tool_input = dict(op.tool_input)
                tool_call_id = tool_input.pop("_tool_call_id", "")

                if op.approval_status == BusinessOperation.ApprovalStatus.APPROVED:
                    content = json.dumps(op.tool_output) if op.tool_output else "{}"
                else:
                    content = json.dumps({"rejected": True, "reason": op.error_message})

                # Carry the tool name so agents can detect flow completion by
                # tool (see ai_agents/agents/flow_completion.py).
                all_tool_results.append(
                    ToolMessage(
                        content=content,
                        tool_call_id=tool_call_id,
                        name=op.tool_name,
                    )
                )

            if all_tool_results:
                await self._process_context_updates(all_tool_results, agent_name)

            # Clear pending context
            await sync_to_async(self.session_manager.update_metadata)(
                _pending_context={},
            )

            state = await self.load_state()

            # Reconstruct the AIMessage with tool_calls from pending context
            ai_tool_calls = pending_context.get("ai_tool_calls", [])
            ai_content = pending_context.get("ai_content", "")
            if ai_tool_calls:
                reconstructed_ai_msg = AIMessage(
                    content=ai_content,
                    tool_calls=ai_tool_calls,
                )
                state["messages"].append(reconstructed_ai_msg)

            if self.active_agent:
                decision = await sync_to_async(
                    self.active_agent.continue_with_tool_results
                )(all_tool_results, state)
                await self._tool_loop(decision, agent_name)
            else:
                await self.callbacks.on_response(
                    "Operation completed. How can I help you next?",
                    "supervisor",
                )
                await self.callbacks.on_status("complete")

        except Exception as e:
            logger.error("Error resuming after approval: %s", e, exc_info=True)
            error_msg = str(e)
            if "429" in error_msg or "insufficient_quota" in error_msg or "rate_limit" in error_msg.lower():
                error_msg = "Bravo's AI service is temporarily unavailable due to rate limits. Please try again in a moment."
            else:
                error_msg = "Something went wrong while processing the approved action. Please try again."
            await self.callbacks.on_error(error_msg)
            await self.callbacks.on_status("error")
        finally:
            self._processing = False

    # -------------------------------------------------------------------------
    # Context & State
    # -------------------------------------------------------------------------

    async def _process_context_updates(
        self, tool_results: list[ToolMessage], agent_name: str
    ):
        """Scan tool results for _context_update keys and persist to focus."""
        from ai_agents.context.focus import merge_context_update

        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        agent_context = (metadata or {}).get("agent_context", {})
        current_focus = agent_context.get("focus", {})
        any_update = False

        for result in tool_results:
            try:
                content = result.content
                if isinstance(content, str):
                    data = json.loads(content)
                elif isinstance(content, dict):
                    data = content
                else:
                    continue

                update = data.get("_context_update") if isinstance(data, dict) else None
                if update and isinstance(update, dict):
                    current_focus = merge_context_update(
                        current_focus, update, updated_by=agent_name
                    )
                    any_update = True
            except (json.JSONDecodeError, AttributeError):
                continue

        if any_update:
            agent_context["focus"] = current_focus
            await sync_to_async(self.session_manager.update_metadata)(
                agent_context=agent_context,
            )
            # Persist confirmed entities to user-level last_active (no HITL needed)
            if self.user:
                await self._persist_last_active(current_focus)

    async def _persist_last_active(self, focus: dict) -> None:
        """Persist confirmed (non-seeded) focus entities to UserContext.last_active."""
        from ai_agents.services.user_context_service import UserContextService

        try:
            service = UserContextService(self.user.id)
            for entity_type, data in focus.items():
                if not isinstance(data, dict):
                    continue
                if data.get("seeded"):
                    continue  # Skip entries that were seeded but never confirmed
                await sync_to_async(service.update_last_active)(entity_type, data)
        except Exception as e:
            logger.warning("Failed to persist last_active context: %s", e)

    async def load_state(self) -> dict:
        """Load state from database."""
        state = await sync_to_async(self.session_manager.load_state)(self.user)

        session = await sync_to_async(lambda: self.session_manager.session)()
        if session:
            metadata = await sync_to_async(
                lambda: self.session_manager.session.metadata
            )()
            if metadata and "agent_context" in metadata:
                state["agent_context"] = metadata["agent_context"]

        if self._cached_user_context is None and self.user:
            from ai_agents.services.user_context_service import UserContextService

            context_service = UserContextService(self.user.id)
            self._cached_user_context = await sync_to_async(
                context_service.get_context_for_ai
            )()

            # Seed session focus with last-active entities for cross-session continuity
            last_active = await sync_to_async(context_service.get_last_active)()
            if last_active:
                from ai_agents.context.focus import seed_focus_from_last_active

                agent_context = state.setdefault("agent_context", {})
                current_focus = agent_context.get("focus", {})
                seeded_focus = seed_focus_from_last_active(current_focus, last_active)
                if seeded_focus != current_focus:
                    agent_context["focus"] = seeded_focus

        state["user_context"] = self._cached_user_context or []
        return state

    # -------------------------------------------------------------------------
    # Response Finalization
    # -------------------------------------------------------------------------

    def _build_context_summary(self) -> str:
        """
        Terse one-line summary of what Bravo currently has in focus, used by
        the circuit-breaker's specific-gap replacement. Degrades gracefully
        if metadata isn't loadable.
        """
        try:
            meta = self.session_manager.session.metadata or {}
            focus = (meta.get("agent_context") or {}).get("focus") or {}
        except Exception:
            return "the message you just sent"

        bits: list[str] = []
        proj = focus.get("project") or {}
        if proj.get("id"):
            label = proj.get("name") or proj.get("code") or proj["id"]
            bits.append(f"project {label}")
        client = focus.get("client") or {}
        if client.get("id"):
            bits.append(f"client {client.get('name') or client['id']}")
        task = focus.get("task") or {}
        if task.get("id"):
            bits.append(f"task {task['id']}")
        return ", ".join(bits) if bits else "the message you just sent"

    async def _finalize_response(self, decision: dict, agent_name: str = "supervisor"):
        """Save assistant text response and send to user."""
        from ai_agents.orchestrator.response_guards import (
            circuit_breaker_replacement,
            fallback_hash,
            find_matching_tool,
            is_fallback_response,
            tool_guard_replacement,
        )

        ai_message = decision["ai_message"]
        content = coerce_to_text(ai_message.content if hasattr(ai_message, "content") else "")

        # Strip internal control markers that some agents embed for the
        # orchestrator (e.g. the project-creation readiness signal). The
        # dedicated chatbot consumer stripped these, but the brain/orchestrator
        # path did not — so they leaked to users. Sanitize centrally here.
        content = _strip_internal_markers(content)

        if not content:
            content = "I'm not sure how to respond to that."

        # D.5 — Tool-inventory guard. If the draft claims no-access but a bound
        # tool matches, replace with a corrected line instead of letting the
        # user see a misleading refusal. (Full LLM retry is a follow-up.)
        active_tools = self.active_agent.tools if self.active_agent and hasattr(self.active_agent, "tools") else []
        matching_tool = find_matching_tool(content, active_tools)
        if matching_tool:
            logger.warning(
                "[tool_guard] agent '%s' claimed no access but has tool '%s' — replacing draft",
                agent_name,
                matching_tool.name,
            )
            content = tool_guard_replacement(matching_tool)

        # D.4 — Circuit-breaker. If same fallback hash fires twice in a row,
        # replace the second with a specific gap-analysis template.
        replacement = circuit_breaker_replacement(
            self._last_fallback_hash,
            content,
            context_summary=self._build_context_summary(),
        )
        if replacement:
            content = replacement
            self._last_fallback_hash = None  # reset after replacement
        elif is_fallback_response(content):
            self._last_fallback_hash = fallback_hash(content)
        else:
            # Non-fallback response — clear the hash so next fallback starts fresh.
            self._last_fallback_hash = None

        # Proactive badge nudge — append "by the way, N open items on this
        # <project>" when the turn is naturally wrapping up. Skipped on
        # interactive payloads (email list, data table, JSON forms) since
        # those already have their own next-step UX. Any failure is
        # swallowed — nudges are additive, never break the primary reply.
        has_pending_interactive = bool(
            self._pending_email_list or self._pending_table
        ) or "```json" in content
        try:
            from ai_agents.services.badge_suggestions import (
                build_nudge,
                record_nudge,
                should_attempt_nudge,
            )

            if should_attempt_nudge(
                content, has_pending_interactive=has_pending_interactive
            ):
                metadata = await sync_to_async(
                    lambda: self.session_manager.session.metadata
                )()
                agent_context = (metadata or {}).get("agent_context", {}) or {}
                focus = agent_context.get("focus") or {}

                nudge = await sync_to_async(build_nudge)(
                    self.user, focus, agent_context
                )
                if nudge:
                    content = f"{content}\n{nudge.text}"
                    updated_context = record_nudge(agent_context, nudge)
                    await sync_to_async(self.session_manager.update_metadata)(
                        agent_context=updated_context,
                    )
                    logger.info(
                        "[badge_nudge] appended %d badge(s) on %s",
                        len(nudge.badge_ids),
                        nudge.focus_key,
                    )
        except Exception as nudge_exc:
            logger.debug("badge nudge skipped: %s", nudge_exc)

        # Vendor / cost / SKU redaction for CLIENT users (defense in depth,
        # even though every agent prompt says not to mention these). No-op
        # for non-CLIENT callers. Run via sync_to_async so the internal ORM
        # vendor lookup doesn't raise SynchronousOnlyOperation from this
        # async context.
        content = await sync_to_async(redact_for_client)(content, self.user)

        # Parse the BravoReply envelope BEFORE save/emit so the JSON fence
        # is stripped from history and from every downstream interactive
        # path (email list, data table, choice/form). The chip frame is
        # emitted last, after whichever legacy frame fires for this turn.
        bravo_reply: BravoReply | None = None
        cleaned_envelope, parsed_reply = parse_bravo_reply(content)
        if parsed_reply is not None:
            bravo_reply = parsed_reply
            content = cleaned_envelope or parsed_reply.text

        # CLIENT acceptance: chips on every turn. If the model omitted the
        # fence (or emitted zero chips), inject persona/default chips so the
        # portal never ends on a dead-end blank input.
        if (
            self.user is not None
            and getattr(self.user, "role", None) == UserRoleChoices.CLIENT
            and (bravo_reply is None or not bravo_reply.chips)
        ):
            fallback = await sync_to_async(self._client_chip_fallback)(content)
            if bravo_reply is not None:
                # Keep any quick_actions / escape_chip the model produced.
                bravo_reply = BravoReply(
                    text=content or bravo_reply.text,
                    chips=fallback.chips,
                    quick_actions=bravo_reply.quick_actions,
                    escape_chip=bravo_reply.escape_chip,
                )
            else:
                bravo_reply = fallback

        # Write back so downstream save/history sees the guarded content
        # (now also fence-stripped).
        if hasattr(ai_message, "content"):
            try:
                ai_message.content = content
            except Exception:
                pass  # some AIMessage subclasses may be frozen; guards still work via `content` var

        # Persist the structured envelope (chips / quick_actions) into message
        # metadata so it survives a reload — loadMessages() on the frontend
        # reads metadata.chips / metadata.quick_actions to re-render them.
        # Without this the chips emit over the socket but vanish on refresh.
        save_metadata: dict = {}
        if bravo_reply is not None:
            try:
                frame_payload = serialize_for_frame(bravo_reply)
                if frame_payload.get("chips"):
                    save_metadata["chips"] = frame_payload["chips"]
                if frame_payload.get("quick_actions"):
                    save_metadata["quick_actions"] = frame_payload["quick_actions"]
            except Exception as meta_exc:
                logger.debug("chip metadata build failed: %s", meta_exc)

        await sync_to_async(self.session_manager.save_message)(
            role="assistant",
            content=content,
            agent_name=agent_name,
            metadata=save_metadata or None,
        )

        async def _emit_chips_if_any() -> None:
            """Emit `agent_reply_v2` after whichever legacy frame fired."""
            if bravo_reply is None or self.callbacks.on_agent_reply is None:
                return
            try:
                await self.callbacks.on_agent_reply(
                    serialize_for_frame(bravo_reply), agent_name
                )
            except Exception as reply_exc:
                logger.warning("on_agent_reply emit failed: %s", reply_exc)

        # Consumer-side email list rendering
        if self._pending_email_list:
            interactive_data = self._pending_email_list
            self._pending_email_list = None
            first_line = content.split("\n")[0].strip() if content else ""
            if (
                first_line
                and len(first_line) < 200
                and not any(c in first_line for c in ["**Subject:**", "1.", "- "])
            ):
                interactive_data["text_before"] = first_line
            await self.callbacks.on_interactive(interactive_data)
            await _emit_chips_if_any()
            await self.callbacks.on_status("complete")
            return

        # Interactive card produced by the present_interactive tool. Emit it
        # directly (no text-parsing) with the agent's prose as the lead-in.
        if self._pending_interactive:
            interactive_payload = self._pending_interactive
            self._pending_interactive = None
            if content:
                interactive_payload["text_before"] = content
            await self.callbacks.on_interactive(interactive_payload)
            await _emit_chips_if_any()
            await self.callbacks.on_status("complete")
            return

        # Consumer-side data-table rendering (additive; wrapped so any failure
        # falls back to the legacy markdown response below).
        if self._pending_table:
            table_payload = self._pending_table
            self._pending_table = None
            try:
                first_line = content.split("\n")[0].strip() if content else ""
                if first_line and len(first_line) < 200 and "|" not in first_line:
                    table_payload["text_before"] = first_line
                await self.callbacks.on_interactive(table_payload)
                await _emit_chips_if_any()
                await self.callbacks.on_status("complete")
                return
            except Exception as emit_err:
                logger.warning(
                    "Data-table interactive emit failed; falling back to text: %s",
                    emit_err,
                )
                # Fall through to regular on_response below.

        # Parse for interactive UI elements
        cleaned_text, interactive_data = self._parse_interactive_message(content)

        if interactive_data:
            if cleaned_text:
                interactive_data["text_before"] = cleaned_text
            await self.callbacks.on_interactive(interactive_data)
        else:
            await self.callbacks.on_response(content, agent_name)

        await _emit_chips_if_any()
        await self.callbacks.on_status("complete")

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _get_last_user_message(self, state: dict) -> str:
        """Extract last user message from state."""
        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, HumanMessage):
                return msg.content
        return ""

    async def _route_via_llm_router(
        self, user_message: str, state: dict, current_agent_name: str
    ) -> bool:
        """Unified LLM router path. Returns True if handled, False to fall through.

        Always calls the LLM router (with caching). The router sees the active
        agent as context and decides to stay or switch — no deterministic
        stickiness that would trap the user with a stale agent.
        """
        from ai_agents.orchestrator.llm_router import LLMRouter

        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        agent_context = (metadata or {}).get("agent_context", {}) if metadata else {}
        focus = agent_context.get("focus", {}) or {}
        last_agent = agent_context.get("last_agent")

        if not getattr(self, "_router", None):
            self._router = LLMRouter()

        decision = await sync_to_async(self._router.route)(
            user_message,
            agent_registry=get_registry_for_user(self.user),
            focus=focus,
            active_agent=current_agent_name,
            last_completed_agent=last_agent,
            history=state.get("messages", []),
        )

        # If the router extracted entities (project codes, client names, etc.)
        # merge them into focus so the domain agent can skip redundant lookups.
        if decision.action == "route" and decision.extracted:
            updated_focus = self._merge_extracted_into_focus(
                decision.extracted, focus, agent_context
            )
            if updated_focus != focus:
                agent_context["focus"] = updated_focus
                await sync_to_async(self.session_manager.update_metadata)(
                    agent_context=agent_context
                )
                state = dict(state)
                state["agent_context"] = agent_context

        if decision.action == "answer":
            # Guard: if a multi-turn creator workflow is active, the user is
            # almost always asking for help WITHIN that flow ("suggest a
            # name", "I'm not sure", "give me ideas"). The router sometimes
            # mis-classifies these as clarifications and would dump a generic
            # "could you tell me more" — which boots the user out of intake.
            # Override: keep continuity by routing to the active agent so it
            # can answer with its full conversation context.
            _CREATOR_AGENTS = {
                "project_intake",
                "project_creation",
                "order_management",
                "opportunity_management",
                "client_team_onboarding",
            }
            if current_agent_name in _CREATOR_AGENTS:
                logger.info(
                    "[router] action=answer overridden — keeping active "
                    "creator agent '%s' for continuity",
                    current_agent_name,
                )
                await self._route_to_agent(current_agent_name, user_message, state)
                return True

            # When router chooses to answer directly, reset active agent so
            # the next turn starts fresh (no sticky state trapping the user).
            if current_agent_name and current_agent_name != "supervisor":
                await sync_to_async(self.session_manager.update_current_agent)("supervisor")
                self.active_agent = None
            await self.callbacks.on_response(
                decision.answer or "How can I help?", agent="supervisor"
            )
            await self.callbacks.on_status("complete")
            return True

        if decision.action == "plan":
            if getattr(settings, "BRAVO_USE_PLANNER", False):
                from ai_agents.orchestrator.engine_planner import maybe_run_planner
                if await maybe_run_planner(self, user_message, state):
                    return True
            logger.debug("[router] action=plan but planner unavailable — falling through")
            return False

        if decision.action == "route" and decision.target:
            # Router may choose the same agent (sticky) or a different one —
            # _route_to_agent handles both paths identically.
            await self._route_to_agent(decision.target, user_message, state)
            return True

        return False

    @staticmethod
    def _format_focus_hint(focus: dict) -> str:
        """Render session focus into a compact hint string for routing prompts."""
        if not focus:
            return ""
        bits = []
        proj = focus.get("project") or {}
        if proj.get("id"):
            label = proj.get("name") or proj.get("code") or proj.get("id")
            bits.append(f"project={label} (id={proj['id']})")
        client = focus.get("client") or {}
        if client.get("id"):
            label = client.get("name") or client.get("id")
            bits.append(f"client={label} (id={client['id']})")
        task = focus.get("task") or {}
        if task.get("id"):
            bits.append(f"task=id={task['id']}")
        return ", ".join(bits)

    @staticmethod
    def _parse_interactive_message(content: str) -> tuple[str, dict | None]:
        """Parse agent response for interactive UI structures."""
        import re

        from ai_agents.schemas.interactive_messages import (
            RECOGNISED_TYPES,
            validate_interactive,
        )

        # The closing ``` is OPTIONAL — agents (esp. the creation wizard) often
        # emit the opening ```json fence + payload but drop the closing fence,
        # which used to leak the raw JSON into the chat. Match the body up to a
        # closing fence OR end-of-string.
        json_block_pattern = r"```json[ \t]*\n(.*?)(?:\n[ \t]*```|\s*\Z)"

        def _finalize(text: str, interactive: dict | None) -> tuple[str, dict | None]:
            text = re.sub(
                r"\n*\s*(Please select.*?[!.]|Which.*?would you like.*?[!.])\s*$",
                "",
                text,
                flags=re.IGNORECASE,
            )
            return text.strip(), interactive

        # Scan ALL json blocks (not just the first) and use the first one that
        # is a recognised, valid interactive payload. A non-interactive code
        # sample earlier in the message no longer hides a real choice block.
        # Blocks that LOOK interactive (recognised `type`) but fail validation
        # are stripped anyway so malformed JSON never leaks to the user.
        stale_blocks: list[str] = []
        for match in re.finditer(json_block_pattern, content, re.DOTALL):
            block = match.group(0)
            try:
                parsed = _loads_lenient(match.group(1))
            except Exception as e:
                logger.debug("Failed to parse interactive message JSON: %s", e)
                continue

            if not isinstance(parsed, dict) or parsed.get("type") not in RECOGNISED_TYPES:
                continue  # plain code sample — leave it for markdown rendering

            interactive_data = validate_interactive(parsed)
            if interactive_data is None:
                # Recognised interactive type but malformed — strip it so the
                # user never sees raw broken JSON, and keep looking.
                logger.warning(
                    "[interactive] dropping malformed '%s' payload",
                    parsed.get("type"),
                )
                stale_blocks.append(block)
                continue

            cleaned_content = content.replace(block, "", 1)
            for stale in stale_blocks:
                cleaned_content = cleaned_content.replace(stale, "", 1)
            return _finalize(cleaned_content, interactive_data)

        # No valid interactive block — but strip any malformed interactive
        # blocks we found so their raw JSON doesn't reach the user.
        if stale_blocks:
            cleaned_content = content
            for stale in stale_blocks:
                cleaned_content = cleaned_content.replace(stale, "", 1)
            return _finalize(cleaned_content, None)

        return content, None

    @staticmethod
    def _build_email_list_interactive(tool_result: dict, tool_name: str) -> dict:
        """Build an email_list interactive payload from a raw tool result dict."""
        emails = tool_result.get("emails", [])
        total = tool_result.get("total", len(emails))
        title = tool_result.get("title") or _EMAIL_TOOL_TITLES.get(tool_name, "Emails")

        return {
            "type": "email_list",
            "title": title,
            "total": total,
            "showing": len(emails),
            "emails": emails,
        }

    @staticmethod
    def _build_table_interactive(
        tool_result: dict, tool_name: str
    ) -> dict | None:
        """
        Build a data_table interactive payload from a tool result dict.

        Returns None (instead of raising) when the result shape doesn't match
        what the config expects, so the caller falls back to markdown.
        """
        config = _TABLE_TOOL_CONFIGS.get(tool_name)
        if not config:
            return None

        rows_raw = tool_result.get(config["rows_key"])
        if not isinstance(rows_raw, list):
            return None

        # Normalize rows: each row must be a dict and carry an `id` for
        # row_action {id} substitution. Skip rows that aren't dicts.
        rows: list[dict] = []
        for r in rows_raw:
            if not isinstance(r, dict):
                continue
            if "id" not in r:
                # Try common id keys so row_actions can still reference {id}.
                for k in ("badge_id", "product_id", "task_id", "movement_id"):
                    if k in r:
                        r = {**r, "id": r[k]}
                        break
            rows.append(r)

        total = tool_result.get("total") or tool_result.get("count") or len(rows)
        return {
            "type": "data_table",
            "title": config.get("title"),
            "empty_message": config.get("empty_message"),
            "columns": config["columns"],
            "rows": rows,
            "row_actions": config.get("row_actions"),
            "total": total,
            "showing": len(rows),
        }

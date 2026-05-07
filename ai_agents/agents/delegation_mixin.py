"""
Delegation-aware response classification mixin for domain agents.

Detects:
1. [DELEGATE:agent_name] markers (explicit delegation with return-to-parent)
2. [DONE:reason] markers (existing behavior)
3. Implicit wrong_domain phrases (existing fallback)
4. Cross-domain intent in text responses (programmatic guard)

Usage in any domain agent:
    from ai_agents.agents.delegation_mixin import classify_response

    def _classify_response(self, ai_message, state):
        return classify_response(ai_message, state, self.agent_name)
"""

import logging
import re

from django.conf import settings
from langchain_core.messages import AIMessage, HumanMessage

from ai_agents.orchestrator.delegation import _coerce_to_text, parse_delegation

logger = logging.getLogger(__name__)

# Phrases that indicate the LLM is declining a request outside its domain
WRONG_DOMAIN_PHRASES = [
    "unable to assist",
    "can't help with",
    "cannot help with",
    "not my area",
    "outside my scope",
    "beyond my capabilities",
    "i'm not able to",
    "i am not able to",
    "reach out to someone",
    "not within my domain",
    "don't have the tools",
    "don't have tools for",
    "not equipped to",
    "i can't provide",
    "i cannot provide",
    "unable to provide",
    "can't directly",
    "cannot directly",
    "route your request",
    "route you to",
    "appropriate specialist",
    "i don't have access",
    "i do not have access",
]

# ---------------------------------------------------------------------------
# Programmatic cross-domain intent detection
# ---------------------------------------------------------------------------
# When the LLM ignores the [DELEGATE:] instruction and tries to respond
# about something outside its domain, these patterns catch it and force
# a delegation or wrong_domain signal.

# Maps: agent_name -> list of (regex_pattern, target_agent) tuples
# If agent X's response matches a pattern, we auto-delegate to target_agent.
_CROSS_DOMAIN_GUARDS: dict[str, list[tuple[re.Pattern, str]]] = {}


def _build_guards() -> dict[str, list[tuple[re.Pattern, str]]]:
    """Build cross-domain guard patterns (lazy, cached)."""
    # Common intent patterns that indicate the user wants another domain
    task_patterns = [
        (re.compile(r"\b(create|add|new|make)\b.{0,20}\btask", re.I), "task_management"),
        (re.compile(r"\btask.{0,10}\b(creat|assign|updat|status)", re.I), "task_management"),
        # READ intent: "show me task", "list tasks", "task details", "give me the task"
        (re.compile(r"\b(show|list|get|find|search|view|see|give|tell)\b.{0,30}\btask", re.I), "task_management"),
        (re.compile(r"\btask.{0,30}\b(detail|info|status|progress|description|list)", re.I), "task_management"),
        (re.compile(r"\b(detail|info|status|progress).{0,15}\bof\b.{0,15}\btask", re.I), "task_management"),
    ]
    order_patterns = [
        (re.compile(r"\b(create|add|new|make)\b.{0,20}\border", re.I), "order_management"),
        (re.compile(r"\b(CO|customer.?order|sales.?order).{0,10}\b(creat|add|new)", re.I), "order_management"),
    ]
    project_patterns = [
        (re.compile(r"\b(create|add|new|start)\b.{0,20}\bproject", re.I), "project_creation"),
    ]
    billing_patterns = [
        (re.compile(r"\b(invoice|billing|unpaid|overdue).{0,20}\b(show|list|search|check|find)", re.I), "billing_management"),
        (re.compile(r"\b(show|list|search|check|find).{0,20}\b(invoice|billing|unpaid)", re.I), "billing_management"),
    ]
    client_patterns = [
        (re.compile(r"\b(create|add|new)\b.{0,20}\bclient", re.I), "client_management"),
        (re.compile(r"\b(update|change|edit)\b.{0,20}\bclient", re.I), "client_management"),
    ]
    proposal_patterns = [
        (re.compile(r"\b(proposal|quote).{0,10}\b(creat|draft|hold|send|review)", re.I), "proposal_management"),
    ]
    email_patterns = [
        (re.compile(r"\b(draft|send|reply|follow.?up).{0,10}\bemail", re.I), "email_action"),
        (re.compile(r"\b(follow.?up|rush.?pricing).{0,10}\b(draft|email|message)", re.I), "email_action"),
    ]

    vendor_patterns = [
        (re.compile(r"\b(create|add|new|make)\b.{0,20}\svendor", re.I), "vendor_management"),
        (re.compile(r"\b(update|change|edit)\b.{0,20}\svendor", re.I), "vendor_management"),
        (re.compile(r"\b(show|list|get|find|search|view|see)\b.{0,30}\svendor", re.I), "vendor_management"),
        (re.compile(r"\bvendor.{0,30}\b(detail|info|list|contact|pricing)", re.I), "vendor_management"),
    ]

    return {
        # Order agent should NOT handle tasks, projects, billing, client creation, vendor operations
        "order_management": task_patterns + project_patterns + billing_patterns + vendor_patterns,
        # Client agent should NOT handle tasks, orders, projects, billing, vendor operations
        "client_management": task_patterns + order_patterns + project_patterns + billing_patterns + vendor_patterns,
        # Task agent should NOT handle orders, billing, client creation, vendor operations
        "task_management": order_patterns + billing_patterns + client_patterns + project_patterns + vendor_patterns,
        # Billing agent should NOT handle tasks, orders, client creation, vendor operations
        "billing_management": task_patterns + order_patterns + client_patterns + project_patterns + vendor_patterns,
        # Project management should NOT handle tasks, orders, billing, vendor operations
        "project_management": task_patterns + order_patterns + billing_patterns + client_patterns + vendor_patterns,
        # Vendor management should NOT handle tasks, orders, billing, projects
        "vendor_management": task_patterns + order_patterns + billing_patterns + project_patterns,
        # Purchase order agent should NOT handle vendor operations, tasks, billing, client creation
        "purchase_order_management": task_patterns + billing_patterns + client_patterns + vendor_patterns,
        # Email management should NOT handle tasks, orders
        "email_management": task_patterns + order_patterns,
        # Proposal agent should NOT handle tasks, orders
        "proposal_management": task_patterns + order_patterns,
        # Opportunity agent should NOT handle tasks, orders
        "opportunity_management": task_patterns + order_patterns,
        # Fireflies agent should NOT handle orders, projects, tasks, proposals, emails
        "fireflies_management": order_patterns + project_patterns + task_patterns + proposal_patterns + email_patterns,
    }


def _get_guards() -> dict[str, list[tuple[re.Pattern, str]]]:
    global _CROSS_DOMAIN_GUARDS
    if not _CROSS_DOMAIN_GUARDS:
        _CROSS_DOMAIN_GUARDS = _build_guards()
    return _CROSS_DOMAIN_GUARDS


def _detect_cross_domain_intent(
    content: str, agent_name: str
) -> str | None:
    """
    Check if the agent's text response reveals a cross-domain intent
    that the LLM failed to delegate. Returns the target agent name or None.
    """
    guards = _get_guards().get(agent_name, [])
    for pattern, target in guards:
        if pattern.search(content):
            return target
    return None


def _get_last_user_message(state: dict) -> str | None:
    """Extract the last user message from conversation state."""
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return msg.content
    return None


# ---------------------------------------------------------------------------
# Main classify function
# ---------------------------------------------------------------------------


def classify_response(
    ai_message: AIMessage,
    state: dict,
    agent_name: str = "unknown",
) -> dict:
    """
    Classify an LLM response into the standard decision format,
    with support for delegation markers and programmatic cross-domain guards.

    Returns:
        Standard decision dict compatible with the orchestrator.
    """
    raw_content = ai_message.content if hasattr(ai_message, "content") else ""
    # Anthropic returns content as a list of blocks; OpenAI returns a
    # string. Every downstream check (regex, substring "in", WRONG_DOMAIN
    # scan) needs a plain string, so normalize once up front.
    content = _coerce_to_text(raw_content)
    tool_calls = ai_message.tool_calls if hasattr(ai_message, "tool_calls") else []

    done = False
    done_reason = None
    done_data = {}

    # --- Check for [DELEGATE:agent_name] marker ---
    delegate_to, delegate_context, cleaned_for_delegate = parse_delegation(content)
    if delegate_to:
        done = True
        done_reason = "delegate"
        done_data = {
            "delegate_to": delegate_to,
            "context": delegate_context or "",
        }
        content = cleaned_for_delegate
        ai_message = AIMessage(content=content) if content != ai_message.content else ai_message
        logger.info(
            "[%s] Delegation detected -> %s: %s",
            agent_name,
            delegate_to,
            (delegate_context or "")[:80],
        )

    # --- Check for [DONE:reason] marker ---
    if not done and "[DONE:" in content:
        done = True
        start = content.find("[DONE:") + 6
        end = content.find("]", start)
        if end > start:
            done_reason = content[start:end].strip()
        content = content.replace(f"[DONE:{done_reason}]", "").strip()
        ai_message = AIMessage(content=content)

    # --- Programmatic guard (LEGACY): only runs when the unified LLM router
    # is disabled. When BRAVO_NEW_ROUTER=True, the LLMRouter at the top of
    # process_message already decided routing correctly — firing more regex
    # guards on the agent's SUCCESS response causes false-positive delegation
    # loops (e.g. task_management → order_management → project_creation).
    use_new_router = getattr(settings, "BRAVO_NEW_ROUTER", False)
    if not use_new_router and not done and not tool_calls:
        # Only inspect the USER'S message, never the agent's response —
        # agent outputs naturally include domain words ("task", "project")
        # when reporting results, which triggered false delegations.
        user_msg = _get_last_user_message(state)
        cross_domain_target = (
            _detect_cross_domain_intent(user_msg, agent_name) if user_msg else None
        )

        if cross_domain_target:
            done = True
            done_reason = "delegate"
            done_data = {
                "delegate_to": cross_domain_target,
                "context": user_msg,
            }
            logger.info(
                "[%s] Programmatic guard: cross-domain intent detected -> %s",
                agent_name,
                cross_domain_target,
            )

    # --- Fallback: detect implicit wrong_domain phrases ---
    # Also gated: when new router is on, the agent's refusal text is the
    # CORRECT routing signal (router will re-route on next turn); we don't
    # want to trigger a mid-turn regex reroute.
    if not use_new_router and not done and not tool_calls and content:
        content_lower = content.lower()
        if any(phrase in content_lower for phrase in WRONG_DOMAIN_PHRASES):
            done = True
            done_reason = "wrong_domain"
            logger.debug(
                "[%s] Implicit wrong_domain detected in response", agent_name
            )

    # --- Determine response type ---
    if done:
        response_type = "done"
    elif tool_calls:
        response_type = "tool_calls"
    else:
        response_type = "text"

    return {
        "response_type": response_type,
        "ai_message": ai_message,
        "tool_calls": tool_calls or [],
        "route_to": None,
        "state": state,
        "done": done,
        "done_reason": done_reason,
        "done_data": done_data,
    }

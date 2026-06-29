"""CapabilityCatalog — a runtime, tool-level index of everything Bravo can do.

Built once (lazy singleton) by introspecting every agent in ``AGENT_REGISTRY``:
instantiate the agent, read its ``.tools``, and turn each tool into a
``ToolCard`` carrying the metadata the brain needs to plan — owner agent,
read vs write (from ``hitl.config.requires_approval``), required inputs, and
client-safety.

The brain calls ``discover(intent, role)`` to retrieve the handful of tools
relevant to a command, so the planner reasons over REAL capabilities instead
of just agent descriptions. New tools are picked up automatically because the
catalog reflects whatever each agent exposes at runtime.
"""

import logging
import re
import threading
from typing import Dict, List, Optional

from ai_agents.agents.supervisor_agent import AGENT_REGISTRY
from ai_agents.brain.schemas import FlowCard, ToolCard
from ai_agents.hitl.config import requires_approval

logger = logging.getLogger(__name__)

# Wizard agents that own a full multi-turn conversation (no workflow-registry
# entry). The brain delegates the WHOLE flow to these; it never micro-executes
# their tools. `client_only` flows are scoped to CLIENT-role callers.
_WIZARD_FLOWS = [
    {
        "agent": "project_creation",
        "name": "Create Project",
        "triggers": [
            "create a project", "new project request", "start a project",
            "set up a new project", "i want to create a project",
        ],
        "client_only": False,
        "allowed_for_clients": False,
    },
    {
        "agent": "project_intake",
        "name": "Create Project (client intake)",
        "triggers": [
            "create a project", "i need a new project", "start a new request",
            "submit a project", "new design request",
        ],
        "client_only": True,
        "allowed_for_clients": True,
    },
    {
        "agent": "task_planner",
        "name": "Plan Tasks",
        "triggers": [
            "help me create tasks", "plan tasks", "create tasks for this project",
            "break this down", "walk me through the tasks", "build the task list",
        ],
        "client_only": False,
        "allowed_for_clients": False,
    },
    {
        "agent": "client_team_onboarding",
        "name": "Onboard Client Team",
        "triggers": [
            "onboard my team", "add team members", "invite my team",
            "set up my team", "add my colleagues",
        ],
        "client_only": True,
        "allowed_for_clients": True,
    },
]

_STOPWORDS = {
    "the", "a", "an", "for", "to", "of", "and", "or", "in", "on", "with",
    "show", "list", "get", "find", "me", "my", "all", "is", "are", "this",
    "that", "please", "can", "you", "i", "want", "need", "it", "its", "by",
}


def _tokens(text: str) -> set[str]:
    return {
        w
        for w in re.split(r"[^a-z0-9]+", (text or "").lower())
        if w and w not in _STOPWORDS and len(w) > 1
    }


def _required_args(tool) -> List[str]:
    """Best-effort extraction of required input field names from a tool's
    Pydantic ``args_schema`` (v2). Returns [] if anything is unexpected."""
    schema = getattr(tool, "args_schema", None)
    if schema is None:
        return []
    required: List[str] = []
    try:
        fields = getattr(schema, "model_fields", None)  # pydantic v2
        if not fields:
            return []
        for fname, finfo in fields.items():
            try:
                if finfo.is_required():
                    required.append(fname)
            except Exception:
                continue
    except Exception:
        return []
    return required


class CapabilityCatalog:
    """Lazy, thread-safe, process-wide index of all tools across all agents."""

    _instance: Optional["CapabilityCatalog"] = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        # tool name -> ToolCard
        self._cards: Dict[str, ToolCard] = {}
        # agent name -> [tool names]
        self._by_agent: Dict[str, List[str]] = {}
        # dedicated guided flows: list of dicts {agent, workflow, name, triggers,
        # allowed_roles, allowed_for_clients, client_only}
        self._flows: List[dict] = []
        self._built = False

    # -- singleton --------------------------------------------------------
    @classmethod
    def instance(cls) -> "CapabilityCatalog":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    inst = cls()
                    inst._build()
                    cls._instance = inst
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Drop the cached singleton (use after registering new agents/tools)."""
        with cls._lock:
            cls._instance = None

    # -- build ------------------------------------------------------------
    def _build(self) -> None:
        for agent_name, meta in AGENT_REGISTRY.items():
            client_safe = bool(meta.get("allowed_for_clients", False))
            agent = self._instantiate(agent_name, meta)
            if agent is None:
                continue
            tools = getattr(agent, "tools", None) or []
            names: List[str] = []
            for tool in tools:
                name = getattr(tool, "name", None)
                if not name:
                    continue
                names.append(name)
                existing = self._cards.get(name)
                if existing is not None:
                    # Tool shared across agents: client-safe if ANY owner is.
                    if client_safe and not existing.allowed_for_clients:
                        existing.allowed_for_clients = True
                    continue
                self._cards[name] = ToolCard(
                    name=name,
                    description=(getattr(tool, "description", "") or "").strip(),
                    owner_agent=agent_name,
                    is_write=bool(requires_approval(name)),
                    required_args=_required_args(tool),
                    allowed_for_clients=client_safe,
                )
            self._by_agent[agent_name] = names

        self._build_flows()

        self._built = True
        logger.info(
            "[catalog] indexed %d tools across %d agents, %d guided flows",
            len(self._cards),
            len(self._by_agent),
            len(self._flows),
        )

    def _build_flows(self) -> None:
        """Index dedicated guided flows: registered workflows + wizard agents."""
        flows: List[dict] = []
        try:
            from ai_agents.workflows.registry import WORKFLOW_REGISTRY

            for wf in WORKFLOW_REGISTRY.values():
                # Only multi-step guided WRITES are worth delegating whole; a
                # 2-step search workflow is better served by tool discovery.
                if wf.get("type") not in ("guided_write",) and len(wf.get("steps", [])) < 3:
                    continue
                allowed_roles = list(wf.get("allowed_roles") or [])
                flows.append({
                    "agent": wf.get("agent", ""),
                    "workflow": wf.get("id"),
                    "name": wf.get("name", wf.get("id", "")),
                    "triggers": list(wf.get("triggers") or []),
                    "allowed_roles": allowed_roles,
                    "allowed_for_clients": self._roles_include_client(allowed_roles),
                    "client_only": self._roles_client_only(allowed_roles),
                })
        except Exception as exc:
            logger.warning("[catalog] could not index workflows: %s", exc)

        for wz in _WIZARD_FLOWS:
            flows.append({
                "agent": wz["agent"],
                "workflow": None,
                "name": wz["name"],
                "triggers": list(wz["triggers"]),
                "allowed_roles": [],  # wizards gate by client-safety, not role list
                "allowed_for_clients": wz["allowed_for_clients"],
                "client_only": wz["client_only"],
            })
        # Drop flows whose agent isn't registered (defensive).
        self._flows = [f for f in flows if f["agent"] in AGENT_REGISTRY]

    @staticmethod
    def _roles_include_client(allowed_roles) -> bool:
        try:
            from user.constants import UserRoleChoices

            return UserRoleChoices.CLIENT in allowed_roles
        except Exception:
            return False

    @staticmethod
    def _roles_client_only(allowed_roles) -> bool:
        try:
            from user.constants import UserRoleChoices

            return bool(allowed_roles) and all(
                r == UserRoleChoices.CLIENT for r in allowed_roles
            )
        except Exception:
            return False

    @staticmethod
    def _instantiate(agent_name: str, meta: dict):
        class_path = meta.get("class")
        if not class_path:
            return None
        try:
            module_path, class_name = class_path.rsplit(".", 1)
            module = __import__(module_path, fromlist=[class_name])
            return getattr(module, class_name)()
        except Exception as exc:  # never let one bad agent break the catalog
            logger.warning("[catalog] could not load agent %s: %s", agent_name, exc)
            return None

    # -- queries ----------------------------------------------------------
    def all_cards(self) -> List[ToolCard]:
        return list(self._cards.values())

    def get(self, tool_name: str) -> Optional[ToolCard]:
        return self._cards.get(tool_name)

    def agent_for_tool(self, tool_name: str) -> Optional[str]:
        card = self._cards.get(tool_name)
        return card.owner_agent if card else None

    def tools_for_agent(self, agent_name: str) -> List[ToolCard]:
        return [self._cards[n] for n in self._by_agent.get(agent_name, []) if n in self._cards]

    def _is_client(self, role) -> bool:
        try:
            from user.constants import UserRoleChoices

            return role == UserRoleChoices.CLIENT
        except Exception:
            return False

    def discover(
        self,
        intent: str,
        role=None,
        limit: int = 12,
        boost_agents: Optional[List[str]] = None,
    ) -> List[ToolCard]:
        """Return the most relevant tools for an intent, role-filtered.

        Scoring is intentionally simple (token overlap over name + description,
        with a small boost for tools owned by the perceiver's candidate agents).
        No embeddings — keep it cheap and deterministic; upgrade later if needed.
        """
        client_only = self._is_client(role)
        boost = set(boost_agents or [])
        q = _tokens(intent)

        scored: list[tuple[float, ToolCard]] = []
        for card in self._cards.values():
            if client_only and not card.allowed_for_clients:
                continue
            haystack = _tokens(card.name) | _tokens(card.description)
            overlap = len(q & haystack)
            if overlap == 0 and card.owner_agent not in boost:
                continue
            score = float(overlap)
            # exact substring of the tool name in the intent is a strong signal
            if card.name.replace("_", " ") in (intent or "").lower():
                score += 3
            if card.owner_agent in boost:
                score += 1.5
            scored.append((score, card))

        scored.sort(key=lambda sc: (-sc[0], sc[1].name))
        return [card for _, card in scored[:limit]]

    # -- flow discovery ---------------------------------------------------
    def all_flows(self) -> List[FlowCard]:
        return [self._to_flow_card(f) for f in self._flows]

    @staticmethod
    def _to_flow_card(f: dict) -> FlowCard:
        return FlowCard(
            agent=f["agent"],
            workflow=f.get("workflow"),
            name=f["name"],
            triggers=f.get("triggers", []),
            allowed_for_clients=bool(f.get("allowed_for_clients", False)),
        )

    def _flow_visible(self, f: dict, role) -> bool:
        """Role gate for a flow. CLIENT users only see client-safe flows;
        staff users never see client-only flows."""
        is_client = self._is_client(role)
        if is_client:
            return bool(f.get("allowed_for_clients", False))
        return not bool(f.get("client_only", False))

    # A single shared token (e.g. "tasks" in "list overdue tasks") is too weak
    # to count as a flow match; require a verbatim trigger or 2+ token overlap.
    _FLOW_MIN_SCORE = 2.0

    def discover_flows(
        self, intent: str, role=None, limit: int = 5
    ) -> List[FlowCard]:
        """Return dedicated guided flows whose triggers best match the intent,
        role-filtered. Scoring is token overlap on the flow's trigger phrases
        plus a strong boost when a trigger phrase appears as a substring."""
        q = _tokens(intent)
        low = (intent or "").lower()
        scored: list[tuple[float, dict]] = []
        for f in self._flows:
            if not self._flow_visible(f, role):
                continue
            best = 0.0
            for trig in f.get("triggers", []):
                t = trig.lower()
                if t in low:  # trigger phrase appears verbatim — strongest signal
                    best = max(best, 5.0 + len(_tokens(trig)))
                    continue
                overlap = len(q & _tokens(trig))
                if overlap:
                    best = max(best, float(overlap))
            if best >= self._FLOW_MIN_SCORE:
                scored.append((best, f))
        scored.sort(key=lambda sc: (-sc[0], sc[1]["name"]))
        return [self._to_flow_card(f) for _, f in scored[:limit]]

    def flow_for_intent(self, intent: str, role=None) -> Optional[FlowCard]:
        """Best single guided-flow match, or None if nothing clears the bar."""
        flows = self.discover_flows(intent, role=role, limit=1)
        return flows[0] if flows else None


def get_catalog() -> CapabilityCatalog:
    """Convenience accessor for the process-wide catalog singleton."""
    return CapabilityCatalog.instance()

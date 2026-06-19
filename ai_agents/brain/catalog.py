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
from ai_agents.brain.schemas import ToolCard
from ai_agents.hitl.config import requires_approval

logger = logging.getLogger(__name__)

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

        self._built = True
        logger.info(
            "[catalog] indexed %d tools across %d agents",
            len(self._cards),
            len(self._by_agent),
        )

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


def get_catalog() -> CapabilityCatalog:
    """Convenience accessor for the process-wide catalog singleton."""
    return CapabilityCatalog.instance()

"""Bravo Brain — a JARVIS-style deep-agent loop.

Promotes the dormant planner skeleton (intent_classifier / planner_agent /
engine_planner) into a first-class brain that PERCEIVES a command, DISCOVERS
the right capabilities across all agents and tools, GATHERS the information it
needs from the system, then either EXECUTES (with HITL) or CLARIFIES.

Everything here is additive and gated behind ``settings.BRAVO_BRAIN_ENABLED``.
The existing orchestrator routing stays intact as the fallback path.
"""

"""
Proposal Q&A interview schema — static question bank and validation rules.

Used by GET /api/v1/quoting/proposal-interview-schema/ and interview validation.
"""

from __future__ import annotations

from typing import Any

SCHEMA_VERSION = "2"

ENGAGEMENT_TYPE_OPTIONS = [
    {"value": "merchandise", "label": "Merchandise", "description": "Sourcing, decorating, and delivering physical products."},
    {"value": "brand_identity", "label": "Brand Identity", "description": "Logo, brand guidelines, collateral system."},
    {"value": "website", "label": "Website", "description": "Design and build websites."},
    {"value": "campaign", "label": "Campaign", "description": "Coordinated marketing push across channels."},
    {"value": "social_program", "label": "Social Program", "description": "Ongoing social media content and management."},
    {"value": "environmental", "label": "Environmental", "description": "Physical spaces — signage, wayfinding, interior branding."},
    {"value": "retainer", "label": "Retainer", "description": "Ongoing creative partnership with monthly hours."},
    {"value": "other", "label": "Other", "description": "Consulting, strategy, audits, training."},
]

CLIENT_RELATIONSHIP_OPTIONS = [
    {"value": "new", "label": "New (first engagement)"},
    {"value": "existing", "label": "Existing (active relationship)"},
    {"value": "returning", "label": "Returning (re-engaging after a gap)"},
]

VERTICAL_OPTIONS = [
    {"value": "design", "label": "Design"},
    {"value": "social", "label": "Social"},
    {"value": "merch_production", "label": "Merch / Production"},
    {"value": "environmental", "label": "Environmental"},
    {"value": "content", "label": "Content (photo / video)"},
]

DISCOVERY_OPTIONS = [
    {"value": "yes", "label": "Yes (complex / subjective)"},
    {"value": "no", "label": "No (direction is clear)"},
    {"value": "already_done", "label": "Already completed"},
]

DESIGN_GRADE_OPTIONS = [
    {"value": "signature", "label": "Signature (A)"},
    {"value": "professional", "label": "Professional (B)"},
    {"value": "essential", "label": "Essential (C)"},
    {"value": "not_applicable", "label": "Not applicable"},
]

CATALYST_OPTIONS = [
    {"value": "client_reached_out", "label": "Client reached out"},
    {"value": "we_pitched", "label": "We pitched"},
    {"value": "referral", "label": "Referral"},
    {"value": "follow_up", "label": "Follow-up from meeting"},
    {"value": "seasonal", "label": "Seasonal / event-driven"},
    {"value": "renewal", "label": "Renewal / expansion"},
]

BILLING_MODEL_OPTIONS = [
    {"value": "project", "label": "Project (fixed fee)"},
    {"value": "retainer", "label": "Retainer (monthly)"},
    {"value": "hourly", "label": "Hourly"},
    {"value": "hybrid", "label": "Hybrid (retainer + project add-on)"},
]

FAMILIARITY_OPTIONS = [
    {"value": "cold", "label": "Cold (don't know us)"},
    {"value": "warm", "label": "Warm (met once or twice)"},
    {"value": "hot", "label": "Hot (established relationship)"},
    {"value": "embedded", "label": "Embedded (agency of record)"},
]

DECISION_STYLE_OPTIONS = [
    {"value": "data_driven", "label": "Data-driven (needs ROI / metrics)"},
    {"value": "vision_driven", "label": "Vision-driven (needs inspiration)"},
    {"value": "pragmatic", "label": "Pragmatic (needs efficiency)"},
    {"value": "relationship_driven", "label": "Relationship-driven (needs trust / rapport)"},
]

AMBITION_OPTIONS = [
    {"value": "ambition", "label": "Ambition (here's where this could go)"},
    {"value": "stability", "label": "Stability (here's what you can count on)"},
]

LAYER_1_REQUIRED = [
    "engagement_types",
    "client_relationship",
    "verticals",
    "discovery",
    "design_grade",
]

LAYER_2_REQUIRED = [
    "catalyst",
    "client_problem",
    "lfb_pov",
    "deliverables",
    "timeline",
    "billing_model",
    "custom_exclusions",
]

LAYER_3_REQUIRED = [
    "familiarity",
    "decision_style",
    "ambition_vs_stability",
]

ALL_REQUIRED_KEYS = LAYER_1_REQUIRED + LAYER_2_REQUIRED + LAYER_3_REQUIRED


def _question(
    key: str,
    number: int,
    label: str,
    input_type: str,
    required: bool = True,
    options: list | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {
        "key": key,
        "number": number,
        "label": label,
        "input_type": input_type,
        "required": required,
    }
    if options is not None:
        q["options"] = options
    return q


def get_schema() -> dict[str, Any]:
    """Return the flat interview schema for the frontend (single form, no layers)."""
    questions = [
        # checkbox: multi-select; first selected value is primary engagement type
        _question("engagement_types", 1, "What type of engagement is this?", "checkbox", options=ENGAGEMENT_TYPE_OPTIONS),
        _question("client_relationship", 2, "New client or existing?", "radio", options=CLIENT_RELATIONSHIP_OPTIONS),
        _question("verticals", 3, "What verticals are involved?", "checkbox", options=VERTICAL_OPTIONS),
        _question("discovery", 4, "Does this need a discovery phase?", "radio", options=DISCOVERY_OPTIONS),
        _question("design_grade", 5, "Design grade?", "radio", options=DESIGN_GRADE_OPTIONS),
        _question("catalyst", 6, "What brought this proposal about?", "radio", options=CATALYST_OPTIONS),
        _question("client_problem", 7, "What problem or opportunity is the client facing?", "textarea"),
        _question("lfb_pov", 8, "What does LFB believe about this situation?", "textarea"),
        # Composite: FE renders a repeater of text/textarea fields; submit as array of objects
        _question("deliverables", 9, "What are the specific deliverables?", "textarea"),
        # Composite: FE renders date (+ optional text) fields; submit as timeline object
        _question("timeline", 10, "What's the timeline?", "date"),
        _question("billing_model", 11, "What billing model?", "radio", options=BILLING_MODEL_OPTIONS),
        _question("custom_exclusions", 12, "Any explicit exclusions?", "textarea"),
        _question("familiarity", 13, "How well does the client know LFB?", "radio", options=FAMILIARITY_OPTIONS),
        _question("decision_style", 14, "Client's decision-making style?", "radio", options=DECISION_STYLE_OPTIONS),
        _question("ambition_vs_stability", 15, "Lead with ambition or stability?", "radio", options=AMBITION_OPTIONS),
    ]

    return {
        "version": SCHEMA_VERSION,
        "questions": questions,
    }


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def validate_answers(answers: dict[str, Any]) -> dict[str, Any]:
    """Validate that all required interview keys are present."""
    missing: list[str] = []

    for key in ALL_REQUIRED_KEYS:
        if key == "custom_exclusions":
            # Free-text exclusions: key must be present; empty string means none
            if "custom_exclusions" not in answers:
                missing.append(key)
            continue
        if _is_empty(answers.get(key)):
            missing.append(key)

    if answers.get("catalyst") == "referral" and _is_empty(answers.get("referrer_name")):
        missing.append("referrer_name")

    return {"valid": len(missing) == 0, "missing": missing}


def map_engagement_to_project_type(primary_type: str | None) -> str:
    """Map interview engagement type to GenerateProposalSectionsTool project_type."""
    mapping = {
        "merchandise": "merchandise",
        "website": "website",
        "campaign": "campaign",
        "brand_identity": "other",
        "social_program": "campaign",
        "environmental": "other",
        "retainer": "other",
        "other": "other",
    }
    return mapping.get(primary_type or "", "other")

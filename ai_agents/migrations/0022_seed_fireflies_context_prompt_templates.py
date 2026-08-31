"""
Seed SystemPromptTemplate records for Fireflies context extraction (Phase 1 Day 6).

Templates are stubs for future Phase 2 LLM extraction — no extraction runs in Phase 1.
Bodies follow docs/SPEC_BRAVO_FIREFLIES_CONTEXT_INJECTION.md §5 wording.
"""

from django.db import migrations

BASE_KEY = "fireflies_context_extract_base"

TEMPLATES = [
    (
        BASE_KEY,
        (
            "Read this transcript and identify actionable items with timestamps "
            "and speakers. Extract only statements that imply a concrete follow-up, "
            "decision, confirmation, or change relevant to Scout."
        ),
    ),
    (
        "fireflies_context_extract_badge",
        (
            "You are analyzing this transcript in the context of a specific badge "
            "(alert) in the system. The badge says: {context}. Focus on finding "
            "statements that resolve, update, or provide information about this "
            "specific issue. Look especially for verbal confirmations, approvals, "
            "status updates, and next steps related to this badge. If you find items "
            "unrelated to this badge but relevant to the same client, include them "
            "separately and note they belong elsewhere."
        ),
    ),
    (
        "fireflies_context_extract_task",
        (
            "You are analyzing this transcript in the context of a specific task: "
            "{context}. Focus on statements about this work item. Look for completion "
            "confirmations, revision requests, due date changes, scope adjustments, "
            "and new sub-tasks. Also look for any new work items that should become "
            "separate tasks."
        ),
    ),
    (
        "fireflies_context_extract_project",
        (
            "You are analyzing this transcript in the context of a project: {context}. "
            "Focus on high-level decisions: scope additions or removals, timeline "
            "shifts, budget discussions, team assignment changes, and new work items. "
            "Map specific mentions to the existing task list where possible. Flag "
            "anything that represents a scope change or cost impact."
        ),
    ),
    (
        "fireflies_context_extract_co",
        (
            "You are analyzing this transcript in the context of a customer order: "
            "{context}. Focus on quantity changes, product additions or removals, "
            "delivery date changes, and order approvals. Any change to the order "
            "should be flagged as a potential ChangeOrder."
        ),
    ),
    (
        "fireflies_context_extract_proposal",
        (
            "You are analyzing this transcript in the context of a sales proposal: "
            "{context}. Focus on the prospect's goals, their pain points, budget "
            "signals, timeline expectations, and competitive landscape mentions. "
            "Extract anything that would help write or refine the proposal."
        ),
    ),
]


def seed_templates(apps, schema_editor):
    SystemPromptTemplate = apps.get_model("ai_agents", "SystemPromptTemplate")
    for key, body in TEMPLATES:
        if SystemPromptTemplate.objects.filter(key=key, is_active=True).exists():
            continue
        SystemPromptTemplate.objects.create(
            key=key,
            version=1,
            body=body,
            change_summary="Phase 1 Day 6 seed from SPEC §5",
            is_active=True,
        )


def unseed_templates(apps, schema_editor):
    SystemPromptTemplate = apps.get_model("ai_agents", "SystemPromptTemplate")
    keys = [key for key, _ in TEMPLATES]
    SystemPromptTemplate.objects.filter(key__in=keys, version=1).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ai_agents", "0021_unique_open_badge"),
    ]

    operations = [
        migrations.RunPython(seed_templates, unseed_templates),
    ]

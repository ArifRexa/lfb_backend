from django.core.cache import cache
from typing import Dict, Any, List

DRAFT_TEMPLATES_KEY = "vendor_followup_draft_templates"


def _learn_from_edit(
    action,
    old_params: Dict[str, Any],
    new_params: Dict[str, Any]
):
    """
    Learn from Jana's edits to improve future draft generation.
    Tracks tone, length, and key phrases from edits.
    """
    vendor = action.order.vendor if action.order else None
    if not vendor:
        return

    vendor_key = f"vendor_{vendor.id}"

    templates = cache.get(DRAFT_TEMPLATES_KEY, {})

    if vendor_key not in templates:
        templates[vendor_key] = {
            "edit_count": 0,
            "avg_subject_length": 0,
            "avg_body_length": 0,
            "common_phrases": [],
            "channel_preference": vendor.followup_channel_preference,
        }

    old_subject = old_params.get("subject", "")
    new_subject = new_params.get("subject", "")
    old_body = old_params.get("body", "")
    new_body = new_params.get("body", "")

    template = templates[vendor_key]
    template["edit_count"] += 1
    template["avg_subject_length"] = (
        (template["avg_subject_length"] * (template["edit_count"] - 1) + len(new_subject))
        / template["edit_count"]
    )
    template["avg_body_length"] = (
        (template["avg_body_length"] * (template["edit_count"] - 1) + len(new_body))
        / template["edit_count"]
    )

    cache.set(DRAFT_TEMPLATES_KEY, templates, timeout=86400 * 30)


def get_draft_template(vendor_id: int) -> Dict[str, Any]:
    """
    Get learned draft preferences for a vendor.
    """
    templates = cache.get(DRAFT_TEMPLATES_KEY, {})
    return templates.get(f"vendor_{vendor_id}", {})


def generate_adaptive_draft(po) -> Dict[str, str]:
    """
    Generate a follow-up draft that adapts based on learned preferences.
    """
    template = get_draft_template(po.vendor.id)
    vendor = po.vendor

    contact_name = vendor.primary_contact_name or "there"
    base_body = f"""Hi {contact_name},

Following up on {po.po_number} placed {po.placed_at.date()}. We haven't received confirmation yet — could you confirm receipt and provide an estimated ship date?

Items: {po.line_summary()}
Total: ${po.total}

Thanks,
Jana / LFB
"""

    if template and template.get("edit_count", 0) > 0:
        avg_length = template.get("avg_body_length", 0)
        if avg_length > 0 and avg_length < len(base_body) * 0.7:
            base_body = base_body[:int(avg_length)]

    return {
        "subject": f"Following up on {po.po_number} ({po.line_summary()[:40]})",
        "body": base_body,
    }
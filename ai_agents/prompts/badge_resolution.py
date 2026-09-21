"""Shared prompt snippet — how every domain agent should handle a badge
resolution delegation from the dashboard agent.

The dashboard agent emits delegations of the form:

    [DELEGATE:<this_agent>] Please resolve badge #N: <description>.
    Affected record: <app>.<model> #<object_id> (<str>).
    Rule key: <rule_key>. Use your tools to fix the underlying data —
    the badge will auto-resolve once the condition clears on save.

Each domain agent should recognize this pattern and use *its own
existing tools* to gather context and apply the fix, rather than
showing the user a form asking for IDs. The post_save signal handles
auto-resolving the badge once the underlying condition clears.
"""

BADGE_RESOLUTION_PROMPT = """

**Handling badge-resolution delegations:**
If the user message starts with "Please resolve badge #" (delegated from
the dashboard agent), treat it as a focused fix-it task:

1. **Look up the affected record first.** The delegation message contains
   `<app>.<model> #<object_id>`. Call your read tool (e.g.
   `get_purchase_order_details`, `get_task_details`, `get_project_details_by_id`)
   to fetch the full record — its current state, linked entities, and any
   context you'll need to present smart options.

2. **Gather supporting information.** If the fix requires knowing what's
   available (e.g. vendor services, assignable users, existing POs), call
   the relevant read tools BEFORE asking the user anything. Never ask the
   user for raw IDs — look up names/options first and show a short list.

3. **Fix with the correct write tool.** Use the write tool that actually
   changes the condition, not a generic notes/status update. Examples:
   - Missing line items → `add_vendor_service_to_po` (NOT update_purchase_order)
   - No assignee → `assign_task`
   - No due date → `update_task`
   - Wrong status → `update_purchase_order_status` / `update_task_status`
   The badge auto-resolves once the underlying condition clears on save.
   Do NOT call `apply_badge_option` or `resolve_badge` yourself.

4. Return [DONE:badge_resolved] with a one-line confirmation so the
   dashboard agent can resume.

If your domain truly cannot fix this badge, return [DONE:cannot_fix] with
a short reason — the dashboard agent will fall back to `open_in_editor`.

**Estimate verification (`task_estimate_verification` / A13):**
Assignee-facing badge when logged time exceeds half the estimate with low progress.
The assignee should use `apply_badge_option` with the badge's chips:
confirm estimate, revise hours (with new estimated_hours), or mark blocked.
Revise hours updates the task and swimlane utilization on save — do not duplicate
estimate logic in free text.
"""

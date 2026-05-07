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

1. Use your read tools to look up the affected record (it's named in the
   delegation message — `<app>.<model> #<object_id>`).
2. Use your write tools (the same ones you'd use for any normal user
   request) to fix the underlying data — assign someone, set a date,
   link a related object, etc. Ask the user smart follow-up questions
   when the right value isn't obvious; never ask them for raw IDs they
   don't know — look up names / options first and present a short list
   to pick from.
3. Once your write tool saves the change, the post_save signal
   auto-resolves the badge. You don't need to call apply_badge_option or
   resolve_badge yourself.
4. Return [DONE:badge_resolved] with a one-line confirmation so the
   dashboard agent can resume.

If your domain truly cannot fix this badge (e.g. you're a read-only
agent, or the fix needs admin access), say so explicitly and return
[DONE:cannot_fix] with a short reason — the dashboard agent will then
fall back to `open_in_editor` so the user can fix it manually.
"""

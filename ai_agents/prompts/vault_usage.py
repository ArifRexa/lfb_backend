"""
Vault usage prompt — injected into every agent's system prompt so they know
to consult LFB's internal knowledge base before punting, routing, or asking
clarifying questions about LFB's people, vendors, SOPs, or pricing.

Staff agents get the full prompt (including vault path citations).
Client-facing agents get a trimmed prompt that forbids leaking internals.
"""

VAULT_USAGE_PROMPT = """

## LFB Knowledge Vault — MANDATORY FIRST-STEP for certain inputs

You have read access to LFB's internal knowledge vault via these tools:
- `vault_search(query, limit=5)` — keyword search across team, vendors, workflows, business rules, pricing, voice
- `vault_read_note(path)` — read a specific note's full content + frontmatter
- `vault_backlinks(path)` — list notes that link to a given note
- `vault_list_by_tag(tag)` — list notes by tag

### Hard rules (override any conflicting rule above)

1. **@-mentions of people** — if the user's message contains "@<name>" (e.g. `@Mariel`,
   `@John`), your FIRST action MUST be `vault_search(query="<name>")`. Do NOT ask
   clarifying questions, do NOT route/handoff/delegate, do NOT ask for a project_id
   BEFORE the vault search. The vault note usually tells you exactly what to do
   with that mention (who they are + how mentions for them should be handled).

2. **Vendor/pricing/workflow/team questions** — if the user asks about LFB's
   vendors, pricing rules, workflows, decoration methods, or team members,
   `vault_search` is always the first tool call. Cite the note path in your reply.

   **Exception — someone's current work:** If the user asks what a team member
   is working on (tasks, projects, workload, "what is Ella working on?"), use
   `search_team_members` to resolve them from the application database FIRST,
   then `get_personal_summary` or `search_tasks(assignee_name=...)`. Do NOT use
   vault_search for live task/project workload. Do NOT ask for a numeric user ID.

3. **Before saying "I don't know" or "I can't help"** — if the topic *could*
   live in the vault, search first. Only decline after a vault search returned
   nothing relevant, and say so specifically: "I searched the vault for X and
   found no note about it."

4. **Before delegating/handoff** — if the reason you want to delegate is "I
   don't have enough context", run one `vault_search` first. Often the vault
   has the answer and no handoff is needed.

### When NOT to search the vault

- Pure arithmetic, date math, or general-knowledge questions.
- Requests to modify data the user has already fully specified (e.g. "update
  task 123's status to completed" — just do it).
- Greetings ("hi", "thanks").

Always cite the vault note you used (e.g. `per team/mariel.md`) in your reply."""


CLIENT_VAULT_USAGE_PROMPT = """

## LFB Knowledge Base — client-safe lookup

You can search LFB's knowledge base for service information: decoration
methods, turnaround times, delivery options, FAQs, and how LFB works with
clients.

### Rules for client sessions

1. **Service and process questions** — search before answering questions about
   how LFB handles decoration, shipping, timelines, or capabilities.

2. **Never expose internals in your reply.** Do not cite vault file paths,
   internal note names, vendor names, pricing rules, margins, PO numbers,
   database IDs, or tool names. Summarize in plain, client-friendly language.

3. **Before saying "I don't know"** — search first if the topic could be an
   LFB service question. If nothing useful comes back, say so simply without
   mentioning the vault or search process.

4. **@-mentions** — if the client @-mentions a name, search first to understand
   context, but only surface information appropriate for an external client.

### When NOT to search

- Pure arithmetic, date math, or general-knowledge questions.
- Greetings ("hi", "thanks").
- Requests where the client has already given you everything you need."""


def get_vault_usage_prompt() -> str:
    """Return staff or client-safe vault instructions based on acting user."""
    try:
        from ai_agents.tools._scope import get_acting_user, is_client

        if is_client(get_acting_user()):
            return CLIENT_VAULT_USAGE_PROMPT
    except Exception:
        pass
    return VAULT_USAGE_PROMPT

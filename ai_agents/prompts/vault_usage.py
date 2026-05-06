"""
Vault usage prompt — injected into every agent's system prompt so they know
to consult LFB's internal knowledge base before punting, routing, or asking
clarifying questions about LFB's people, vendors, SOPs, or pricing.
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

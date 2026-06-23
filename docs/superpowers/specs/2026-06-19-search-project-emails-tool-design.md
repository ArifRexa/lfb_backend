# SearchProjectEmailsTool — Design Spec

**Phase:** Email→Task 4.3
**Date:** 2026-06-19
**Status:** Approved

## Purpose

Project-scoped email intelligence tool for Bravo. Searches emails within a project using Meilisearch full-text/hybrid search, returns enriched results with AI summaries, action types, routing status, and linked badge/task info.

Fills the gap between `SearchEmailsTool` (global search, no enrichment) and `GetEmailsByProjectTool` (project-scoped but ORM-only, no text search, no AI context).

## Input Schema

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `project_id` | int | yes | — | Project to search within |
| `query` | str | no | `""` | Text search (subject, body, sender) |
| `date_from` | str | no | `None` | ISO date `YYYY-MM-DD` lower bound |
| `date_to` | str | no | `None` | ISO date `YYYY-MM-DD` upper bound |
| `direction` | str | no | `"all"` | `inbound` / `outbound` / `all` |
| `action_type` | str | no | `None` | `actionable` / `informational` / `no_action` |
| `limit` | int | no | `10` | Max results (capped at 20) |

## Search Strategy

1. **Meilisearch first:** `search_emails(query, filter={"project_id": X})` for full-text matching with optional hybrid/semantic search.
2. **Post-filter in Python** for `direction`, `action_type`, `date_from/to`. These aren't Meilisearch filterable attributes — post-filtering is acceptable for ≤20 results. Adding them to the index is future optimization.
3. **ORM enrichment:** For each Meilisearch hit, fetch from Django ORM: `ai_summary`, `action_type`, `routing_status`, `is_outbound`, linked `ActionItemBadge` counts and statuses, linked task IDs.

### Meilisearch Fallback

When Meilisearch is unavailable, fall back to Django ORM: `GmailEmail.objects.filter(project_id=X)` with `subject__icontains` / `body_text__icontains` for query matching. Slower but functional.

## Output Format

### Wrapper

```python
{
    "project_id": 42,
    "project_name": "Acme Q4 Merch",
    "query": "rush delivery",
    "total_hits": 15,
    "showing": 10,
    "emails": [...]
}
```

### Per-Email Item

```python
{
    "email_id": 123,
    "subject": "Re: Q4 merch order",
    "sender_email": "jane@client.com",
    "sender_name": "Jane Smith",
    "received_at": "2026-06-18T14:30:00Z",
    "direction": "inbound",
    "snippet": "First 200 chars of body...",
    "ai_summary": "Client requesting rush delivery for Q4 order",
    "action_type": "actionable",
    "routing_status": "auto_routed",
    "has_attachments": True,
    "attachments": [{"filename": "order.pdf", "asset_id": 99, "mime_type": "application/pdf", "size_human": "1.2 MB", "file_url": "https://..."}],
    "badges": {"total": 2, "pending": 1, "accepted": 1},
    "linked_task_ids": [45, 67]
}
```

### Output Size Constraint

Per project convention: tool results must stay under ~2K chars for the agent LLM. If result exceeds this, truncate `snippet` fields and drop `attachments` detail, keeping counts only. Return a `truncated: true` flag so the agent can tell the user to ask for specific email details via `get_email_detail`.

## File Locations

| What | Where |
|------|-------|
| Tool class + input schema | `ai_agents/tools/email_tools.py` (append after `GetEmailsByClientTool`) |
| Tool export | `ai_agents/tools/__init__.py` (add to imports + `__all__`) |
| Agent registration | `ai_agents/agents/email_analysis_agent.py` `_get_tools()` |
| Agent registration | `ai_agents/agents/project_management_agent.py` `_get_tools()` |
| Tests | `ai_agents/tests/test_search_project_emails.py` |

## Agent Registration

### EmailAnalysisAgent

Add `SearchProjectEmailsTool()` to `_get_tools()` list — natural home alongside other email search tools.

### ProjectManagementAgent

Add `SearchProjectEmailsTool()` to `_get_tools()` list — allows project agent to answer "what emails came in for this project?" without handoff to email agent.

## Tests

Test file: `ai_agents/tests/test_search_project_emails.py`

### Unit Tests (mock Meilisearch)

- Basic search with query + project_id returns enriched results
- Empty query returns recent emails (browsing mode)
- Date range filtering (date_from, date_to, both)
- Direction filtering (inbound, outbound, all)
- Action type filtering
- Combined filters (date + direction + action_type)
- Output truncation when result exceeds size limit
- Meilisearch down → ORM fallback works
- Project not found → error response
- Empty project (no emails) → empty results
- Badge/task enrichment correct counts

### Integration Tests

- Meilisearch search + ORM enrichment end-to-end (requires test Meilisearch)

## What This Is NOT

- Not replacing `SearchEmailsTool` or `GetEmailsByProjectTool` — those stay unchanged
- Not adding new Meilisearch filterable attributes (future optimization if post-filter becomes a bottleneck)
- Not a write tool — read-only, no HITL approval needed
- No frontend changes

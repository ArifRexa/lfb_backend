# SearchProjectEmailsTool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a project-scoped email intelligence tool to Bravo that combines Meilisearch full-text search with ORM-based enrichment (AI summaries, action types, routing status, badge/task links).

**Architecture:** Meilisearch handles text search filtered by `project_id`. Python post-filters handle `date_from/to`, `direction`, `action_type`. ORM enrichment adds `ai_summary`, `routing_status`, badge counts, and linked task IDs per email hit. Tool registered on both EmailAnalysisAgent and ProjectManagementAgent.

**Tech Stack:** LangChain BaseTool, Pydantic input schema, Meilisearch `search_emails()`, Django ORM, ActionItemBadge model.

---

## File Map

| Action | File | Responsibility |
|--------|------|---------------|
| Modify | `ai_agents/tools/email_tools.py` (append after line ~657) | New `SearchProjectEmailsInput` + `SearchProjectEmailsTool` class |
| Modify | `ai_agents/tools/__init__.py:125-136` | Add import + `__all__` export |
| Modify | `ai_agents/agents/email_analysis_agent.py:83-99` | Register tool in `_get_tools()` |
| Modify | `ai_agents/agents/project_management_agent.py:135-169` | Register tool in `_get_tools()` |
| Create | `ai_agents/tests/test_search_project_emails.py` | All tests for the new tool |

---

### Task 1: Write failing tests for basic search

**Files:**
- Create: `ai_agents/tests/test_search_project_emails.py`

- [ ] **Step 1: Create test file with basic search test**

```python
"""Tests for SearchProjectEmailsTool."""
import json
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.utils import timezone

from ai_agents.tools.email_tools import SearchProjectEmailsTool


class SearchProjectEmailsToolTest(TestCase):
    """Tests for SearchProjectEmailsTool."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()

    @patch("ai_agents.tools.email_tools.search_emails")
    def test_basic_search_with_query_and_project(self, mock_search):
        """Search with text query scoped to a project returns enriched results."""
        from project.models import Project
        from user.models import User
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin@lfb.dev",
            name="Admin",
            username="admin",
            role="owner",
            password=make_password("test"),
        )
        project = Project.objects.create(
            name="Acme Q4 Merch",
            created_by=user,
        )

        mock_search.return_value = {
            "hits": [
                {
                    "id": 101,
                    "subject": "Rush delivery request",
                    "sender_email": "jane@client.com",
                    "sender_name": "Jane Smith",
                    "body_text": "We need the order rushed for the Q4 deadline...",
                    "received_at": "2026-06-18T14:30:00Z",
                    "has_attachments": False,
                    "project_id": project.id,
                    "project_name": "Acme Q4 Merch",
                    "client_name": "Acme Corp",
                },
            ],
            "estimatedTotalHits": 1,
        }

        result = self.tool._run(project_id=project.id, query="rush delivery")

        self.assertNotIn("error", result)
        self.assertEqual(result["project_id"], project.id)
        self.assertEqual(result["project_name"], "Acme Q4 Merch")
        self.assertEqual(result["showing"], 1)
        self.assertEqual(len(result["emails"]), 1)

        email = result["emails"][0]
        self.assertEqual(email["email_id"], 101)
        self.assertEqual(email["subject"], "Rush delivery request")
        self.assertIn("snippet", email)

        mock_search.assert_called_once()
        call_kwargs = mock_search.call_args
        self.assertEqual(call_kwargs[1].get("filter") or call_kwargs[0][3] if len(call_kwargs[0]) > 3 else call_kwargs[1].get("filter"), {"project_id": project.id})

    @patch("ai_agents.tools.email_tools.search_emails")
    def test_project_not_found_returns_error(self, mock_search):
        """Non-existent project returns error, no Meilisearch call."""
        result = self.tool._run(project_id=99999, query="test")

        self.assertIn("error", result)
        self.assertIn("not found", result["error"])
        mock_search.assert_not_called()

    @patch("ai_agents.tools.email_tools.search_emails")
    def test_empty_results(self, mock_search):
        """Empty search returns zero-hit response."""
        from project.models import Project
        from user.models import User
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin2@lfb.dev",
            name="Admin",
            username="admin2",
            role="owner",
            password=make_password("test"),
        )
        project = Project.objects.create(name="Empty Project", created_by=user)

        mock_search.return_value = {"hits": [], "estimatedTotalHits": 0}

        result = self.tool._run(project_id=project.id, query="nonexistent")

        self.assertEqual(result["showing"], 0)
        self.assertEqual(result["emails"], [])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `MEILI_MASTER_KEY=test python manage.py test ai_agents.tests.test_search_project_emails -v2`
Expected: FAIL — `ImportError: cannot import name 'SearchProjectEmailsTool' from 'ai_agents.tools.email_tools'`

- [ ] **Step 3: Commit failing tests**

```bash
git add ai_agents/tests/test_search_project_emails.py
git commit -m "test: add failing tests for SearchProjectEmailsTool (Phase 4.3)"
```

---

### Task 2: Implement SearchProjectEmailsTool core

**Files:**
- Modify: `ai_agents/tools/email_tools.py` (append after line ~657, after `GetEmailsByClientTool`)

- [ ] **Step 1: Write the tool class**

Append to `ai_agents/tools/email_tools.py` after line 657 (after `GetEmailsByClientTool._query_sync` closing brace), before `GetAttachmentContentInput`:

```python
# =============================================================================
# PROJECT-SCOPED EMAIL INTELLIGENCE
# =============================================================================


class SearchProjectEmailsInput(BaseModel):
    project_id: int = Field(description="Project ID to search emails within")
    query: str = Field(
        default="",
        description="Text search query (subject, body, sender name). Leave empty to browse recent emails.",
    )
    date_from: Optional[str] = Field(
        default=None,
        description="Filter emails from this date (inclusive, ISO format YYYY-MM-DD)",
    )
    date_to: Optional[str] = Field(
        default=None,
        description="Filter emails up to this date (inclusive, ISO format YYYY-MM-DD)",
    )
    direction: str = Field(
        default="all",
        description="Email direction: 'inbound', 'outbound', or 'all'",
    )
    action_type: Optional[str] = Field(
        default=None,
        description="Filter by action type: 'actionable', 'informational', or 'no_action'",
    )
    limit: int = Field(default=10, description="Maximum results (default 10, max 20)")


class SearchProjectEmailsTool(BaseTool):
    """Search emails within a project with full-text search and AI-enriched results."""

    name: str = "search_project_emails"
    description: str = (
        "Search and browse emails linked to a specific project. Returns AI-enriched results "
        "including summaries, action types, routing status, and linked badge/task info.\n"
        "Filters:\n"
        "- query: text search across subject, body, sender\n"
        "- date_from / date_to: date range (YYYY-MM-DD)\n"
        "- direction: inbound / outbound / all\n"
        "- action_type: actionable / informational / no_action\n"
        "Use when user asks about emails in a project context: 'what emails came in for project X', "
        "'any actionable emails this week on Acme?', 'search project emails for invoice'."
    )
    args_schema: Type[BaseModel] = SearchProjectEmailsInput

    def _run(
        self,
        project_id: int,
        query: str = "",
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        direction: str = "all",
        action_type: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._search_sync(
            project_id, query, date_from, date_to, direction, action_type, min(limit, 20)
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _search_sync(
        self,
        project_id: int,
        query: str,
        date_from: Optional[str],
        date_to: Optional[str],
        direction: str,
        action_type: Optional[str],
        limit: int,
    ) -> Dict[str, Any]:
        from project.models import Project

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}

        hits = self._fetch_hits(project_id, query, limit)
        if "error" in hits:
            return hits

        raw_hits = hits["raw_hits"]
        total = hits["total"]

        email_ids = [h["id"] for h in raw_hits]
        enrichment = self._enrich_from_orm(email_ids) if email_ids else {}

        emails = []
        for h in raw_hits:
            eid = h["id"]
            orm = enrichment.get(eid, {})

            is_outbound = orm.get("is_outbound", False)
            email_direction = "outbound" if is_outbound else "inbound"
            if direction != "all" and email_direction != direction:
                continue

            email_action_type = orm.get("action_type", "")
            if action_type and email_action_type != action_type:
                continue

            received_at = h.get("received_at") or orm.get("received_at_iso", "")
            if not self._in_date_range(received_at, date_from, date_to):
                continue

            att_meta = orm.get("attachments_metadata", [])
            asset_url_map = orm.get("asset_url_map", {})

            emails.append({
                "email_id": eid,
                "subject": h.get("subject", ""),
                "sender_email": h.get("sender_email", ""),
                "sender_name": h.get("sender_name", ""),
                "received_at": received_at,
                "direction": email_direction,
                "snippet": (h.get("body_text", "") or "")[:200],
                "ai_summary": orm.get("ai_summary", ""),
                "action_type": email_action_type,
                "routing_status": orm.get("routing_status", ""),
                "has_attachments": h.get("has_attachments", False),
                "attachments": [_format_attachment(att, asset_url_map) for att in att_meta],
                "badges": orm.get("badge_summary", {"total": 0}),
                "linked_task_ids": orm.get("linked_task_ids", []),
            })

        result = {
            "project_id": project.id,
            "project_name": project.name,
            "query": query,
            "total_hits": total,
            "showing": len(emails),
            "emails": emails,
        }

        if self._result_too_large(result):
            result = self._truncate_result(result)

        return result

    def _fetch_hits(self, project_id: int, query: str, limit: int) -> Dict[str, Any]:
        """Fetch from Meilisearch, fall back to ORM if unavailable."""
        effective_query = query.strip() or " "

        try:
            from integration.search import search_emails
            ms_result = search_emails(
                query=effective_query,
                limit=limit,
                enable_ai_search=bool(query.strip()),
                filter={"project_id": project_id},
            )
            return {
                "raw_hits": ms_result.get("hits", []),
                "total": ms_result.get("estimatedTotalHits", 0),
            }
        except Exception:
            return self._orm_fallback(project_id, query, limit)

    def _orm_fallback(self, project_id: int, query: str, limit: int) -> Dict[str, Any]:
        """Django ORM fallback when Meilisearch is unavailable."""
        from integration.models import GmailEmail
        from django.db.models import Q

        qs = GmailEmail.objects.filter(project_id=project_id, is_active=True)
        if query.strip():
            qs = qs.filter(Q(subject__icontains=query) | Q(body_text__icontains=query))
        emails = list(qs.order_by("-received_at")[:limit])

        return {
            "raw_hits": [
                {
                    "id": e.id,
                    "subject": e.subject or "",
                    "sender_email": e.sender_email or "",
                    "sender_name": e.sender_name or "",
                    "body_text": e.body_text or "",
                    "received_at": e.received_at.isoformat() if e.received_at else "",
                    "has_attachments": (e.attachments_count or 0) > 0,
                }
                for e in emails
            ],
            "total": len(emails),
        }

    def _enrich_from_orm(self, email_ids: List[int]) -> Dict[int, Dict]:
        """Fetch AI enrichment fields + badge/task data for a batch of email IDs."""
        from integration.models import GmailEmail
        from ai_agents.models import ActionItemBadge
        from django.db.models import Count, Q

        emails = GmailEmail.objects.filter(
            id__in=email_ids, is_active=True
        ).only(
            "id", "ai_summary", "action_type", "routing_status",
            "is_outbound", "received_at", "attachments_metadata",
        )

        all_asset_ids = []
        email_map = {}
        for e in emails:
            meta = e.attachments_metadata or []
            asset_ids = [a["asset_id"] for a in meta if a.get("asset_id")]
            all_asset_ids.extend(asset_ids)
            email_map[e.id] = {
                "ai_summary": e.ai_summary or "",
                "action_type": e.action_type or "",
                "routing_status": e.routing_status or "",
                "is_outbound": e.is_outbound,
                "received_at_iso": e.received_at.isoformat() if e.received_at else "",
                "attachments_metadata": meta,
            }

        asset_url_map = _get_asset_url_map(all_asset_ids)
        for data in email_map.values():
            data["asset_url_map"] = asset_url_map

        badges = (
            ActionItemBadge.objects
            .filter(source_email_id__in=email_ids)
            .values("source_email_id", "action_status")
        )
        badge_counts: Dict[int, Dict[str, int]] = {}
        for b in badges:
            eid = b["source_email_id"]
            if eid not in badge_counts:
                badge_counts[eid] = {"total": 0}
            badge_counts[eid]["total"] += 1
            status = b["action_status"]
            badge_counts[eid][status] = badge_counts[eid].get(status, 0) + 1

        task_links = (
            ActionItemBadge.objects
            .filter(source_email_id__in=email_ids)
            .exclude(created_task=None)
            .values_list("source_email_id", "created_task_id")
        )
        linked_tasks: Dict[int, List[int]] = {}
        for eid, tid in task_links:
            linked_tasks.setdefault(eid, []).append(tid)

        for eid, data in email_map.items():
            data["badge_summary"] = badge_counts.get(eid, {"total": 0})
            data["linked_task_ids"] = linked_tasks.get(eid, [])

        return email_map

    @staticmethod
    def _in_date_range(received_at: str, date_from: Optional[str], date_to: Optional[str]) -> bool:
        """Check if a received_at ISO string falls within the date range."""
        if not date_from and not date_to:
            return True
        if not received_at:
            return False
        try:
            dt = datetime.fromisoformat(received_at.replace("Z", "+00:00")).date()
        except (ValueError, AttributeError):
            return False
        if date_from:
            try:
                if dt < datetime.strptime(date_from, "%Y-%m-%d").date():
                    return False
            except ValueError:
                pass
        if date_to:
            try:
                if dt > datetime.strptime(date_to, "%Y-%m-%d").date():
                    return False
            except ValueError:
                pass
        return True

    @staticmethod
    def _result_too_large(result: dict, max_chars: int = 2000) -> bool:
        return len(json.dumps(result, default=str)) > max_chars

    @staticmethod
    def _truncate_result(result: dict) -> dict:
        """Trim snippets and attachment details to stay under ~2K chars."""
        for email in result.get("emails", []):
            email["snippet"] = (email.get("snippet", "") or "")[:80]
            if email.get("attachments"):
                email["attachments_count"] = len(email["attachments"])
                email["attachments"] = []
            email.pop("ai_summary", None)
        result["truncated"] = True
        return result
```

Note: add `import json` and `from datetime import datetime` at the top of the file if not already present. The file already imports `from typing import Any, Dict, List, Optional, Type` and `from pydantic import BaseModel, Field`.

- [ ] **Step 2: Verify import works**

Run: `python -c "from ai_agents.tools.email_tools import SearchProjectEmailsTool; print('OK')"`
Expected: `OK`

- [ ] **Step 3: Run tests**

Run: `MEILI_MASTER_KEY=test python manage.py test ai_agents.tests.test_search_project_emails -v2`
Expected: 3 tests PASS

- [ ] **Step 4: Commit**

```bash
git add ai_agents/tools/email_tools.py
git commit -m "feat: add SearchProjectEmailsTool with Meilisearch + ORM enrichment"
```

---

### Task 3: Write post-filter tests

**Files:**
- Modify: `ai_agents/tests/test_search_project_emails.py`

- [ ] **Step 1: Add date, direction, action_type filter tests**

Append to `SearchProjectEmailsToolTest` class:

```python
    @patch("ai_agents.tools.email_tools.search_emails")
    def test_date_from_filter(self, mock_search):
        """date_from excludes older emails."""
        from project.models import Project
        from user.models import User
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin3@lfb.dev", name="Admin", username="admin3",
            role="owner", password=make_password("test"),
        )
        project = Project.objects.create(name="Date Test", created_by=user)

        mock_search.return_value = {
            "hits": [
                {"id": 1, "subject": "Old", "sender_email": "a@b.com", "sender_name": "",
                 "body_text": "", "received_at": "2026-06-01T10:00:00Z",
                 "has_attachments": False, "project_id": project.id},
                {"id": 2, "subject": "New", "sender_email": "a@b.com", "sender_name": "",
                 "body_text": "", "received_at": "2026-06-15T10:00:00Z",
                 "has_attachments": False, "project_id": project.id},
            ],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(project_id=project.id, date_from="2026-06-10")

        self.assertEqual(result["showing"], 1)
        self.assertEqual(result["emails"][0]["email_id"], 2)

    @patch("ai_agents.tools.email_tools.search_emails")
    def test_date_to_filter(self, mock_search):
        """date_to excludes newer emails."""
        from project.models import Project
        from user.models import User
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin4@lfb.dev", name="Admin", username="admin4",
            role="owner", password=make_password("test"),
        )
        project = Project.objects.create(name="Date To Test", created_by=user)

        mock_search.return_value = {
            "hits": [
                {"id": 1, "subject": "Old", "sender_email": "a@b.com", "sender_name": "",
                 "body_text": "", "received_at": "2026-06-01T10:00:00Z",
                 "has_attachments": False, "project_id": project.id},
                {"id": 2, "subject": "New", "sender_email": "a@b.com", "sender_name": "",
                 "body_text": "", "received_at": "2026-06-15T10:00:00Z",
                 "has_attachments": False, "project_id": project.id},
            ],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(project_id=project.id, date_to="2026-06-05")

        self.assertEqual(result["showing"], 1)
        self.assertEqual(result["emails"][0]["email_id"], 1)

    @patch("ai_agents.tools.email_tools.search_emails")
    def test_direction_filter_inbound(self, mock_search):
        """direction='inbound' excludes outbound emails."""
        from project.models import Project
        from user.models import User
        from integration.models import GmailEmail, GmailAccount
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin5@lfb.dev", name="Admin", username="admin5",
            role="owner", password=make_password("test"),
        )
        project = Project.objects.create(name="Dir Test", created_by=user)
        account = GmailAccount.objects.create(user=user, email="admin5@lfb.dev")

        inbound = GmailEmail.objects.create(
            gmail_account=account, message_id="<in@test>",
            subject="Inbound", sender_email="client@ext.com",
            is_outbound=False, project=project, received_at=timezone.now(),
        )
        outbound = GmailEmail.objects.create(
            gmail_account=account, message_id="<out@test>",
            subject="Outbound", sender_email="admin5@lfb.dev",
            is_outbound=True, project=project, received_at=timezone.now(),
        )

        mock_search.return_value = {
            "hits": [
                {"id": inbound.id, "subject": "Inbound", "sender_email": "client@ext.com",
                 "sender_name": "", "body_text": "", "received_at": "2026-06-18T10:00:00Z",
                 "has_attachments": False},
                {"id": outbound.id, "subject": "Outbound", "sender_email": "admin5@lfb.dev",
                 "sender_name": "", "body_text": "", "received_at": "2026-06-18T11:00:00Z",
                 "has_attachments": False},
            ],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(project_id=project.id, direction="inbound")

        subjects = [e["subject"] for e in result["emails"]]
        self.assertIn("Inbound", subjects)
        self.assertNotIn("Outbound", subjects)

    @patch("ai_agents.tools.email_tools.search_emails")
    def test_action_type_filter(self, mock_search):
        """action_type filter keeps only matching emails."""
        from project.models import Project
        from user.models import User
        from integration.models import GmailEmail, GmailAccount
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin6@lfb.dev", name="Admin", username="admin6",
            role="owner", password=make_password("test"),
        )
        project = Project.objects.create(name="Action Test", created_by=user)
        account = GmailAccount.objects.create(user=user, email="admin6@lfb.dev")

        actionable = GmailEmail.objects.create(
            gmail_account=account, message_id="<act@test>",
            subject="Action needed", sender_email="c@ext.com",
            action_type="actionable", project=project, received_at=timezone.now(),
        )
        info = GmailEmail.objects.create(
            gmail_account=account, message_id="<info@test>",
            subject="FYI", sender_email="c@ext.com",
            action_type="informational", project=project, received_at=timezone.now(),
        )

        mock_search.return_value = {
            "hits": [
                {"id": actionable.id, "subject": "Action needed", "sender_email": "c@ext.com",
                 "sender_name": "", "body_text": "", "received_at": "2026-06-18T10:00:00Z",
                 "has_attachments": False},
                {"id": info.id, "subject": "FYI", "sender_email": "c@ext.com",
                 "sender_name": "", "body_text": "", "received_at": "2026-06-18T11:00:00Z",
                 "has_attachments": False},
            ],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(project_id=project.id, action_type="actionable")

        self.assertEqual(result["showing"], 1)
        self.assertEqual(result["emails"][0]["subject"], "Action needed")
```

- [ ] **Step 2: Run all tests**

Run: `MEILI_MASTER_KEY=test python manage.py test ai_agents.tests.test_search_project_emails -v2`
Expected: 7 tests PASS

- [ ] **Step 3: Commit**

```bash
git add ai_agents/tests/test_search_project_emails.py
git commit -m "test: add post-filter tests (date, direction, action_type)"
```

---

### Task 4: Write enrichment and edge case tests

**Files:**
- Modify: `ai_agents/tests/test_search_project_emails.py`

- [ ] **Step 1: Add badge enrichment + truncation + ORM fallback tests**

Append to `SearchProjectEmailsToolTest` class:

```python
    @patch("ai_agents.tools.email_tools.search_emails")
    def test_badge_enrichment(self, mock_search):
        """Badge counts and linked task IDs appear in results."""
        from project.models import Project
        from user.models import User
        from integration.models import GmailEmail, GmailAccount
        from ai_agents.models import ActionItemBadge
        from django.contrib.auth.hashers import make_password
        from django.contrib.contenttypes.models import ContentType

        user = User.objects.create(
            email="admin7@lfb.dev", name="Admin", username="admin7",
            role="owner", password=make_password("test"),
        )
        project = Project.objects.create(name="Badge Test", created_by=user)
        account = GmailAccount.objects.create(user=user, email="admin7@lfb.dev")

        email_obj = GmailEmail.objects.create(
            gmail_account=account, message_id="<badge@test>",
            subject="Badge email", sender_email="c@ext.com",
            project=project, received_at=timezone.now(),
            action_type="actionable",
        )

        ct = ContentType.objects.get_for_model(User)
        ActionItemBadge.objects.create(
            source="email",
            source_email=email_obj,
            title="Review order",
            action_status="pending",
            content_type=ct,
            object_id=user.id,
        )
        ActionItemBadge.objects.create(
            source="email",
            source_email=email_obj,
            title="Confirm delivery",
            action_status="accepted",
            content_type=ct,
            object_id=user.id,
        )

        mock_search.return_value = {
            "hits": [
                {"id": email_obj.id, "subject": "Badge email", "sender_email": "c@ext.com",
                 "sender_name": "", "body_text": "", "received_at": "2026-06-18T10:00:00Z",
                 "has_attachments": False},
            ],
            "estimatedTotalHits": 1,
        }

        result = self.tool._run(project_id=project.id)

        badges = result["emails"][0]["badges"]
        self.assertEqual(badges["total"], 2)
        self.assertEqual(badges.get("pending", 0), 1)
        self.assertEqual(badges.get("accepted", 0), 1)

    def test_orm_fallback_when_meilisearch_down(self):
        """When Meilisearch raises, tool falls back to ORM search."""
        from project.models import Project
        from user.models import User
        from integration.models import GmailEmail, GmailAccount
        from django.contrib.auth.hashers import make_password

        user = User.objects.create(
            email="admin8@lfb.dev", name="Admin", username="admin8",
            role="owner", password=make_password("test"),
        )
        project = Project.objects.create(name="Fallback Test", created_by=user)
        account = GmailAccount.objects.create(user=user, email="admin8@lfb.dev")

        GmailEmail.objects.create(
            gmail_account=account, message_id="<fb@test>",
            subject="Invoice attached", sender_email="c@ext.com",
            body_text="Please find the invoice attached.",
            project=project, received_at=timezone.now(),
        )

        with patch("ai_agents.tools.email_tools.search_emails", side_effect=Exception("Meilisearch down")):
            result = self.tool._run(project_id=project.id, query="invoice")

        self.assertNotIn("error", result)
        self.assertEqual(result["showing"], 1)
        self.assertEqual(result["emails"][0]["subject"], "Invoice attached")

    def test_truncation_on_large_result(self):
        """Results exceeding 2K chars get truncated."""
        tool = SearchProjectEmailsTool()
        large_result = {
            "project_id": 1,
            "project_name": "Test",
            "query": "",
            "total_hits": 20,
            "showing": 20,
            "emails": [
                {
                    "email_id": i,
                    "subject": f"Email {i} with a long subject line for testing",
                    "sender_email": "sender@example.com",
                    "sender_name": "Sender Name",
                    "received_at": "2026-06-18T10:00:00Z",
                    "direction": "inbound",
                    "snippet": "x" * 200,
                    "ai_summary": "A detailed AI summary of the email content " * 3,
                    "action_type": "actionable",
                    "routing_status": "auto_routed",
                    "has_attachments": True,
                    "attachments": [{"filename": "file.pdf", "asset_id": 1,
                                     "mime_type": "application/pdf", "size_human": "1 MB",
                                     "file_url": "https://example.com/file.pdf"}],
                    "badges": {"total": 2, "pending": 1, "accepted": 1},
                    "linked_task_ids": [1, 2, 3],
                }
                for i in range(20)
            ],
        }

        self.assertTrue(tool._result_too_large(large_result))
        truncated = tool._truncate_result(large_result)
        self.assertTrue(truncated.get("truncated"))
        for email in truncated["emails"]:
            self.assertEqual(email["attachments"], [])
            self.assertIn("attachments_count", email)
            self.assertNotIn("ai_summary", email)

    def test_in_date_range_helper(self):
        """_in_date_range correctly filters dates."""
        tool = SearchProjectEmailsTool()

        self.assertTrue(tool._in_date_range("2026-06-15T10:00:00Z", None, None))
        self.assertTrue(tool._in_date_range("2026-06-15T10:00:00Z", "2026-06-10", "2026-06-20"))
        self.assertFalse(tool._in_date_range("2026-06-05T10:00:00Z", "2026-06-10", None))
        self.assertFalse(tool._in_date_range("2026-06-25T10:00:00Z", None, "2026-06-20"))
        self.assertTrue(tool._in_date_range("", None, None))
        self.assertFalse(tool._in_date_range("", "2026-06-10", None))
```

- [ ] **Step 2: Run all tests**

Run: `MEILI_MASTER_KEY=test python manage.py test ai_agents.tests.test_search_project_emails -v2`
Expected: 11 tests PASS

- [ ] **Step 3: Commit**

```bash
git add ai_agents/tests/test_search_project_emails.py
git commit -m "test: add enrichment, fallback, truncation, date range tests"
```

---

### Task 5: Register tool on agents and export

**Files:**
- Modify: `ai_agents/tools/__init__.py:125-136`
- Modify: `ai_agents/tools/__init__.py:377-386` (`__all__` list)
- Modify: `ai_agents/agents/email_analysis_agent.py:83-99`
- Modify: `ai_agents/agents/project_management_agent.py:135-169`

- [ ] **Step 1: Add import to `__init__.py`**

In `ai_agents/tools/__init__.py`, change the email_tools import block (lines 125-136):

```python
from .email_tools import (
    SearchEmailsTool,
    GetEmailDetailTool,
    GetEmailThreadTool,
    SearchEmailAttachmentsTool,
    GetEmailsByProjectTool,
    GetEmailsByClientTool,
    GetAttachmentContentTool,
    PrepareProjectFromEmailTool,
    LinkSenderToClientTool,
    LinkSenderToProjectTool,
    SearchProjectEmailsTool,
)
```

- [ ] **Step 2: Add to `__all__` list**

In `ai_agents/tools/__init__.py`, add `"SearchProjectEmailsTool",` after `"LinkSenderToProjectTool",` in the `__all__` list (around line 386).

- [ ] **Step 3: Register on EmailAnalysisAgent**

In `ai_agents/agents/email_analysis_agent.py`, add to `_get_tools()` (after `GetEmailsByProjectTool()`, line 95):

```python
            SearchProjectEmailsTool(),
```

And add the import at the top of the `_get_tools` method or at file top:

```python
from ai_agents.tools.email_tools import SearchProjectEmailsTool
```

Or if imports come from the tools package, add to the existing import.

- [ ] **Step 4: Register on ProjectManagementAgent**

In `ai_agents/agents/project_management_agent.py`, add `SearchProjectEmailsTool()` in the `_get_tools()` method. Place it after the badge tools block (around line 169). Add the import:

```python
from ai_agents.tools.email_tools import SearchProjectEmailsTool
```

- [ ] **Step 5: Verify imports work**

Run: `python -c "from ai_agents.tools import SearchProjectEmailsTool; print('OK')"`
Expected: `OK`

- [ ] **Step 6: Run all tests to confirm nothing broke**

Run: `MEILI_MASTER_KEY=test python manage.py test ai_agents.tests.test_search_project_emails -v2`
Expected: 11 tests PASS

- [ ] **Step 7: Commit**

```bash
git add ai_agents/tools/__init__.py ai_agents/agents/email_analysis_agent.py ai_agents/agents/project_management_agent.py
git commit -m "feat: register SearchProjectEmailsTool on email + project agents"
```

---

### Task 6: Update memory bank

**Files:**
- Modify: `memory-bank/activeContext.md`
- Modify: `memory-bank/progress.md`
- Modify: `memory-bank/systemPatterns.md`

- [ ] **Step 1: Update activeContext.md**

Add Phase 4.3 completion entry. Update owner focus line to reflect Phase 4.3 done.

- [ ] **Step 2: Update progress.md**

Mark Phase 4.3 as DONE in the pipeline table. Add a section under "What works" for SearchProjectEmailsTool.

- [ ] **Step 3: Update systemPatterns.md**

Add `SearchProjectEmailsTool` to the email pipeline section with file locations.

- [ ] **Step 4: Commit**

```bash
git add memory-bank/activeContext.md memory-bank/progress.md memory-bank/systemPatterns.md
git commit -m "docs: update memory bank for Phase 4.3 completion"
```

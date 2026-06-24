"""
Email Management Tools for AI Agents.

Provides tools for:
- Searching emails via Meilisearch (full-text + hybrid)
- Getting email details from DB
- Getting email threads
- Searching email attachments
- Linking senders to clients/projects
"""

import json
from datetime import datetime, date
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async


# =============================================================================
# SHARED HELPERS
# =============================================================================


def _format_size(size_bytes: int) -> str:
    """Format bytes as human-readable string."""
    if not size_bytes:
        return ""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _get_asset_url_map(asset_ids: list) -> dict:
    """Fetch Asset S3/storage file URLs. Returns {asset_id: url}."""
    if not asset_ids:
        return {}
    from library.models import Asset
    try:
        assets = Asset.objects.filter(id__in=asset_ids, is_active=True).only("id", "file")
        return {a.id: a.file.url for a in assets if a.file}
    except Exception:
        return {}


def _format_attachment(att: dict, asset_url_map: dict) -> dict:
    """Format a single attachment metadata dict for display."""
    asset_id = att.get("asset_id")
    # Prefer the S3 URL from the Asset model; fall back to stored file_url
    file_url = asset_url_map.get(asset_id) or att.get("file_url", "")
    return {
        "filename": att.get("filename", ""),
        "asset_id": asset_id,
        "mime_type": att.get("mime_type", ""),
        "size_human": _format_size(att.get("size", 0)),
        "file_url": file_url,
    }


# =============================================================================
# SEARCH & QUERY TOOLS
# =============================================================================


class SearchEmailsInput(BaseModel):
    query: str = Field(
        default="",
        description="General search query (subject, body content). Leave empty if using sender_name or client_name alone.",
    )
    client_id: Optional[int] = Field(default=None, description="Filter by client ID (exact)")
    project_id: Optional[int] = Field(default=None, description="Filter by project ID (exact)")
    sender_email: Optional[str] = Field(default=None, description="Filter by exact sender email address")
    sender_name: Optional[str] = Field(
        default=None,
        description="Search emails by sender name (partial/full name match). Searches across all emails from this sender.",
    )
    client_name: Optional[str] = Field(
        default=None,
        description="Filter emails by client name (auto-resolves name → client_id). Use instead of client_id when you only have the name.",
    )
    limit: int = Field(default=10, description="Maximum results (default 10)")


class SearchEmailsTool(BaseTool):
    """Search emails via Meilisearch with full-text + optional hybrid search."""

    name: str = "search_emails"
    description: str = (
        "Search email messages. Supports multiple ways to narrow results:\n"
        "- query: general text search (subject, body)\n"
        "- sender_name: search by sender's name (partial match OK)\n"
        "- sender_email: filter by exact sender email address\n"
        "- client_name: find emails from a client by name (auto-looks up client_id)\n"
        "- client_id: filter by known client ID\n"
        "- project_id: filter by known project ID\n"
        "All filters are optional and combinable."
    )
    args_schema: Type[BaseModel] = SearchEmailsInput

    def _run(
        self,
        query: str = "",
        client_id: Optional[int] = None,
        project_id: Optional[int] = None,
        sender_email: Optional[str] = None,
        sender_name: Optional[str] = None,
        client_name: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._search_sync(
            query, client_id, project_id, sender_email, sender_name, client_name, min(limit, 20)
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _resolve_client_id(self, client_name: str) -> tuple[Optional[int], str]:
        """
        Resolve client_name → client_id via DB lookup.

        Returns (client_id, resolved_name) or (None, "") if not found.
        When multiple clients match, returns the first one and notes the ambiguity.
        """
        from user.models import User
        from user.constants import UserRoleChoices
        from django.db.models import Q

        matches = list(
            User.objects.filter(
                role=UserRoleChoices.CLIENT,
                is_active=True,
            )
            .filter(
                Q(name__icontains=client_name)
                | Q(client_profile__company_name__icontains=client_name)
            )
            .select_related("client_profile")
            .values("id", "name")[:5]
        )

        if not matches:
            return None, ""
        return matches[0]["id"], matches[0]["name"]

    def _search_sync(
        self,
        query: str,
        client_id: Optional[int],
        project_id: Optional[int],
        sender_email: Optional[str],
        sender_name: Optional[str],
        client_name: Optional[str],
        limit: int,
    ) -> Dict[str, Any]:
        from integration.search import search_emails

        resolved_client_name = ""

        # --- Resolve client_name → client_id ---
        if client_name and not client_id:
            client_id, resolved_client_name = self._resolve_client_id(client_name)
            if not client_id:
                return {
                    "error": f"No client found matching '{client_name}'. Try a different name or use client_id directly.",
                    "query": query,
                }

        # --- Build Meilisearch filters ---
        filters = {}
        if client_id:
            filters["client_id"] = client_id
        if project_id:
            filters["project_id"] = project_id
        if sender_email:
            filters["sender_email"] = sender_email

        # --- Build effective search query ---
        # sender_name is a searchable attribute in Meilisearch (not filterable),
        # so we include it as part of the query for full-text matching.
        effective_query = query.strip()
        if sender_name:
            # Prepend sender_name so Meilisearch ranks sender matches first
            effective_query = f"{sender_name} {effective_query}".strip()

        # Meilisearch requires a non-empty query for hybrid search
        if not effective_query:
            effective_query = " "

        try:
            result = search_emails(
                query=effective_query,
                limit=limit,
                enable_ai_search=bool(query),   # only enable AI/hybrid when semantic query present
                filter=filters,
            )

            hits = result.get("hits", [])

            # If searching by sender_name, post-filter to only keep hits where sender matches
            if sender_name:
                sender_lower = sender_name.lower()
                hits = [
                    h for h in hits
                    if sender_lower in (h.get("sender_name") or "").lower()
                    or sender_lower in (h.get("sender_email") or "").lower()
                ]

            # Enrich emails that have attachments with full metadata + S3 URLs
            email_ids_with_attachments = [h.get("id") for h in hits if h.get("has_attachments")]
            attachments_by_email: dict = {}
            all_asset_ids: list = []
            if email_ids_with_attachments:
                from integration.models import GmailEmail as GmailEmailModel
                for em in GmailEmailModel.objects.filter(
                    id__in=email_ids_with_attachments, is_active=True
                ).only("id", "attachments_metadata"):
                    meta = em.attachments_metadata or []
                    attachments_by_email[em.id] = meta
                    all_asset_ids.extend(a["asset_id"] for a in meta if a.get("asset_id"))

            asset_url_map = _get_asset_url_map(all_asset_ids)

            emails_list = []
            for h in hits:
                email_id = h.get("id")
                att_meta = attachments_by_email.get(email_id, [])
                emails_list.append({
                    "email_id": email_id,
                    "subject": h.get("subject", ""),
                    "sender_email": h.get("sender_email", ""),
                    "sender_name": h.get("sender_name", ""),
                    "client_name": h.get("client_name", ""),
                    "project_name": h.get("project_name", ""),
                    "received_at": h.get("received_at", ""),
                    "has_attachments": h.get("has_attachments", False),
                    "snippet": (h.get("body_text", "") or "")[:200],
                    "attachments": [_format_attachment(att, asset_url_map) for att in att_meta],
                })

            response = {
                "query": effective_query,
                "total_hits": result.get("estimatedTotalHits", 0),
                "showing": len(emails_list),
                "emails": emails_list,
            }

            # Surface resolution info so the agent can confirm to the user
            if resolved_client_name:
                response["resolved_client"] = {"id": client_id, "name": resolved_client_name}
            if sender_name:
                response["filter_sender_name"] = sender_name

            return response

        except Exception as e:
            return {"error": f"Search failed: {str(e)}"}


class GetEmailDetailInput(BaseModel):
    email_id: int = Field(description="ID of the email to retrieve")


class GetEmailDetailTool(BaseTool):
    """Get full email content from database by ID."""

    name: str = "get_email_detail"
    description: str = """
    Get full email content by ID including body, subject, sender, thread info, attachments.
    Use this after finding an email via search to get its full content.
    """
    args_schema: Type[BaseModel] = GetEmailDetailInput

    def _run(self, email_id: int) -> Dict[str, Any]:
        return self._get_detail_sync(email_id)

    async def _arun(self, email_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_detail_sync)(email_id)

    def _get_detail_sync(self, email_id: int) -> Dict[str, Any]:
        from integration.models import GmailEmail

        try:
            email = GmailEmail.objects.select_related(
                "client", "project", "email_thread",
            ).get(id=email_id, is_active=True)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email with ID {email_id} not found"}

        # Enrich attachments with S3 URLs from Asset model
        raw_attachments = email.attachments_metadata or []
        asset_ids = [a.get("asset_id") for a in raw_attachments if a.get("asset_id")]
        asset_url_map = _get_asset_url_map(asset_ids)
        formatted_attachments = [_format_attachment(att, asset_url_map) for att in raw_attachments]

        return {
            "id": email.id,
            "subject": email.subject,
            "sender_email": email.sender_email,
            "sender_name": email.sender_name,
            "body_text": email.body_text or "",
            "received_at": email.received_at.isoformat() if email.received_at else None,
            "thread_id": email.thread_id,
            "message_id": email.message_id,
            "client": {"id": email.client.id, "name": email.client.name} if email.client else None,
            "project": {"id": email.project.id, "name": email.project.name} if email.project else None,
            "attachments_count": email.attachments_count,
            "attachments": formatted_attachments,
            "is_processed_by_ai": email.is_processed_by_ai,
        }


class GetEmailThreadInput(BaseModel):
    thread_id: Optional[str] = Field(default=None, description="Gmail thread ID")
    email_id: Optional[int] = Field(default=None, description="Email ID to find thread for")


class GetEmailThreadTool(BaseTool):
    """Get all emails in a thread, ordered chronologically."""

    name: str = "get_email_thread"
    description: str = """
    Get all emails in a conversation thread.
    Provide either thread_id (Gmail thread ID) or email_id (to find its thread).
    Returns ordered list of emails in the thread.
    """
    args_schema: Type[BaseModel] = GetEmailThreadInput

    def _run(
        self,
        thread_id: Optional[str] = None,
        email_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._get_thread_sync(thread_id, email_id)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _get_thread_sync(
        self,
        thread_id: Optional[str],
        email_id: Optional[int],
    ) -> Dict[str, Any]:
        from integration.models import GmailEmail, EmailThread

        if email_id and not thread_id:
            try:
                email = GmailEmail.objects.get(id=email_id, is_active=True)
                thread_id = email.thread_id
            except GmailEmail.DoesNotExist:
                return {"error": f"Email {email_id} not found"}

        if not thread_id:
            return {"error": "Provide either thread_id or email_id"}

        # Get thread metadata
        thread = EmailThread.objects.filter(gmail_thread_id=thread_id).first()

        # Get all emails in thread
        emails = GmailEmail.objects.filter(
            thread_id=thread_id,
            is_active=True,
        ).order_by("received_at")

        email_list = []
        for e in emails:
            email_list.append({
                "email_id": e.id,   # DB primary key — use this for get_email_detail
                "sender_email": e.sender_email,
                "sender_name": e.sender_name,
                "subject": e.subject,
                "body_preview": (e.body_text or "")[:300],
                "received_at": e.received_at.isoformat() if e.received_at else None,
                "attachments_count": e.attachments_count,
            })

        result = {
            "thread_id": thread_id,
            "message_count": len(email_list),
            "emails": email_list,
        }

        if thread:
            result["subject"] = thread.subject
            result["client"] = {"id": thread.client.id, "name": thread.client.name} if thread.client else None
            result["project"] = {"id": thread.project.id, "name": thread.project.name} if thread.project else None
            result["participants"] = thread.participants or []

        return result


class SearchEmailAttachmentsInput(BaseModel):
    query: str = Field(description="Search query for attachments")
    project_id: Optional[int] = Field(default=None, description="Filter by project ID")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    limit: int = Field(default=10, description="Maximum results")


class SearchEmailAttachmentsTool(BaseTool):
    """Search email attachments in Meilisearch library_assets index."""

    name: str = "search_email_attachments"
    description: str = """
    Search for email attachments stored in the asset library.
    Returns matching files with file info and links.
    Optionally filter by project_id or client_id (resolve names to IDs first).
    """
    args_schema: Type[BaseModel] = SearchEmailAttachmentsInput

    def _run(
        self,
        query: str,
        project_id: Optional[int] = None,
        client_id: Optional[int] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._search_sync(query, project_id, client_id, min(limit, 20))

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _search_sync(
        self,
        query: str,
        project_id: Optional[int],
        client_id: Optional[int],
        limit: int,
    ) -> Dict[str, Any]:
        from library.ai.meilisearch import search_documents

        filters = {"asset_type": "email_attachment"}
        if project_id:
            filters["project_id"] = project_id
        if client_id:
            filters["client_id"] = client_id

        try:
            result = search_documents(
                query=query,
                limit=limit,
                enable_ai_search=True,
                filter=filters,
            )

            hits = result.get("hits", [])
            return {
                "query": query,
                "total_hits": result.get("estimatedTotalHits", 0),
                "attachments": [
                    {
                        "asset_id": h.get("id"),
                        "filename": h.get("name", ""),
                        "file_url": h.get("file", ""),
                        "file_type": h.get("file_type", ""),
                        "size_human": h.get("file_size", ""),
                        "description": h.get("description", ""),
                        "tags": h.get("tags", []),
                    }
                    for h in hits
                ],
            }
        except Exception as e:
            return {"error": f"Attachment search failed: {str(e)}"}


# =============================================================================
# WRITE TOOLS (HITL)
# =============================================================================


class LinkSenderToClientInput(BaseModel):
    sender_email: str = Field(description="Sender email address to link")
    client_id: int = Field(description="Client ID to link the sender to")


class LinkSenderToClientTool(BaseTool):
    """Create or update a sender-to-client mapping."""

    name: str = "link_sender_to_client"
    description: str = """
    Link a sender email address to a client.
    Future emails from this sender will be auto-linked to the client.
    Use when user asks to associate a sender with a client.
    """
    args_schema: Type[BaseModel] = LinkSenderToClientInput

    def _run(self, sender_email: str, client_id: int) -> Dict[str, Any]:
        return self._link_sync(sender_email, client_id)

    async def _arun(self, sender_email: str, client_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._link_sync)(sender_email, client_id)

    def _link_sync(self, sender_email: str, client_id: int) -> Dict[str, Any]:
        from integration.models import SenderClientMapping
        from user.models import User
        from user.constants import UserRoleChoices

        try:
            client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
        except User.DoesNotExist:
            return {"error": f"Client with ID {client_id} not found"}

        mapping, created = SenderClientMapping.objects.update_or_create(
            sender_email=sender_email.lower(),
            defaults={
                "client": client,
                "is_auto_mapped": False,
                "is_active": True,
            }
        )

        return {
            "success": True,
            "action": "created" if created else "updated",
            "sender_email": sender_email,
            "client_id": client.id,
            "client_name": client.name,
            "message": f"Linked {sender_email} to client {client.name}",
        }


class GetEmailsByProjectInput(BaseModel):
    project_id: int = Field(description="Project ID to list emails for")
    limit: int = Field(default=20, description="Maximum emails to return (default 20)")


class GetEmailsByProjectTool(BaseTool):
    """List recent emails for a specific project."""

    name: str = "get_emails_by_project"
    description: str = """
    List recent emails linked to a specific project.
    Returns emails ordered by date (newest first) with subject, sender, and date.
    Use when user asks "show emails for project X" or "recent emails on project X".
    """
    args_schema: Type[BaseModel] = GetEmailsByProjectInput

    def _run(self, project_id: int, limit: int = 20) -> Dict[str, Any]:
        return self._query_sync(project_id, min(limit, 50))

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _query_sync(self, project_id: int, limit: int) -> Dict[str, Any]:
        from integration.models import GmailEmail
        from project.models import Project

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}

        emails = GmailEmail.objects.filter(
            project_id=project_id,
            is_active=True,
        ).order_by("-received_at")[:limit]

        emails_list = list(emails)

        # Collect all asset IDs for batch URL lookup
        all_asset_ids = []
        for e in emails_list:
            for att in (e.attachments_metadata or []):
                if att.get("asset_id"):
                    all_asset_ids.append(att["asset_id"])
        asset_url_map = _get_asset_url_map(all_asset_ids)

        return {
            "project_id": project.id,
            "project_name": project.name,
            "total": len(emails_list),
            "emails": [
                {
                    "email_id": e.id,
                    "subject": e.subject,
                    "sender_email": e.sender_email,
                    "sender_name": e.sender_name,
                    "received_at": e.received_at.isoformat() if e.received_at else None,
                    "has_attachments": e.attachments_count > 0,
                    "snippet": (e.body_text or "")[:200],
                    "attachments": [
                        _format_attachment(att, asset_url_map)
                        for att in (e.attachments_metadata or [])
                    ],
                }
                for e in emails_list
            ],
        }


class GetEmailsByClientInput(BaseModel):
    client_id: int = Field(description="Client ID to list emails for")
    limit: int = Field(default=20, description="Maximum emails to return (default 20)")


class GetEmailsByClientTool(BaseTool):
    """List recent emails for a specific client."""

    name: str = "get_emails_by_client"
    description: str = """
    List recent emails linked to a specific client.
    Returns emails ordered by date (newest first) with subject, sender, and date.
    Use when user asks "show emails for client X" or "recent emails from client X".
    """
    args_schema: Type[BaseModel] = GetEmailsByClientInput

    def _run(self, client_id: int, limit: int = 20) -> Dict[str, Any]:
        return self._query_sync(client_id, min(limit, 50))

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _query_sync(self, client_id: int, limit: int) -> Dict[str, Any]:
        from integration.models import GmailEmail
        from user.models import User

        try:
            client = User.objects.get(id=client_id)
        except User.DoesNotExist:
            return {"error": f"Client with ID {client_id} not found"}

        emails = GmailEmail.objects.filter(
            client_id=client_id,
            is_active=True,
        ).order_by("-received_at")[:limit]

        emails_list = list(emails.select_related("project"))

        # Collect all asset IDs for batch URL lookup
        all_asset_ids = []
        for e in emails_list:
            for att in (e.attachments_metadata or []):
                if att.get("asset_id"):
                    all_asset_ids.append(att["asset_id"])
        asset_url_map = _get_asset_url_map(all_asset_ids)

        return {
            "client_id": client.id,
            "client_name": client.name,
            "total": len(emails_list),
            "emails": [
                {
                    "email_id": e.id,
                    "subject": e.subject,
                    "sender_email": e.sender_email,
                    "sender_name": e.sender_name,
                    "received_at": e.received_at.isoformat() if e.received_at else None,
                    "has_attachments": e.attachments_count > 0,
                    "project_name": e.project.name if e.project else None,
                    "snippet": (e.body_text or "")[:200],
                    "attachments": [
                        _format_attachment(att, asset_url_map)
                        for att in (e.attachments_metadata or [])
                    ],
                }
                for e in emails_list
            ],
        }


class SearchProjectEmailsInput(BaseModel):
    project_id: int = Field(description="Project ID to scope the search to")
    query: str = Field(default="", description="Full-text search query (subject, body)")
    date_from: Optional[str] = Field(
        default=None, description="Filter emails from this date (YYYY-MM-DD, inclusive)"
    )
    date_to: Optional[str] = Field(
        default=None, description="Filter emails up to this date (YYYY-MM-DD, inclusive)"
    )
    direction: str = Field(
        default="all",
        description="Filter by direction: 'inbound', 'outbound', or 'all'",
    )
    action_type: Optional[str] = Field(
        default=None,
        description="Filter by action type: 'actionable', 'informational', 'no_action'",
    )
    limit: int = Field(default=10, description="Maximum results (default 10, max 20)")


class SearchProjectEmailsTool(BaseTool):
    """Search emails scoped to a project with Meilisearch + ORM enrichment."""

    name: str = "search_project_emails"
    description: str = (
        "Search emails for a specific project using full-text search and optional filters.\n"
        "Returns enriched results with AI summaries, action types, badge counts, and linked tasks.\n"
        "Filters available: date_from/date_to (YYYY-MM-DD), direction (inbound/outbound/all),\n"
        "action_type (actionable/informational/no_action), limit (max 20).\n"
        "Use when user asks to search or find emails within a specific project."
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
            project_id=project_id,
            query=query,
            date_from=date_from,
            date_to=date_to,
            direction=direction,
            action_type=action_type,
            limit=min(limit, 20),
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    # ------------------------------------------------------------------
    # Core search
    # ------------------------------------------------------------------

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

        # 1. Validate project
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}

        # 2. Fetch hits from Meilisearch (fallback to ORM)
        hits = self._fetch_hits(project_id=project_id, query=query, limit=limit)

        # 3. Enrich from ORM
        email_ids = [h["id"] for h in hits if h.get("id")]
        enriched_map = self._enrich_from_orm(email_ids)

        # 4. Build enriched email objects
        emails_raw = []
        for h in hits:
            email_id = h.get("id")
            if not email_id:
                continue
            orm_data = enriched_map.get(email_id, {})
            received_at_str = orm_data.get("received_at") or h.get("received_at") or ""
            if hasattr(received_at_str, "isoformat"):
                received_at_str = received_at_str.isoformat()

            # All asset IDs for this email
            att_meta = orm_data.get("attachments_metadata") or []
            asset_ids = [a["asset_id"] for a in att_meta if a.get("asset_id")]
            asset_url_map = _get_asset_url_map(asset_ids)

            emails_raw.append({
                "email_id": email_id,
                "subject": h.get("subject", ""),
                "sender_email": h.get("sender_email", ""),
                "sender_name": h.get("sender_name", ""),
                "received_at": received_at_str,
                "direction": "outbound" if orm_data.get("is_outbound") else "inbound",
                "snippet": (h.get("body_text", "") or "")[:200],
                "ai_summary": orm_data.get("ai_summary", ""),
                "action_type": orm_data.get("action_type", ""),
                "routing_status": orm_data.get("routing_status", ""),
                "has_attachments": bool(att_meta),
                "attachments": [_format_attachment(att, asset_url_map) for att in att_meta],
                "badges": orm_data.get("badges", {"total": 0}),
                "linked_task_ids": orm_data.get("linked_task_ids", []),
            })

        # 5. Post-filter in Python
        if direction != "all":
            want_outbound = direction == "outbound"
            emails_raw = [e for e in emails_raw if (e["direction"] == "outbound") == want_outbound]

        if action_type:
            emails_raw = [e for e in emails_raw if e["action_type"] == action_type]

        if date_from or date_to:
            emails_raw = [
                e for e in emails_raw
                if self._in_date_range(e["received_at"], date_from, date_to)
            ]

        # 6. Build response
        response = {
            "project_id": project.id,
            "project_name": project.name,
            "query": query,
            "total": len(emails_raw),
            "emails": emails_raw,
        }

        # 7. Truncate if too large
        if self._result_too_large(response):
            response = self._truncate_response(response)

        return response

    # ------------------------------------------------------------------
    # Meilisearch fetch with ORM fallback
    # ------------------------------------------------------------------

    def _fetch_hits(self, project_id: int, query: str, limit: int) -> List[Dict]:
        from integration.search import search_emails

        effective_query = query.strip() or " "
        try:
            result = search_emails(
                query=effective_query,
                limit=limit,
                enable_ai_search=bool(query.strip()),
                filter={"project_id": project_id},
            )
            return result.get("hits", [])
        except Exception:
            return self._orm_fallback(project_id=project_id, query=query, limit=limit)

    def _orm_fallback(self, project_id: int, query: str, limit: int) -> List[Dict]:
        """Query GmailEmail ORM when Meilisearch is unavailable."""
        from integration.models import GmailEmail
        from django.db.models import Q

        qs = GmailEmail.objects.filter(project_id=project_id, is_active=True)
        if query.strip():
            qs = qs.filter(
                Q(subject__icontains=query) | Q(body_text__icontains=query)
            )
        qs = qs.order_by("-received_at")[:limit]

        hits = []
        for e in qs:
            hits.append({
                "id": e.id,
                "subject": e.subject or "",
                "sender_email": e.sender_email or "",
                "sender_name": e.sender_name or "",
                "received_at": e.received_at.isoformat() if e.received_at else "",
                "has_attachments": (e.attachments_count or 0) > 0,
                "body_text": (e.body_text or "")[:200],
            })
        return hits

    # ------------------------------------------------------------------
    # ORM enrichment
    # ------------------------------------------------------------------

    def _enrich_from_orm(self, email_ids: List[int]) -> Dict[int, Dict]:
        """Batch-fetch ORM fields + badge counts for given email IDs."""
        if not email_ids:
            return {}

        from integration.models import GmailEmail
        from ai_agents.models import ActionItemBadge
        from django.db.models import Count, Q

        emails = GmailEmail.objects.filter(id__in=email_ids, is_active=True).only(
            "id",
            "ai_summary",
            "action_type",
            "routing_status",
            "is_outbound",
            "received_at",
            "attachments_metadata",
            "attachments_count",
        )

        result: Dict[int, Dict] = {}
        for e in emails:
            result[e.id] = {
                "ai_summary": e.ai_summary or "",
                "action_type": e.action_type or "",
                "routing_status": e.routing_status or "",
                "is_outbound": e.is_outbound,
                "received_at": e.received_at,
                "attachments_metadata": e.attachments_metadata or [],
                "badges": {"total": 0},
                "linked_task_ids": [],
            }

        # Badge counts per email
        badge_qs = (
            ActionItemBadge.objects.filter(source_email_id__in=email_ids)
            .values("source_email_id", "action_status")
            .annotate(cnt=Count("id"))
        )
        badge_totals: Dict[int, Dict] = {}
        for row in badge_qs:
            eid = row["source_email_id"]
            if eid not in badge_totals:
                badge_totals[eid] = {"total": 0}
            badge_totals[eid][row["action_status"]] = row["cnt"]
            badge_totals[eid]["total"] += row["cnt"]

        # Linked task IDs per email
        task_qs = (
            ActionItemBadge.objects.filter(
                source_email_id__in=email_ids,
                created_task__isnull=False,
            )
            .values("source_email_id", "created_task_id")
        )
        task_ids_by_email: Dict[int, List[int]] = {}
        for row in task_qs:
            eid = row["source_email_id"]
            task_ids_by_email.setdefault(eid, []).append(row["created_task_id"])

        for eid in result:
            if eid in badge_totals:
                result[eid]["badges"] = badge_totals[eid]
            if eid in task_ids_by_email:
                result[eid]["linked_task_ids"] = task_ids_by_email[eid]

        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _in_date_range(received_at_str: str, date_from: Optional[str], date_to: Optional[str]) -> bool:
        """Return True if received_at falls within [date_from, date_to]."""
        if not received_at_str:
            return True
        try:
            # Parse ISO datetime (with or without timezone)
            dt_str = received_at_str[:10]  # "YYYY-MM-DD"
            dt = datetime.strptime(dt_str, "%Y-%m-%d").date()
            if date_from:
                df = datetime.strptime(date_from, "%Y-%m-%d").date()
                if dt < df:
                    return False
            if date_to:
                dt_end = datetime.strptime(date_to, "%Y-%m-%d").date()
                if dt > dt_end:
                    return False
            return True
        except (ValueError, TypeError):
            return True

    @staticmethod
    def _result_too_large(response: Dict) -> bool:
        return len(json.dumps(response)) > 2000

    @staticmethod
    def _truncate_response(response: Dict) -> Dict:
        """Truncate large responses: shorten snippets, drop attachment details, drop ai_summary."""
        emails = response.get("emails", [])
        for e in emails:
            e["snippet"] = (e.get("snippet") or "")[:80]
            e["ai_summary"] = ""
            if e.get("attachments"):
                count = len(e["attachments"])
                e["attachments"] = []
                e["has_attachments"] = count > 0
        response["truncated"] = True
        return response


class GetAttachmentContentInput(BaseModel):
    asset_id: int = Field(description="Asset ID of the email attachment")


class GetAttachmentContentTool(BaseTool):
    """Get extracted text and analysis from an email attachment Asset."""

    name: str = "get_attachment_content"
    description: str = """
    Get the extracted text, description, and tags from an email attachment.
    Takes an asset_id (from email attachments_metadata or search results).
    Returns the AI-extracted content if available, or basic file info.
    Use when user asks about the content of an email attachment.
    """
    args_schema: Type[BaseModel] = GetAttachmentContentInput

    def _run(self, asset_id: int) -> Dict[str, Any]:
        return self._get_content_sync(asset_id)

    async def _arun(self, asset_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_content_sync)(asset_id)

    def _get_content_sync(self, asset_id: int) -> Dict[str, Any]:
        import json
        from library.models import Asset

        try:
            asset = Asset.objects.get(id=asset_id, is_active=True)
        except Asset.DoesNotExist:
            return {"error": f"Asset with ID {asset_id} not found"}

        # Parse details - may be JSON string from AI analysis or plain text
        details_parsed = {}
        if asset.details:
            try:
                details_parsed = json.loads(asset.details)
            except (json.JSONDecodeError, TypeError):
                details_parsed = {"raw": asset.details}

        return {
            "asset_id": asset.id,
            "filename": asset.file.name.split("/")[-1] if asset.file else "",
            "file_url": asset.file.url if asset.file else "",
            "file_type": asset.file_type,
            "asset_type": asset.asset_type,
            "tags": asset.tags or [],
            "extracted_content": details_parsed,
            "description": details_parsed.get("description", ""),
            "extracted_text": details_parsed.get("extracted_text", ""),
        }


class PrepareProjectFromEmailInput(BaseModel):
    email_id: int = Field(description="ID of the email to extract project info from")


class PrepareProjectFromEmailTool(BaseTool):
    """Extract project-relevant information from an email for project creation."""

    name: str = "prepare_project_from_email"
    description: str = """
    Read an email (and its attachment content) and extract project-relevant information:
    client, project type, requirements, deadlines, quantities, etc.
    Returns a structured brief that can be used to create a project.
    Use when user asks to create a project from an email.
    After getting results, include [DONE:route_to_project_creation] in your response
    along with the extracted brief so the supervisor routes to project creation.
    """
    args_schema: Type[BaseModel] = PrepareProjectFromEmailInput

    def _run(self, email_id: int) -> Dict[str, Any]:
        return self._extract_sync(email_id)

    async def _arun(self, email_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._extract_sync)(email_id)

    def _extract_sync(self, email_id: int) -> Dict[str, Any]:
        import json
        from integration.models import GmailEmail
        from library.models import Asset

        try:
            email = GmailEmail.objects.select_related(
                "client", "project",
            ).get(id=email_id, is_active=True)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email with ID {email_id} not found"}

        # Gather email body
        body = email.body_text or email.body_html or ""

        # Gather attachment content
        attachment_texts = []
        attachments_meta = email.attachments_metadata or []
        asset_ids = [a["asset_id"] for a in attachments_meta if a.get("asset_id")]
        if asset_ids:
            assets = Asset.objects.filter(id__in=asset_ids, is_active=True)
            for asset in assets:
                if asset.details:
                    try:
                        details = json.loads(asset.details)
                        text = details.get("extracted_text") or details.get("description", "")
                        if text:
                            attachment_texts.append(f"[{asset.file.name.split('/')[-1]}]: {text[:1000]}")
                    except (json.JSONDecodeError, TypeError):
                        pass

        return {
            "email_id": email.id,
            "subject": email.subject,
            "sender_email": email.sender_email,
            "sender_name": email.sender_name,
            "received_at": email.received_at.isoformat() if email.received_at else None,
            "client": {
                "id": email.client.id,
                "name": email.client.name,
            } if email.client else None,
            "existing_project": {
                "id": email.project.id,
                "name": email.project.name,
            } if email.project else None,
            "email_body": body[:3000],
            "attachment_content": attachment_texts,
            "brief": (
                f"Email from {email.sender_name or email.sender_email} "
                f"({email.received_at.strftime('%Y-%m-%d') if email.received_at else 'unknown date'})\n"
                f"Subject: {email.subject}\n\n"
                f"{body[:2000]}"
            ),
        }


class LinkSenderToProjectInput(BaseModel):
    sender_email: str = Field(description="Sender email address to link")
    project_id: int = Field(description="Project ID to link the sender to")


class LinkSenderToProjectTool(BaseTool):
    """Create or update a sender-to-project mapping."""

    name: str = "link_sender_to_project"
    description: str = """
    Link a sender email address to a project.
    Future emails from this sender will be auto-linked to the project.
    Use when user asks to associate a sender with a project.
    """
    args_schema: Type[BaseModel] = LinkSenderToProjectInput

    def _run(self, sender_email: str, project_id: int) -> Dict[str, Any]:
        return self._link_sync(sender_email, project_id)

    async def _arun(self, sender_email: str, project_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._link_sync)(sender_email, project_id)

    def _link_sync(self, sender_email: str, project_id: int) -> Dict[str, Any]:
        from integration.models import SenderProjectMapping
        from project.models import Project

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}

        mapping, created = SenderProjectMapping.objects.update_or_create(
            sender_email=sender_email.lower(),
            project=project,
            defaults={
                "is_active": True,
            }
        )

        return {
            "success": True,
            "action": "created" if created else "updated",
            "sender_email": sender_email,
            "project_id": project.id,
            "project_name": project.name,
            "message": f"Linked {sender_email} to project {project.name}",
        }

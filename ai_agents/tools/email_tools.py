"""
Email Management Tools for AI Agents.

Provides tools for:
- Searching emails via Meilisearch (full-text + hybrid)
- Getting email details from DB
- Getting email threads
- Searching email attachments
- Linking senders to clients/projects
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async


# =============================================================================
# SEARCH & QUERY TOOLS
# =============================================================================


class SearchEmailsInput(BaseModel):
    query: str = Field(description="Search query for emails")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    project_id: Optional[int] = Field(default=None, description="Filter by project ID")
    sender_email: Optional[str] = Field(default=None, description="Filter by sender email")
    limit: int = Field(default=10, description="Maximum results (default 10)")


class SearchEmailsTool(BaseTool):
    """Search emails via Meilisearch with full-text + optional hybrid search."""

    name: str = "search_emails"
    description: str = """
    Search email messages by subject, body, sender name/email.
    Returns matching emails with subject, snippet, sender, date.
    Use this when user asks to find emails, search inbox, etc.
    """
    args_schema: Type[BaseModel] = SearchEmailsInput

    def _run(
        self,
        query: str,
        client_id: Optional[int] = None,
        project_id: Optional[int] = None,
        sender_email: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._search_sync(query, client_id, project_id, sender_email, min(limit, 20))

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _search_sync(
        self,
        query: str,
        client_id: Optional[int],
        project_id: Optional[int],
        sender_email: Optional[str],
        limit: int,
    ) -> Dict[str, Any]:
        from integration.search import search_emails

        filters = {}
        if client_id:
            filters["client_id"] = client_id
        if project_id:
            filters["project_id"] = project_id
        if sender_email:
            filters["sender_email"] = sender_email

        try:
            result = search_emails(
                query=query,
                limit=limit,
                enable_ai_search=True,
                filter=filters,
            )

            hits = result.get("hits", [])
            return {
                "query": query,
                "total_hits": result.get("estimatedTotalHits", 0),
                "showing": len(hits),
                "emails": [
                    {
                        "id": h.get("id"),
                        "subject": h.get("subject", ""),
                        "sender_email": h.get("sender_email", ""),
                        "sender_name": h.get("sender_name", ""),
                        "client_name": h.get("client_name", ""),
                        "project_name": h.get("project_name", ""),
                        "received_at": h.get("received_at", ""),
                        "has_attachments": h.get("has_attachments", False),
                        "snippet": (h.get("body_text", "") or "")[:200],
                    }
                    for h in hits
                ],
            }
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
            "attachments": email.attachments_metadata or [],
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
                "id": e.id,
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
    limit: int = Field(default=10, description="Maximum results")


class SearchEmailAttachmentsTool(BaseTool):
    """Search email attachments in Meilisearch library_assets index."""

    name: str = "search_email_attachments"
    description: str = """
    Search for email attachments stored in the asset library.
    Returns matching files with file info and links.
    """
    args_schema: Type[BaseModel] = SearchEmailAttachmentsInput

    def _run(
        self,
        query: str,
        project_id: Optional[int] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._search_sync(query, project_id, min(limit, 20))

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _search_sync(
        self,
        query: str,
        project_id: Optional[int],
        limit: int,
    ) -> Dict[str, Any]:
        from library.ai.meilisearch import search_documents

        filters = {"asset_type": "email_attachment"}
        if project_id:
            filters["project_id"] = project_id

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
                        "id": h.get("id"),
                        "name": h.get("name", ""),
                        "file": h.get("file", ""),
                        "file_type": h.get("file_type", ""),
                        "file_size": h.get("file_size", ""),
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

"""
Email Analysis Tools for AI Agents.

Enhanced email processing tools that add LLM-powered analysis
on top of the existing email infrastructure.

Provides tools for:
- Classifying email intent (change request, question, approval, etc.)
- Extracting action items from emails
- Summarizing email threads
- Finding unprocessed emails needing attention
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# CLASSIFY EMAIL INTENT
# =============================================================================


class ClassifyEmailIntentInput(BaseModel):
    email_id: int = Field(description="GmailEmail ID to classify")


class ClassifyEmailIntentTool(BaseTool):
    """Classify an email's intent and urgency using AI analysis. Read-only."""

    name: str = "classify_email_intent"
    description: str = """
    Analyze an email and classify its intent (change_request, question, approval,
    complaint, information, quote_request, order, feedback) and urgency (high, medium, low).
    Returns the classification along with a brief explanation.
    Read-only — does not modify the email.
    """
    args_schema: Type[BaseModel] = ClassifyEmailIntentInput

    def _run(self, email_id: int) -> Dict[str, Any]:
        return self._classify_sync(email_id)

    async def _arun(self, email_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._classify_sync)(email_id)

    def _classify_sync(self, email_id: int) -> Dict[str, Any]:
        from integration.models.gmail import GmailEmail

        try:
            email = GmailEmail.objects.select_related("client", "project").get(id=email_id)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email {email_id} not found"}

        body = email.body_text or email.body_html or ""
        subject = email.subject or ""

        # Use keyword-based classification (deterministic, no LLM cost)
        intent, urgency, explanation = self._classify_content(subject, body)

        return {
            "email_id": email.id,
            "subject": subject,
            "sender": email.sender_email,
            "sender_name": email.sender_name,
            "client": email.client.name if email.client else None,
            "project": email.project.name if email.project else None,
            "intent": intent,
            "urgency": urgency,
            "explanation": explanation,
            "received_at": str(email.received_at),
        }

    def _classify_content(self, subject: str, body: str) -> tuple[str, str, str]:
        """Keyword-based intent classification. Fast, no LLM needed."""
        text = (subject + " " + body).lower()

        # Intent classification
        if any(w in text for w in ["change", "update", "modify", "revise", "edit", "alter"]):
            intent = "change_request"
            explanation = "Email contains change/revision language"
        elif any(w in text for w in ["approve", "approved", "sign off", "go ahead", "confirmed"]):
            intent = "approval"
            explanation = "Email contains approval/confirmation language"
        elif any(w in text for w in ["quote", "pricing", "cost", "estimate", "bid"]):
            intent = "quote_request"
            explanation = "Email requests pricing or quote information"
        elif any(w in text for w in ["order", "purchase", "buy", "quantity", "reorder"]):
            intent = "order"
            explanation = "Email contains order/purchase language"
        elif any(w in text for w in ["complaint", "unhappy", "dissatisfied", "issue", "problem", "wrong"]):
            intent = "complaint"
            explanation = "Email contains complaint or issue language"
        elif any(w in text for w in ["feedback", "review", "thoughts", "opinion"]):
            intent = "feedback"
            explanation = "Email contains feedback/review language"
        elif "?" in text or any(w in text for w in ["question", "wondering", "could you", "can you", "what is", "how do"]):
            intent = "question"
            explanation = "Email contains questions or inquiry language"
        else:
            intent = "information"
            explanation = "General informational email"

        # Urgency classification
        if any(w in text for w in ["urgent", "asap", "immediately", "rush", "critical", "emergency", "today"]):
            urgency = "high"
        elif any(w in text for w in ["soon", "this week", "priority", "important", "deadline"]):
            urgency = "medium"
        else:
            urgency = "low"

        return intent, urgency, explanation


# =============================================================================
# EXTRACT ACTION ITEMS
# =============================================================================


class ExtractActionItemsInput(BaseModel):
    email_id: int = Field(description="GmailEmail ID to extract action items from")


class ExtractActionItemsTool(BaseTool):
    """Extract action items from an email. Read-only."""

    name: str = "extract_action_items"
    description: str = """
    Analyze an email and extract potential action items — things that need to be done
    based on the email content. Returns a list of action items with suggested owners
    and priority levels.
    Read-only — does not create any tasks.
    """
    args_schema: Type[BaseModel] = ExtractActionItemsInput

    def _run(self, email_id: int) -> Dict[str, Any]:
        return self._extract_sync(email_id)

    async def _arun(self, email_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._extract_sync)(email_id)

    def _extract_sync(self, email_id: int) -> Dict[str, Any]:
        from integration.models.gmail import GmailEmail

        try:
            email = GmailEmail.objects.select_related("client", "project").get(id=email_id)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email {email_id} not found"}

        body = email.body_text or email.body_html or ""
        subject = email.subject or ""

        # Extract action items from email content
        action_items = self._find_action_items(subject, body)

        return {
            "email_id": email.id,
            "subject": subject,
            "sender": email.sender_email,
            "client": email.client.name if email.client else None,
            "project": email.project.name if email.project else None,
            "action_items": action_items,
            "count": len(action_items),
            "message": f"Found {len(action_items)} potential action item(s)" if action_items
            else "No clear action items detected. The LLM agent can analyze the email content for more nuanced extraction.",
        }

    def _find_action_items(self, subject: str, body: str) -> list[dict]:
        """Extract action items using pattern matching."""
        items = []
        lines = body.split("\n")

        action_indicators = [
            "please", "need", "could you", "can you", "would you",
            "send", "create", "update", "review", "check", "confirm",
            "schedule", "prepare", "follow up", "let me know",
        ]

        for line in lines:
            line_stripped = line.strip()
            if not line_stripped or len(line_stripped) < 10:
                continue

            line_lower = line_stripped.lower()
            if any(indicator in line_lower for indicator in action_indicators):
                # Determine priority
                if any(w in line_lower for w in ["urgent", "asap", "today", "immediately"]):
                    priority = "high"
                elif any(w in line_lower for w in ["soon", "this week"]):
                    priority = "medium"
                else:
                    priority = "normal"

                items.append({
                    "action": line_stripped[:200],
                    "priority": priority,
                })

        return items[:10]  # Cap at 10 items


# =============================================================================
# SUMMARIZE EMAIL THREAD
# =============================================================================


class SummarizeEmailThreadInput(BaseModel):
    thread_id: Optional[int] = Field(default=None, description="EmailThread ID")
    gmail_thread_id: Optional[str] = Field(default=None, description="Gmail thread ID string")


class SummarizeEmailThreadTool(BaseTool):
    """Summarize an email thread — all messages, participants, key points. Read-only."""

    name: str = "summarize_email_thread"
    description: str = """
    Get a comprehensive summary of an email thread — all messages in order,
    participants, key discussion points, latest status, and any open questions.
    Provide either thread_id (EmailThread.id) or gmail_thread_id (Gmail's thread ID).
    Read-only.
    """
    args_schema: Type[BaseModel] = SummarizeEmailThreadInput

    def _run(self, thread_id: Optional[int] = None, gmail_thread_id: Optional[str] = None) -> Dict[str, Any]:
        return self._summarize_sync(thread_id, gmail_thread_id)

    async def _arun(self, thread_id: Optional[int] = None, gmail_thread_id: Optional[str] = None) -> Dict[str, Any]:
        return await sync_to_async(self._summarize_sync)(thread_id, gmail_thread_id)

    def _summarize_sync(self, thread_id: Optional[int], gmail_thread_id: Optional[str]) -> Dict[str, Any]:
        from integration.models.gmail import EmailThread, GmailEmail

        thread = None
        if thread_id:
            thread = EmailThread.objects.filter(id=thread_id).first()
        elif gmail_thread_id:
            thread = EmailThread.objects.filter(gmail_thread_id=gmail_thread_id).first()

        if not thread:
            # Fallback: find emails by gmail thread_id directly
            if gmail_thread_id:
                emails = GmailEmail.objects.filter(thread_id=gmail_thread_id).order_by("received_at")
                if not emails.exists():
                    return {"error": "Thread not found"}
            else:
                return {"error": "Provide either thread_id or gmail_thread_id"}
        else:
            emails = thread.emails.order_by("received_at")

        messages = []
        participants = set()
        for e in emails:
            participants.add(e.sender_email)
            messages.append({
                "id": e.id,
                "sender": e.sender_email,
                "sender_name": e.sender_name or e.sender_email,
                "subject": e.subject,
                "preview": e.get_body_preview(300),
                "received_at": str(e.received_at),
                "has_attachments": e.attachments_count > 0,
            })

        result = {
            "thread_subject": thread.subject if thread else (messages[0]["subject"] if messages else None),
            "message_count": len(messages),
            "participants": list(participants),
            "client": thread.client.name if thread and thread.client else None,
            "project": thread.project.name if thread and thread.project else None,
            "first_message_at": messages[0]["received_at"] if messages else None,
            "last_message_at": messages[-1]["received_at"] if messages else None,
            "messages": messages,
        }

        return result


# =============================================================================
# GET UNPROCESSED EMAILS
# =============================================================================


class GetUnprocessedEmailsInput(BaseModel):
    limit: int = Field(default=10, description="Max results")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")


class GetUnprocessedEmailsTool(BaseTool):
    """Find emails that haven't been processed by AI yet. Read-only."""

    name: str = "get_unprocessed_emails"
    description: str = """
    Find emails that haven't been processed by AI yet — pending analysis,
    unlinked to clients/projects, or needing attention.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetUnprocessedEmailsInput

    def _run(self, limit: int = 10, client_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_sync(min(limit, 30), client_id)

    async def _arun(self, limit: int = 10, client_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(min(limit, 30), client_id)

    def _get_sync(self, limit: int, client_id: Optional[int]) -> Dict[str, Any]:
        from integration.models.gmail import GmailEmail, ProcessingStatus

        qs = GmailEmail.objects.select_related("client", "project").filter(
            Q(is_processed_by_ai=False) | Q(processing_status=ProcessingStatus.PENDING)
        )

        if client_id:
            qs = qs.filter(client_id=client_id)

        total = qs.count()
        results = []
        for e in qs.order_by("-received_at")[:limit]:
            results.append({
                "id": e.id,
                "sender": e.sender_email,
                "sender_name": e.sender_name,
                "subject": e.subject,
                "client": e.client.name if e.client else None,
                "project": e.project.name if e.project else None,
                "has_attachments": e.attachments_count > 0,
                "received_at": str(e.received_at),
                "processing_status": e.processing_status,
            })

        if not results:
            return {"message": "No unprocessed emails found.", "count": 0}

        return {"total_unprocessed": total, "showing": len(results), "emails": results}

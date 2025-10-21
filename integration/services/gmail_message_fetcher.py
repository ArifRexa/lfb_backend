"""
Gmail message fetcher service for fetching and storing emails.
Handles email fetching, parsing, and storage from Gmail API.
"""
import httpx
import base64
import email
from typing import Dict, Any, List, Optional
from django.db import transaction
from django.utils import timezone
from datetime import datetime
import logging

from integration.models import GmailAccount, GmailEmail, ProjectGmailSender
from integration.services.gmail_oauth import GmailOAuthService

logger = logging.getLogger(__name__)


class GmailMessageFetcherService:
    """
    Service for fetching and storing emails from Gmail API.
    Handles email parsing, incremental sync, and database storage.
    """

    # Gmail API endpoints
    MESSAGES_LIST_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    MESSAGE_GET_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/{id}"
    HISTORY_LIST_URL = "https://gmail.googleapis.com/gmail/v1/users/me/history"

    @staticmethod
    async def fetch_emails_from_sender(
        gmail_account: GmailAccount,
        sender_email: str,
        max_results: int = 50
    ) -> List[Dict[str, Any]]:
        """
        Fetch emails from a specific sender.

        Args:
            gmail_account: GmailAccount instance
            sender_email: Email address to fetch from
            max_results: Maximum number of emails to fetch

        Returns:
            List of email data dictionaries

        Raises:
            Exception: If email fetch fails
        """
        # Get valid access token (auto-refreshes if needed)
        access_token = await GmailOAuthService.get_valid_access_token(gmail_account)

        # Build query: from:sender_email
        query = f"from:{sender_email}"

        emails = []
        page_token = None

        async with httpx.AsyncClient() as client:
            while len(emails) < max_results:
                params = {
                    "q": query,
                    "maxResults": min(max_results - len(emails), 100),  # Gmail API max is 500
                }
                if page_token:
                    params["pageToken"] = page_token

                # List messages (returns message IDs)
                response = await client.get(
                    GmailMessageFetcherService.MESSAGES_LIST_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    params=params,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

                message_list = data.get("messages", [])
                if not message_list:
                    break

                # Fetch full message details for each message
                for msg in message_list:
                    message_id = msg.get("id")
                    email_data = await GmailMessageFetcherService.fetch_single_email(
                        access_token, message_id
                    )
                    if email_data:
                        emails.append(email_data)

                # Check for next page
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        logger.info(
            f"Fetched {len(emails)} emails from {sender_email} "
            f"for account {gmail_account.email_address}"
        )
        return emails

    @staticmethod
    async def fetch_single_email(access_token: str, message_id: str) -> Optional[Dict[str, Any]]:
        """
        Fetch full details for a single email.

        Args:
            access_token: Gmail API access token
            message_id: Gmail message ID

        Returns:
            Email data dictionary or None if fetch fails
        """
        async with httpx.AsyncClient() as client:
            url = GmailMessageFetcherService.MESSAGE_GET_URL.format(id=message_id)

            response = await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params={"format": "full"},  # Get full message with body
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            return data

    @staticmethod
    def parse_email_data(email_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Parse Gmail API email data into structured format.

        Args:
            email_data: Raw Gmail API message data

        Returns:
            Parsed email dictionary with subject, body, sender, etc.
        """
        message_id = email_data.get("id")
        thread_id = email_data.get("threadId")
        label_ids = email_data.get("labelIds", [])

        # Parse headers
        payload = email_data.get("payload", {})
        headers = payload.get("headers", [])

        # Extract common headers
        headers_dict = {}
        sender_email = None
        sender_name = None
        subject = None
        date_str = None

        for header in headers:
            name = header.get("name", "").lower()
            value = header.get("value", "")

            if name == "from":
                # Parse "Name <email@example.com>" format
                sender_email, sender_name = GmailMessageFetcherService.parse_email_address(value)
                headers_dict["from"] = value
            elif name == "to":
                headers_dict["to"] = value
            elif name == "subject":
                subject = value
                headers_dict["subject"] = value
            elif name == "date":
                date_str = value
                headers_dict["date"] = value
            else:
                headers_dict[name] = value

        # Parse email body
        body_text, body_html = GmailMessageFetcherService.parse_email_body(payload)

        # Parse received date
        internal_date = email_data.get("internalDate")
        received_at = None
        if internal_date:
            # Gmail internalDate is milliseconds since epoch
            received_at = datetime.fromtimestamp(int(internal_date) / 1000, tz=timezone.utc)

        # Count attachments
        attachments_count = GmailMessageFetcherService.count_attachments(payload)

        return {
            "message_id": message_id,
            "thread_id": thread_id,
            "sender_email": sender_email,
            "sender_name": sender_name,
            "subject": subject or "(no subject)",
            "body_text": body_text,
            "body_html": body_html,
            "received_at": received_at,
            "gmail_labels": label_ids,
            "raw_headers": headers_dict,
            "attachments_count": attachments_count,
        }

    @staticmethod
    def parse_email_address(from_header: str) -> tuple:
        """
        Parse email address from "Name <email@example.com>" format.

        Args:
            from_header: From header value

        Returns:
            Tuple of (email, name) or (email, None)
        """
        import re

        # Pattern: "Name" <email@example.com> or Name <email@example.com>
        match = re.match(r'^"?([^"<]+)"?\s*<([^>]+)>$', from_header.strip())
        if match:
            name = match.group(1).strip()
            email_addr = match.group(2).strip()
            return email_addr, name

        # Pattern: just email@example.com
        match = re.match(r'^([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})$', from_header.strip())
        if match:
            return match.group(1), None

        # Fallback: return as-is
        return from_header, None

    @staticmethod
    def parse_email_body(payload: Dict[str, Any]) -> tuple:
        """
        Parse email body (text and HTML) from payload.

        Args:
            payload: Gmail message payload

        Returns:
            Tuple of (body_text, body_html)
        """
        body_text = None
        body_html = None

        # Handle different payload structures
        mime_type = payload.get("mimeType", "")

        if mime_type == "text/plain":
            # Simple text email
            body_text = GmailMessageFetcherService.decode_body_data(
                payload.get("body", {}).get("data")
            )
        elif mime_type == "text/html":
            # Simple HTML email
            body_html = GmailMessageFetcherService.decode_body_data(
                payload.get("body", {}).get("data")
            )
        elif mime_type.startswith("multipart"):
            # Multipart email (text + HTML)
            parts = payload.get("parts", [])
            body_text, body_html = GmailMessageFetcherService.parse_multipart_body(parts)

        return body_text, body_html

    @staticmethod
    def parse_multipart_body(parts: List[Dict[str, Any]]) -> tuple:
        """
        Parse multipart email body (handles nested parts).

        Args:
            parts: List of message parts

        Returns:
            Tuple of (body_text, body_html)
        """
        body_text = None
        body_html = None

        for part in parts:
            mime_type = part.get("mimeType", "")

            if mime_type == "text/plain" and not body_text:
                body_text = GmailMessageFetcherService.decode_body_data(
                    part.get("body", {}).get("data")
                )
            elif mime_type == "text/html" and not body_html:
                body_html = GmailMessageFetcherService.decode_body_data(
                    part.get("body", {}).get("data")
                )
            elif mime_type.startswith("multipart"):
                # Nested multipart (recursively parse)
                nested_parts = part.get("parts", [])
                if nested_parts:
                    text, html = GmailMessageFetcherService.parse_multipart_body(nested_parts)
                    if not body_text:
                        body_text = text
                    if not body_html:
                        body_html = html

        return body_text, body_html

    @staticmethod
    def decode_body_data(data: Optional[str]) -> Optional[str]:
        """
        Decode base64url-encoded body data.

        Args:
            data: Base64url-encoded string

        Returns:
            Decoded string or None
        """
        if not data:
            return None

        try:
            # Gmail uses base64url encoding (- and _ instead of + and /)
            # Python's base64.urlsafe_b64decode handles this
            decoded_bytes = base64.urlsafe_b64decode(data)
            return decoded_bytes.decode("utf-8", errors="replace")
        except Exception as e:
            logger.error(f"Failed to decode body data: {e}")
            return None

    @staticmethod
    def count_attachments(payload: Dict[str, Any]) -> int:
        """
        Count number of attachments in email.

        Args:
            payload: Gmail message payload

        Returns:
            Number of attachments
        """
        count = 0

        def count_parts(parts: List[Dict[str, Any]]):
            nonlocal count
            for part in parts:
                filename = part.get("filename")
                mime_type = part.get("mimeType", "")

                # If part has filename and is not text/html or text/plain, it's an attachment
                if filename and not mime_type.startswith("text/"):
                    count += 1

                # Check nested parts
                nested_parts = part.get("parts", [])
                if nested_parts:
                    count_parts(nested_parts)

        parts = payload.get("parts", [])
        if parts:
            count_parts(parts)

        return count

    @staticmethod
    @transaction.atomic
    def store_email(
        gmail_account: GmailAccount,
        email_data: Dict[str, Any],
        project_sender: Optional[ProjectGmailSender] = None
    ) -> GmailEmail:
        """
        Store email in database.

        Args:
            gmail_account: GmailAccount instance
            email_data: Parsed email data
            project_sender: Optional ProjectGmailSender link

        Returns:
            Created or updated GmailEmail instance
        """
        # Check if email already exists
        email_obj, created = GmailEmail.objects.update_or_create(
            gmail_account=gmail_account,
            message_id=email_data["message_id"],
            defaults={
                "thread_id": email_data["thread_id"],
                "sender_email": email_data["sender_email"],
                "sender_name": email_data.get("sender_name"),
                "subject": email_data.get("subject"),
                "body_text": email_data.get("body_text"),
                "body_html": email_data.get("body_html"),
                "received_at": email_data.get("received_at") or timezone.now(),
                "gmail_labels": email_data.get("gmail_labels", []),
                "raw_headers": email_data.get("raw_headers", {}),
                "attachments_count": email_data.get("attachments_count", 0),
                "project_sender": project_sender,
            }
        )

        action = "Created" if created else "Updated"
        logger.info(
            f"{action} email: {email_data.get('subject', 'No subject')[:50]} "
            f"from {email_data['sender_email']}"
        )

        return email_obj

    @staticmethod
    async def fetch_and_store_emails_for_sender(
        project_sender: ProjectGmailSender,
        max_results: int = 50
    ) -> int:
        """
        Fetch and store emails from a specific sender linked to a project.

        Args:
            project_sender: ProjectGmailSender instance
            max_results: Maximum number of emails to fetch

        Returns:
            Number of emails fetched and stored
        """
        gmail_account = project_sender.gmail_account
        sender_email = project_sender.sender_email

        # Fetch emails from Gmail API
        emails_data = await GmailMessageFetcherService.fetch_emails_from_sender(
            gmail_account,
            sender_email,
            max_results
        )

        # Store each email
        stored_count = 0
        for email_data in emails_data:
            try:
                parsed_data = GmailMessageFetcherService.parse_email_data(email_data)
                GmailMessageFetcherService.store_email(
                    gmail_account,
                    parsed_data,
                    project_sender
                )
                stored_count += 1
            except Exception as e:
                logger.error(f"Failed to store email: {e}", exc_info=True)

        logger.info(
            f"Fetched and stored {stored_count} emails from {sender_email} "
            f"for project {project_sender.project.name}"
        )

        return stored_count

    @staticmethod
    async def fetch_all_monitored_senders() -> int:
        """
        Fetch emails from all monitored senders across all accounts.
        Called by Celery periodic task.

        Returns:
            Total number of emails fetched
        """
        # Get all active project-sender links with monitoring enabled
        project_senders = ProjectGmailSender.objects.filter(
            is_active=True,
            is_monitoring=True,
            gmail_account__is_active=True
        ).select_related('gmail_account', 'project')

        total_emails = 0

        for project_sender in project_senders:
            try:
                count = await GmailMessageFetcherService.fetch_and_store_emails_for_sender(
                    project_sender,
                    max_results=20  # Fetch recent emails only in periodic sync
                )
                total_emails += count
            except Exception as e:
                logger.error(
                    f"Failed to fetch emails for sender {project_sender.sender_email}: {e}",
                    exc_info=True
                )

        logger.info(f"Periodic fetch completed: {total_emails} total emails fetched")
        return total_emails

    @staticmethod
    async def fetch_history(
        gmail_account: GmailAccount,
        start_history_id: str
    ) -> List[Dict[str, Any]]:
        """
        Fetch new emails using Gmail History API (for incremental sync).

        Args:
            gmail_account: GmailAccount instance
            start_history_id: History ID to start from

        Returns:
            List of new message IDs

        Raises:
            Exception: If history fetch fails
        """
        access_token = await GmailOAuthService.get_valid_access_token(gmail_account)

        message_ids = []

        async with httpx.AsyncClient() as client:
            response = await client.get(
                GmailMessageFetcherService.HISTORY_LIST_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "startHistoryId": start_history_id,
                    "historyTypes": "messageAdded",
                },
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            history = data.get("history", [])
            for record in history:
                messages_added = record.get("messagesAdded", [])
                for msg in messages_added:
                    message = msg.get("message", {})
                    message_id = message.get("id")
                    if message_id:
                        message_ids.append(message_id)

            # Update history ID for next fetch
            new_history_id = data.get("historyId")
            if new_history_id:
                gmail_account.history_id = new_history_id
                gmail_account.save(update_fields=["history_id"])

        logger.info(
            f"Fetched {len(message_ids)} new messages from history "
            f"for {gmail_account.email_address}"
        )
        return message_ids

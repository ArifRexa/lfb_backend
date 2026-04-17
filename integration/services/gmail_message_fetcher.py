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

from integration.models import (
    GmailAccount,
    GmailEmail,
    ServiceAccountConfig,
    EmailThread,
    SenderClientMapping,
    SenderProjectMapping,
)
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
        gmail_account: GmailAccount, sender_email: str, max_results: int = 50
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
                    "maxResults": min(
                        max_results - len(emails), 100
                    ),  # Gmail API max is 500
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
    async def fetch_single_email(
        access_token: str, message_id: str
    ) -> Optional[Dict[str, Any]]:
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
                sender_email, sender_name = (
                    GmailMessageFetcherService.parse_email_address(value)
                )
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
            received_at = datetime.fromtimestamp(
                int(internal_date) / 1000, tz=timezone.get_current_timezone()
            )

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
        match = re.match(
            r"^([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})$", from_header.strip()
        )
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
            body_text, body_html = GmailMessageFetcherService.parse_multipart_body(
                parts
            )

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
                    text, html = GmailMessageFetcherService.parse_multipart_body(
                        nested_parts
                    )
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
    ) -> GmailEmail:
        """
        Store email in database.

        Args:
            gmail_account: GmailAccount instance
            email_data: Parsed email data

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
            },
        )

        action = "Created" if created else "Updated"
        logger.info(
            f"{action} email: {email_data.get('subject', 'No subject')[:50]} "
            f"from {email_data['sender_email']}"
        )

        return email_obj

    @staticmethod
    async def fetch_and_store_emails_for_sender(
        gmail_account: GmailAccount,
        sender_email: str,
        max_results: int = 50,
    ) -> int:
        """
        Fetch and store emails from a specific sender using OAuth.

        Args:
            gmail_account: GmailAccount instance (OAuth)
            sender_email: Sender email address to fetch from
            max_results: Maximum number of emails to fetch

        Returns:
            Number of emails fetched and stored
        """
        # Fetch emails from Gmail API
        emails_data = await GmailMessageFetcherService.fetch_emails_from_sender(
            gmail_account, sender_email, max_results
        )

        # Store each email
        from asgiref.sync import sync_to_async

        stored_count = 0

        for email_data in emails_data:
            try:
                parsed_data = GmailMessageFetcherService.parse_email_data(email_data)

                # Store with threading + auto-linking
                @sync_to_async
                def store_email_async():
                    return GmailMessageFetcherService.store_email_with_linking(
                        gmail_account,
                        parsed_data,
                    )

                _, is_new = await store_email_async()
                if is_new:
                    stored_count += 1
            except Exception as e:
                logger.error(f"Failed to store email: {e}", exc_info=True)

        logger.info(f"Fetched and stored {stored_count} emails from {sender_email}")

        return stored_count

    @staticmethod
    async def fetch_and_store_emails_for_sender_service_account(
        config: ServiceAccountConfig,
        sender_email: str,
        max_results: int = 50,
    ) -> int:
        """
        Fetch and store historical emails from a specific sender using service account credentials.
        Mirrors fetch_and_store_emails_for_sender but authenticates via service account delegation.

        Args:
            config: ServiceAccountConfig instance
            sender_email: Sender email address to search for
            max_results: Maximum number of emails to fetch

        Returns:
            Number of emails fetched and stored
        """
        from asgiref.sync import sync_to_async
        from django.utils import timezone as tz
        from integration.services.gmail_service_account import (
            get_access_token_for_auth_mode_async,
        )

        access_token = await get_access_token_for_auth_mode_async()
        query = f"from:{sender_email}"
        message_ids = []

        async with httpx.AsyncClient() as client:
            params = {"q": query, "maxResults": min(max_results, 100)}
            response = await client.get(
                GmailMessageFetcherService.MESSAGES_LIST_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()
            message_ids = [m["id"] for m in data.get("messages", [])]

        if not message_ids:
            logger.info(f"No emails found from {sender_email} via service account")
            return 0

        # Get or create the sentinel GmailAccount that represents the service account inbox
        @sync_to_async
        def get_sentinel_account():
            from user.models import User
            from user.constants import UserRoleChoices

            admin_user = (
                User.objects.filter(role=UserRoleChoices.SUPER_ADMIN).first()
                or User.objects.filter(role=UserRoleChoices.ADMIN).first()
                or User.objects.first()
            )
            sentinel, _ = GmailAccount.objects.get_or_create(
                email_address=config.delegated_user_email,
                is_service_account=True,
                defaults={
                    "user": admin_user,
                    "access_token": "service_account",
                    "refresh_token": "service_account",
                    "token_expiry": tz.now(),
                    "is_watching": True,
                },
            )
            return sentinel

        sentinel_account = await get_sentinel_account()
        stored_count = 0

        async with httpx.AsyncClient() as client:
            for msg_id in message_ids:
                try:
                    response = await client.get(
                        GmailMessageFetcherService.MESSAGE_GET_URL.format(id=msg_id),
                        headers={"Authorization": f"Bearer {access_token}"},
                        params={"format": "full"},
                        timeout=30.0,
                    )
                    response.raise_for_status()
                    email_data = response.json()

                    parsed_data = GmailMessageFetcherService.parse_email_data(
                        email_data
                    )

                    @sync_to_async
                    def store(acc=sentinel_account, pd=parsed_data):
                        return GmailMessageFetcherService.store_email_with_linking(
                            acc, pd
                        )

                    _, is_new = await store()
                    if is_new:
                        stored_count += 1
                except Exception as e:
                    logger.error(
                        f"Failed to fetch/store message {msg_id} via service account: {e}",
                        exc_info=True,
                    )

        logger.info(
            f"Service account: fetched and stored {stored_count} emails from {sender_email}"
        )
        return stored_count

    @staticmethod
    async def fetch_all_monitored_senders() -> int:
        """
        Fetch emails from all monitored sender-project mappings (OAuth mode).
        For each SenderProjectMapping, finds the active GmailAccount and fetches emails.
        Called by Celery periodic task.

        Returns:
            Total number of emails fetched
        """
        from asgiref.sync import sync_to_async

        @sync_to_async
        def get_sender_mappings_and_accounts():
            """Get all active sender-project mappings paired with active Gmail accounts."""
            mappings = list(
                SenderProjectMapping.objects.filter(
                    is_active=True,
                ).select_related("project")
            )

            # Get all active OAuth Gmail accounts (exclude service account sentinels)
            accounts = list(
                GmailAccount.objects.filter(is_active=True, is_service_account=False)
            )

            return mappings, accounts

        mappings, accounts = await get_sender_mappings_and_accounts()

        if not accounts:
            logger.info("No active Gmail accounts for OAuth polling. Skipping.")
            return 0

        total_emails = 0

        for mapping in mappings:
            # Use the first active Gmail account for fetching
            # (In OAuth mode, the account is the one that has access)
            gmail_account = accounts[0]
            try:
                count = (
                    await GmailMessageFetcherService.fetch_and_store_emails_for_sender(
                        gmail_account,
                        mapping.sender_email,
                        max_results=20,  # Fetch recent emails only in periodic sync
                    )
                )
                total_emails += count
            except Exception as e:
                logger.error(
                    f"Failed to fetch emails for sender {mapping.sender_email}: {e}",
                    exc_info=True,
                )

        logger.info(f"Periodic fetch completed: {total_emails} total emails fetched")
        return total_emails

    @staticmethod
    async def fetch_history(
        gmail_account: GmailAccount, start_history_id: str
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
                from asgiref.sync import sync_to_async

                @sync_to_async
                def save_history_id():
                    gmail_account.history_id = new_history_id
                    gmail_account.save(update_fields=["history_id"])

                await save_history_id()

        logger.info(
            f"Fetched {len(message_ids)} new messages from history "
            f"for {gmail_account.email_address}"
        )
        return message_ids

    @staticmethod
    async def process_pubsub_notification(
        gmail_account: GmailAccount, new_history_id: str
    ) -> Dict[str, Any]:
        """
        Process Gmail Pub/Sub notification by fetching new emails from history API.
        Called when Gmail sends push notification about new email (OAuth mode).

        Args:
            gmail_account: GmailAccount that received notification
            new_history_id: New history ID from Pub/Sub notification

        Returns:
            Dictionary with processing results
        """
        result = {
            "gmail_account": gmail_account.email_address,
            "new_messages": 0,
            "matched_senders": 0,
            "emails_stored": 0,
            "all_stored_email_ids": [],
            "emails_queued_for_ai": [],
        }

        try:
            # Get current history ID
            start_history_id = gmail_account.history_id

            if not start_history_id:
                # No history ID stored - this is first notification
                # Just update history ID and return
                from asgiref.sync import sync_to_async

                @sync_to_async
                def save_history_id():
                    gmail_account.history_id = new_history_id
                    gmail_account.save(update_fields=["history_id"])

                await save_history_id()

                logger.info(
                    f"First notification for {gmail_account.email_address}. "
                    f"History ID initialized to {new_history_id}"
                )
                return result

            # Fetch new messages from history API
            message_ids = await GmailMessageFetcherService.fetch_history(
                gmail_account, start_history_id
            )

            result["new_messages"] = len(message_ids)

            if not message_ids:
                logger.info(f"No new messages for {gmail_account.email_address}")
                return result

            # Get valid access token
            access_token = await GmailOAuthService.get_valid_access_token(gmail_account)

            # Build sender lookup from SenderProjectMapping
            from asgiref.sync import sync_to_async

            @sync_to_async
            def get_sender_project_lookup():
                mappings = (
                    SenderProjectMapping.objects.filter(
                        is_active=True,
                    )
                    .select_related("project")
                    .order_by("sender_email", "-created_at")
                )
                lookup = {}
                for m in mappings:
                    key = m.sender_email.lower()
                    if key not in lookup:
                        lookup[key] = m.project
                return lookup

            sender_project_lookup = await get_sender_project_lookup()

            # Process each new message
            for message_id in message_ids:
                try:
                    # Fetch full message
                    email_data = await GmailMessageFetcherService.fetch_single_email(
                        access_token, message_id
                    )

                    if not email_data:
                        continue

                    # Parse email
                    parsed_data = GmailMessageFetcherService.parse_email_data(
                        email_data
                    )
                    sender_email = parsed_data.get("sender_email", "").lower()

                    # Store email with threading + auto-linking
                    @sync_to_async
                    def store_email_async():
                        return GmailMessageFetcherService.store_email_with_linking(
                            gmail_account,
                            parsed_data,
                        )

                    email_obj, is_new = await store_email_async()
                    if is_new:
                        result["emails_stored"] += 1
                        result["all_stored_email_ids"].append(email_obj.id)

                    # Check if sender is mapped to a project
                    project = (
                        sender_project_lookup.get(sender_email) or email_obj.project
                    )
                    if project:
                        result["matched_senders"] += 1
                        result["emails_queued_for_ai"].append(
                            {
                                "email_id": email_obj.id,
                                "project_id": project.id,
                                "project_name": project.name,
                                "sender_email": sender_email,
                                "subject": parsed_data.get("subject", "")[:100],
                            }
                        )

                        logger.info(
                            f"New email from mapped sender: {sender_email} "
                            f"-> Project: {project.name}"
                        )
                    else:
                        logger.debug(
                            f"Stored email from unmapped sender: {sender_email}"
                        )

                except Exception as e:
                    logger.error(
                        f"Failed to process message {message_id}: {e}", exc_info=True
                    )
                    continue

            logger.info(
                f"Pub/Sub notification processed for {gmail_account.email_address}. "
                f"New messages: {result['new_messages']}, "
                f"Matched senders: {result['matched_senders']}"
            )

        except Exception as e:
            logger.error(
                f"Failed to process Pub/Sub notification for {gmail_account.email_address}: {e}",
                exc_info=True,
            )
            result["error"] = str(e)

        return result

    # =========================================================================
    # Service Account Pipeline Methods
    # =========================================================================

    @staticmethod
    def find_or_create_thread(
        parsed_data: dict, is_new_email: bool = True
    ) -> "EmailThread":
        """
        Find or create an EmailThread for the given parsed email data.
        Updates thread metadata (last_message_at, message_count, participants).

        Args:
            parsed_data: Parsed email data dict
            is_new_email: Only increment message_count when this is a genuinely new email.
                          Pass False when re-processing an already-stored email to prevent drift.
        """
        gmail_thread_id = parsed_data.get("thread_id")
        if not gmail_thread_id:
            return None

        thread, created = EmailThread.objects.get_or_create(
            gmail_thread_id=gmail_thread_id,
            defaults={
                "subject": parsed_data.get("subject"),
                "last_message_at": parsed_data.get("received_at"),
                "message_count": 1,
                "participants": [parsed_data.get("sender_email", "")],
            },
        )

        if not created:
            update_fields = []

            received_at = parsed_data.get("received_at")
            if received_at and (
                thread.last_message_at is None or received_at > thread.last_message_at
            ):
                thread.last_message_at = received_at
                update_fields.append("last_message_at")

            # Only count this message if it's genuinely new (not a re-process)
            if is_new_email:
                thread.message_count = (thread.message_count or 0) + 1
                update_fields.append("message_count")

            sender = parsed_data.get("sender_email", "")
            participants = thread.participants or []
            if sender and sender not in participants:
                participants.append(sender)
                thread.participants = participants
                update_fields.append("participants")

            if update_fields:
                thread.save(update_fields=update_fields)

        return thread

    @staticmethod
    def auto_link_client(sender_email: str):
        """
        Try to auto-link a sender email to a client.
        Checks SenderClientMapping first, then ClientProfile.email and User.email.

        Returns:
            User instance (client) or None
        """
        from user.models import User
        from user.constants import UserRoleChoices

        if not sender_email:
            return None

        sender_lower = sender_email.lower()

        # 1. Check existing SenderClientMapping
        mapping = (
            SenderClientMapping.objects.filter(
                sender_email__iexact=sender_lower,
                is_active=True,
            )
            .select_related("client")
            .first()
        )

        if mapping:
            return mapping.client

        # 2. Check ClientProfile.email
        from client.models import ClientProfile

        profile = (
            ClientProfile.objects.filter(
                email__iexact=sender_lower,
            )
            .select_related("user")
            .first()
        )

        if profile:
            client_user = profile.user
            # Auto-create mapping
            SenderClientMapping.objects.get_or_create(
                sender_email=sender_lower,
                defaults={
                    "client": client_user,
                    "is_auto_mapped": True,
                },
            )
            logger.info(
                f"Auto-mapped sender {sender_email} to client {client_user.name} via ClientProfile"
            )
            return client_user

        # 3. Check User.email for CLIENT role users
        client_user = User.objects.filter(
            email__iexact=sender_lower,
            role=UserRoleChoices.CLIENT,
            is_active=True,
        ).first()

        if client_user:
            SenderClientMapping.objects.get_or_create(
                sender_email=sender_lower,
                defaults={
                    "client": client_user,
                    "is_auto_mapped": True,
                },
            )
            logger.info(
                f"Auto-mapped sender {sender_email} to client {client_user.name} via User.email"
            )
            return client_user

        return None

    @staticmethod
    def auto_link_project(sender_email: str):
        """
        Try to auto-link a sender email to a project.
        Checks SenderProjectMapping.

        Returns:
            Project instance or None
        """
        if not sender_email:
            return None

        sender_lower = sender_email.lower()

        mapping = (
            SenderProjectMapping.objects.filter(
                sender_email__iexact=sender_lower,
                is_active=True,
            )
            .select_related("project")
            .first()
        )

        if mapping:
            return mapping.project

        return None

    @staticmethod
    @transaction.atomic
    def store_email_with_linking(
        gmail_account: GmailAccount,
        parsed_data: dict,
    ) -> GmailEmail:
        """
        Store email with auto-linking to thread, client, and project.
        Uses SenderClientMapping and SenderProjectMapping for auto-linking.
        """
        sender_email = parsed_data.get("sender_email", "")

        # Check existence first so thread counter and pipeline are only triggered for new emails
        is_new_email = not GmailEmail.objects.filter(
            gmail_account=gmail_account,
            message_id=parsed_data["message_id"],
        ).exists()

        # Find/create thread — only update message_count for genuinely new emails
        thread = GmailMessageFetcherService.find_or_create_thread(
            parsed_data, is_new_email=is_new_email
        )

        # Auto-link client
        client = GmailMessageFetcherService.auto_link_client(sender_email)

        # Auto-link project
        project = GmailMessageFetcherService.auto_link_project(sender_email)

        # Propagate from thread if needed
        if thread:
            if not client and thread.client:
                client = thread.client
            elif client and not thread.client:
                thread.client = client
                thread.auto_linked = True
                thread.save(update_fields=["client", "auto_linked"])

            if not project and thread.project:
                project = thread.project
            elif project and not thread.project:
                thread.project = project
                thread.auto_linked = True
                thread.save(update_fields=["project", "auto_linked"])

        # Store email
        email_obj, created = GmailEmail.objects.update_or_create(
            gmail_account=gmail_account,
            message_id=parsed_data["message_id"],
            defaults={
                "thread_id": parsed_data.get("thread_id", ""),
                "sender_email": sender_email,
                "sender_name": parsed_data.get("sender_name"),
                "subject": parsed_data.get("subject"),
                "body_text": parsed_data.get("body_text"),
                "body_html": parsed_data.get("body_html"),
                "received_at": parsed_data.get("received_at") or timezone.now(),
                "gmail_labels": parsed_data.get("gmail_labels", []),
                "raw_headers": parsed_data.get("raw_headers", {}),
                "attachments_count": parsed_data.get("attachments_count", 0),
                "email_thread": thread,
                "client": client,
                "project": project,
            },
        )

        action = "Created" if created else "Updated (already existed)"
        logger.info(
            f"{action} email: {parsed_data.get('subject', 'No subject')[:50]} "
            f"from {sender_email} "
            f"[client={client.name if client else 'none'}, project={project.name if project else 'none'}]"
        )

        return email_obj, created

    @staticmethod
    async def process_service_account_notification(
        config: ServiceAccountConfig,
        new_history_id: str,
    ) -> dict:
        """
        Process Pub/Sub notification using service account credentials.
        Fetches new emails, stores them with auto-linking, and triggers processing.
        """
        from asgiref.sync import sync_to_async
        from integration.services.gmail_service_account import (
            get_access_token_for_auth_mode_async,
        )

        result = {
            "delegated_user": config.delegated_user_email,
            "new_messages": 0,
            "emails_stored": 0,
            "all_stored_email_ids": [],
            "emails_queued_for_ai": [],
        }

        try:
            start_history_id = config.history_id

            if not start_history_id:

                @sync_to_async
                def save_history():
                    config.history_id = new_history_id
                    config.save(update_fields=["history_id"])

                await save_history()
                logger.info(
                    f"First notification for service account. History ID initialized to {new_history_id}"
                )
                return result

            # Get access token via service account
            access_token = await get_access_token_for_auth_mode_async()

            # Fetch history
            message_ids = []
            async with httpx.AsyncClient() as client_http:
                response = await client_http.get(
                    GmailMessageFetcherService.HISTORY_LIST_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    params={
                        "startHistoryId": start_history_id,
                        "historyTypes": "messageAdded",
                    },
                    timeout=30.0,
                )

                # History ID too old (400) or not found (404/410) — reset and skip this gap
                if response.status_code in (400, 404, 410):
                    logger.warning(
                        f"History ID {start_history_id} is stale (HTTP {response.status_code}). "
                        f"Resetting to {new_history_id} — emails in gap will be skipped."
                    )

                    @sync_to_async
                    def reset_hid():
                        config.history_id = new_history_id
                        config.save(update_fields=["history_id"])

                    await reset_hid()
                    return result

                response.raise_for_status()
                data = response.json()

                for record in data.get("history", []):
                    for msg in record.get("messagesAdded", []):
                        msg_id = msg.get("message", {}).get("id")
                        if msg_id:
                            message_ids.append(msg_id)

                new_hid = data.get("historyId")
                if new_hid:

                    @sync_to_async
                    def save_hid():
                        config.history_id = new_hid
                        config.save(update_fields=["history_id"])

                    await save_hid()

            result["new_messages"] = len(message_ids)

            if not message_ids:
                return result

            # Get or create sentinel GmailAccount for service account mode
            @sync_to_async
            def get_sentinel_account():
                from user.models import User
                from user.constants import UserRoleChoices

                admin_user = User.objects.filter(
                    role=UserRoleChoices.SUPER_ADMIN
                ).first()
                if not admin_user:
                    admin_user = User.objects.filter(role=UserRoleChoices.ADMIN).first()
                if not admin_user:
                    admin_user = User.objects.first()

                account, _ = GmailAccount.objects.get_or_create(
                    email_address=config.delegated_user_email,
                    is_service_account=True,
                    defaults={
                        "user": admin_user,
                        "access_token": "service_account",
                        "refresh_token": "service_account",
                        "token_expiry": timezone.now(),
                        "is_watching": True,
                    },
                )
                return account

            gmail_account = await get_sentinel_account()

            # Process each new message
            for message_id in message_ids:
                try:
                    email_data = await GmailMessageFetcherService.fetch_single_email(
                        access_token, message_id
                    )
                    if not email_data:
                        continue

                    parsed_data = GmailMessageFetcherService.parse_email_data(
                        email_data
                    )

                    @sync_to_async
                    def store_with_linking():
                        return GmailMessageFetcherService.store_email_with_linking(
                            gmail_account, parsed_data
                        )

                    email_obj, is_new = await store_with_linking()

                    if is_new:
                        result["emails_stored"] += 1
                        result["all_stored_email_ids"].append(email_obj.id)

                        if email_obj.project:
                            result["emails_queued_for_ai"].append(
                                {
                                    "email_id": email_obj.id,
                                    "project_id": email_obj.project.id,
                                    "project_name": email_obj.project.name,
                                    "sender_email": email_obj.sender_email,
                                    "subject": (email_obj.subject or "")[:100],
                                }
                            )
                    else:
                        logger.debug(
                            f"Skipping duplicate message {message_id} — already stored"
                        )

                except Exception as e:
                    logger.error(
                        f"Failed to process message {message_id}: {e}", exc_info=True
                    )
                    continue

            logger.info(
                f"Service account notification processed. "
                f"New: {result['new_messages']}, Stored: {result['emails_stored']}"
            )

        except Exception as e:
            logger.error(
                f"Failed to process service account notification: {e}", exc_info=True
            )
            result["error"] = str(e)

        return result

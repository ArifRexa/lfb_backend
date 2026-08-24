"""
Gmail attachment service for downloading email attachments.
Handles attachment retrieval from Gmail API and conversion to file objects.
"""
import base64
import io
import tempfile
from typing import Dict, Any, List, Optional, Tuple
import httpx
import logging

from integration.services.gmail_service_account import get_access_token_for_auth_mode_async

logger = logging.getLogger(__name__)


class GmailAttachmentService:
    """
    Service for downloading attachments from Gmail API.
    Provides methods to get attachment metadata and download attachment data.
    """

    # Gmail API endpoint for attachments
    ATTACHMENT_GET_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/{message_id}/attachments/{attachment_id}"
    MESSAGE_GET_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/{id}"

    @staticmethod
    async def get_attachment_metadata(
        gmail_account,
        message_id: str
    ) -> List[Dict[str, Any]]:
        """
        Get attachment metadata from email message payload.

        Args:
            gmail_account: GmailAccount instance
            message_id: Gmail message ID

        Returns:
            List of attachment info dictionaries with:
            - filename: Original filename
            - attachment_id: Gmail attachment ID for downloading
            - mime_type: MIME type (e.g., application/pdf)
            - size: Size in bytes
        """
        access_token = await get_access_token_for_auth_mode_async(gmail_account)

        async with httpx.AsyncClient() as client:
            url = GmailAttachmentService.MESSAGE_GET_URL.format(id=message_id)

            response = await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params={"format": "full"},
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            attachments = []
            payload = data.get("payload", {})

            # Parse attachments from payload
            GmailAttachmentService._extract_attachments(payload, attachments)

            logger.info(
                f"Found {len(attachments)} attachments in message {message_id}"
            )
            return attachments

    @staticmethod
    def _extract_attachments(
        payload: Dict[str, Any],
        attachments: List[Dict[str, Any]]
    ):
        """
        Recursively extract attachment info from email payload.

        Args:
            payload: Gmail message payload (or part)
            attachments: List to append attachment info to
        """
        parts = payload.get("parts", [])

        for part in parts:
            filename = part.get("filename")
            mime_type = part.get("mimeType", "")
            body = part.get("body", {})
            attachment_id = body.get("attachmentId")
            size = body.get("size", 0)

            # If part has filename and attachment_id, it's an attachment
            if filename and attachment_id:
                attachments.append({
                    "filename": filename,
                    "attachment_id": attachment_id,
                    "mime_type": mime_type,
                    "size": size,
                })

            # Check nested parts (for multipart emails)
            nested_parts = part.get("parts", [])
            if nested_parts:
                GmailAttachmentService._extract_attachments(part, attachments)

    @staticmethod
    async def download_attachment(
        gmail_account,
        message_id: str,
        attachment_id: str
    ) -> bytes:
        """
        Download attachment data from Gmail API.

        Args:
            gmail_account: GmailAccount instance
            message_id: Gmail message ID
            attachment_id: Attachment ID from metadata

        Returns:
            Raw bytes of the attachment

        Raises:
            Exception: If download fails
        """
        access_token = await get_access_token_for_auth_mode_async(gmail_account)

        url = GmailAttachmentService.ATTACHMENT_GET_URL.format(
            message_id=message_id,
            attachment_id=attachment_id
        )

        async with httpx.AsyncClient() as client:
            response = await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=60.0,  # Longer timeout for large attachments
            )
            response.raise_for_status()
            data = response.json()
            encoded = data.get("data")
            if not encoded:
                raise ValueError(
                    f"Gmail attachment {attachment_id} for message {message_id} had no data"
                )
            attachment_data = base64.urlsafe_b64decode(encoded)

            logger.info(
                f"Downloaded attachment {attachment_id} "
                f"({len(attachment_data)} bytes) from message {message_id}"
            )
            return attachment_data

    @staticmethod
    async def download_pdf_attachments(
        gmail_account,
        message_id: str,
        attachments: Optional[List[Dict[str, Any]]] = None
    ) -> List[Tuple[io.BytesIO, str]]:
        """
        Download all PDF attachments as file-like objects.

        Args:
            gmail_account: GmailAccount instance
            message_id: Gmail message ID
            attachments: Optional pre-fetched attachment metadata

        Returns:
            List of tuples: (BytesIO file object, filename)
            Each BytesIO object can be passed to InvoiceAggregationService
        """
        if attachments is None:
            attachments = await GmailAttachmentService.get_attachment_metadata(
                gmail_account, message_id
            )

        pdf_attachments = [
            a for a in attachments
            if a.get("mime_type") == "application/pdf"
            or a.get("filename", "").lower().endswith(".pdf")
        ]

        if not pdf_attachments:
            logger.info(f"No PDF attachments found in message {message_id}")
            return []

        pdf_files = []

        for attachment in pdf_attachments:
            try:
                # Download attachment data
                data = await GmailAttachmentService.download_attachment(
                    gmail_account,
                    message_id,
                    attachment["attachment_id"]
                )

                # Create file-like object
                file_obj = io.BytesIO(data)
                file_obj.name = attachment["filename"]  # Set name attribute

                pdf_files.append((file_obj, attachment["filename"]))

                logger.info(
                    f"Downloaded PDF: {attachment['filename']} "
                    f"({len(data)} bytes)"
                )

            except Exception as e:
                logger.error(
                    f"Failed to download attachment {attachment['filename']}: {e}",
                    exc_info=True
                )
                # Continue with other attachments

        return pdf_files

    @staticmethod
    async def download_and_save_attachments(
        gmail_account,
        message_id: str,
        attachments: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        """
        Download attachments and save to Asset library.

        Args:
            gmail_account: GmailAccount instance
            message_id: Gmail message ID
            attachments: Optional pre-fetched attachment metadata

        Returns:
            List of attachment info with asset_id populated
        """
        from django.core.files.base import ContentFile
        from library.models import Asset
        from library.constants import AssetTypeChoices, FileTypeChoices

        if attachments is None:
            attachments = await GmailAttachmentService.get_attachment_metadata(
                gmail_account, message_id
            )

        pdf_attachments = [
            a for a in attachments
            if a.get("mime_type") == "application/pdf"
            or a.get("filename", "").lower().endswith(".pdf")
        ]

        saved_attachments = []

        for attachment in pdf_attachments:
            try:
                # Download attachment data
                data = await GmailAttachmentService.download_attachment(
                    gmail_account,
                    message_id,
                    attachment["attachment_id"]
                )

                # Save to Asset library using sync_to_async
                from asgiref.sync import sync_to_async

                @sync_to_async(thread_sensitive=False)
                def save_asset():
                    content_file = ContentFile(data, name=attachment["filename"])
                    asset = Asset.objects.create(
                        file=content_file,
                        asset_type=AssetTypeChoices.PURCHASE_ORDER_INVOICE,
                        file_type=FileTypeChoices.DOCUMENT,
                        details=f"Vendor invoice from email: {attachment['filename']}",
                        tags=["vendor_invoice", "email_attachment"]
                    )
                    return asset

                asset = await save_asset()

                # Update attachment info with asset_id
                attachment_info = {
                    **attachment,
                    "asset_id": asset.id,
                    "file_url": asset.file.url
                }
                saved_attachments.append(attachment_info)

                logger.info(
                    f"Saved attachment as Asset #{asset.id}: {attachment['filename']}"
                )

            except Exception as e:
                logger.error(
                    f"Failed to save attachment {attachment['filename']}: {e}",
                    exc_info=True
                )
                # Still add to list but without asset_id
                saved_attachments.append(attachment)

        return saved_attachments

    @staticmethod
    def _get_file_type_for_mime(mime_type: str, filename: str) -> str:
        """Determine FileTypeChoices value from MIME type."""
        from library.constants import FileTypeChoices

        mime_lower = mime_type.lower()
        name_lower = filename.lower()

        if mime_lower.startswith("image/") or any(name_lower.endswith(ext) for ext in [".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"]):
            return FileTypeChoices.IMAGE
        if mime_lower == "application/pdf" or name_lower.endswith(".pdf"):
            return FileTypeChoices.DOCUMENT
        if mime_lower.startswith("application/") and any(name_lower.endswith(ext) for ext in [".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".txt"]):
            return FileTypeChoices.DOCUMENT
        if any(name_lower.endswith(ext) for ext in [".zip", ".rar", ".7z", ".tar", ".gz"]):
            return FileTypeChoices.ARCHIVE
        if any(name_lower.endswith(ext) for ext in [".ttf", ".otf", ".woff", ".woff2"]):
            return FileTypeChoices.FONT
        return FileTypeChoices.OTHER

    @staticmethod
    async def download_and_save_all_attachments(
        gmail_account,
        message_id: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        email_context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Download ALL attachment types and save to Asset library as EMAIL_ATTACHMENT.
        Unlike download_and_save_attachments which only handles PDFs, this handles everything.

        Args:
            gmail_account: GmailAccount instance (or None for service account mode)
            message_id: Gmail message ID
            attachments: Optional pre-fetched attachment metadata
            email_context: Optional dict with email metadata for richer Asset tagging:
                - email_id: GmailEmail.id
                - subject: email subject
                - sender_email: sender email address
                - client_id: linked client ID
                - project_id: linked project ID

        Returns:
            List of attachment info dicts with asset_id populated
        """
        import json
        from django.core.files.base import ContentFile
        from library.models import Asset
        from library.constants import AssetTypeChoices
        from asgiref.sync import sync_to_async

        if attachments is None:
            attachments = await GmailAttachmentService.get_attachment_metadata(
                gmail_account, message_id
            )

        if not attachments:
            return []

        ctx = email_context or {}
        saved_attachments = []

        for attachment in attachments:
            try:
                data = await GmailAttachmentService.download_attachment(
                    gmail_account,
                    message_id,
                    attachment["attachment_id"]
                )

                file_type = GmailAttachmentService._get_file_type_for_mime(
                    attachment.get("mime_type", ""),
                    attachment.get("filename", ""),
                )

                # Build enriched tags and details from email context
                tags = ["email_attachment"]
                if ctx.get("sender_email"):
                    tags.append(f"from:{ctx['sender_email']}")
                if ctx.get("project_id"):
                    tags.append(f"project:{ctx['project_id']}")

                details_dict = {
                    "filename": attachment.get("filename", ""),
                    "mime_type": attachment.get("mime_type", ""),
                    "email_id": ctx.get("email_id"),
                    "subject": ctx.get("subject", ""),
                    "sender_email": ctx.get("sender_email", ""),
                    "client_id": ctx.get("client_id"),
                    "project_id": ctx.get("project_id"),
                }
                details_str = json.dumps(details_dict)

                @sync_to_async(thread_sensitive=False)
                def save_asset():
                    content_file = ContentFile(data, name=attachment["filename"])
                    asset = Asset.objects.create(
                        file=content_file,
                        asset_type=AssetTypeChoices.EMAIL_ATTACHMENT,
                        file_type=file_type,
                        details=details_str,
                        tags=tags,
                    )
                    return asset

                asset = await save_asset()

                attachment_info = {
                    **attachment,
                    "asset_id": asset.id,
                    "file_url": asset.file.url,
                }
                saved_attachments.append(attachment_info)

                logger.info(f"Saved email attachment as Asset #{asset.id}: {attachment['filename']}")

            except Exception as e:
                logger.error(
                    f"Failed to save attachment {attachment.get('filename', '?')}: {e}",
                    exc_info=True
                )
                saved_attachments.append(attachment)

        return saved_attachments

    @staticmethod
    def get_pdf_file_objects_from_assets(asset_ids: List[int]) -> List[Any]:
        """
        Get file objects from Asset library for processing.

        Args:
            asset_ids: List of Asset IDs

        Returns:
            List of Django file objects that can be passed to InvoiceAggregationService
            (uses SimpleUploadedFile which has chunks() method required by extractor)
        """
        from library.models import Asset
        from django.core.files.uploadedfile import SimpleUploadedFile

        assets = Asset.objects.filter(id__in=asset_ids)
        file_objects = []

        for asset in assets:
            try:
                # Read file data from storage
                file_data = asset.file.read()
                filename = asset.file.name.split("/")[-1]  # Get filename from path

                # Wrap as Django file object (has chunks() method required by extractor)
                file_obj = SimpleUploadedFile(
                    name=filename,
                    content=file_data,
                    content_type='application/pdf'
                )
                file_objects.append(file_obj)
            except Exception as e:
                logger.error(f"Failed to read Asset #{asset.id}: {e}")

        return file_objects

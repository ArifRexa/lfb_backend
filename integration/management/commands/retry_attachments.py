"""
Management command to retry downloading email attachments that failed to save to S3.

Usage:
    uv run python manage.py retry_attachments              # dry-run: show what would be retried
    uv run python manage.py retry_attachments --run        # actually re-download and save
    uv run python manage.py retry_attachments --run --limit 10  # process only 10 emails
    uv run python manage.py retry_attachments --email-id 337    # retry one specific email
"""
import asyncio
import logging

from django.core.management.base import BaseCommand

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Retry downloading attachments for emails where S3 saving previously failed"

    def add_arguments(self, parser):
        parser.add_argument(
            "--run",
            action="store_true",
            help="Actually retry (default is dry-run)",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Max emails to process (default: 100)",
        )
        parser.add_argument(
            "--email-id",
            type=int,
            default=None,
            help="Retry a single specific email by DB ID",
        )

    def handle(self, *args, **options):
        from integration.models import GmailEmail

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.MIGRATE_HEADING("Email Attachment Retry"))
        self.stdout.write("=" * 60 + "\n")

        # --- Find affected emails ---
        if options["email_id"]:
            candidates = list(
                GmailEmail.objects.filter(
                    id=options["email_id"], is_active=True
                ).select_related("gmail_account", "client", "project")
            )
        else:
            raw = GmailEmail.objects.filter(
                attachments_count__gt=0, is_active=True
            ).select_related("gmail_account", "client", "project").only(
                "id", "subject", "sender_email", "attachments_count",
                "attachments_metadata", "message_id",
                "gmail_account", "client", "project",
            )[: options["limit"] * 3]

            candidates = []
            for e in raw:
                meta = e.attachments_metadata or []
                if not meta or any(a for a in meta if not a.get("asset_id")):
                    candidates.append(e)
                if len(candidates) >= options["limit"]:
                    break

        self.stdout.write(f"Found {len(candidates)} email(s) needing attachment retry\n")

        if not candidates:
            self.stdout.write(self.style.SUCCESS("Nothing to do — all attachments saved."))
            return

        # --- Show what will be done ---
        for e in candidates[:20]:
            meta = e.attachments_metadata or []
            missing = [a.get("filename", "?") for a in meta if not a.get("asset_id")]
            no_meta = len(meta) == 0
            self.stdout.write(
                f"  email_id={e.id:<5} attachments={e.attachments_count}  "
                f"missing_assets={len(missing) if not no_meta else '(no metadata)'}  "
                f"subject={str(e.subject or '')[:45]}"
            )

        if len(candidates) > 20:
            self.stdout.write(f"  ... and {len(candidates) - 20} more")

        if not options["run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"\nDry-run mode. Add --run to actually retry {len(candidates)} email(s)."
                )
            )
            return

        # --- Actually retry ---
        self.stdout.write(self.style.HTTP_INFO(f"\nRetrying {len(candidates)} email(s)...\n"))

        ok = 0
        failed = 0
        skipped = 0

        for i, email in enumerate(candidates, 1):
            result = self._retry_one(email)
            status = result.get("status")

            if status == "success":
                ok += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  [{i}/{len(candidates)}] OK   email_id={email.id}  "
                        f"saved={result.get('newly_saved')}/{result.get('total_attachments')}  "
                        f"{str(email.subject or '')[:40]}"
                    )
                )
            elif status == "skipped":
                skipped += 1
                self.stdout.write(
                    f"  [{i}/{len(candidates)}] SKIP email_id={email.id}  {result.get('reason', '')}"
                )
            else:
                failed += 1
                self.stdout.write(
                    self.style.ERROR(
                        f"  [{i}/{len(candidates)}] FAIL email_id={email.id}  {result.get('error', '')[:80]}"
                    )
                )

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(
            self.style.SUCCESS(f"Done: {ok} saved, {skipped} skipped, {failed} failed")
        )
        self.stdout.write("=" * 60 + "\n")

    def _retry_one(self, email) -> dict:
        from integration.services import GmailAttachmentService
        from integration.search import add_or_update_email_document
        from integration.search.types import EmailDocument

        existing_meta = email.attachments_metadata or []
        needs_retry = [a for a in existing_meta if not a.get("asset_id")]

        if not needs_retry and existing_meta:
            return {"status": "skipped", "reason": "all attachments already saved"}

        try:
            email_context = {
                "email_id": email.id,
                "subject": email.subject or "",
                "sender_email": email.sender_email or "",
                "client_id": email.client_id,
                "project_id": email.project_id,
            }

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            if needs_retry:
                saved = loop.run_until_complete(
                    GmailAttachmentService.download_and_save_all_attachments(
                        email.gmail_account,
                        email.message_id,
                        attachments=needs_retry,
                        email_context=email_context,
                    )
                )
            else:
                saved = loop.run_until_complete(
                    GmailAttachmentService.download_and_save_all_attachments(
                        email.gmail_account,
                        email.message_id,
                        email_context=email_context,
                    )
                )

            loop.close()

            already_saved_entries = [a for a in existing_meta if a.get("asset_id")]
            merged = already_saved_entries + saved
            email.attachments_metadata = merged
            email.save(update_fields=["attachments_metadata"])

            newly_saved = [a for a in saved if a.get("asset_id")]

            # Re-index in Meilisearch
            try:
                attachment_names = " ".join(
                    a.get("filename", "") for a in merged if a.get("filename")
                )
                doc = EmailDocument(
                    id=email.id,
                    message_id=email.message_id,
                    thread_id=email.thread_id,
                    subject=email.subject or "",
                    body_text=email.body_text or "",
                    sender_email=email.sender_email,
                    sender_name=email.sender_name or "",
                    client_id=email.client_id,
                    client_name=email.client.name if email.client else "",
                    project_id=email.project_id,
                    project_name=email.project.name if email.project else "",
                    received_at=email.received_at,
                    has_attachments=email.attachments_count > 0,
                    attachments_count=email.attachments_count,
                    attachment_names=attachment_names,
                    attachment_types=[a.get("mime_type", "") for a in merged if a.get("mime_type")],
                    attachment_asset_ids=[a["asset_id"] for a in merged if a.get("asset_id")],
                    is_processed_by_ai=email.is_processed_by_ai,
                )
                add_or_update_email_document(doc)
                email.is_indexed = True
                email.save(update_fields=["is_indexed"])
            except Exception:
                pass  # Meilisearch failure doesn't fail the attachment save

            return {
                "status": "success",
                "newly_saved": len(newly_saved),
                "total_attachments": len(merged),
            }

        except Exception as e:
            return {"status": "error", "error": str(e)}

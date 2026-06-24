"""
Management command to inject a fake email and test the full post-fetch pipeline.

Use this after you've confirmed the Pub/Sub webhook and Gmail fetch work.
It lets you test and iterate on the Celery task chain without sending real emails:

    process_new_email_pipeline_task
        ├── Step 1: Attachment download  → Asset storage
        ├── Step 2: Meilisearch indexing
        └── Step 4: process_email_with_ai_task (if project-linked)
                ├── GmailProjectTaskAgent  → creates Tasks
                └── GmailSalesOrderAgent   → creates Sales Orders (if client-linked)

Usage:
    # Quickest smoke-test (uses first active Gmail account, no attachments, no AI)
    uv run python manage.py inject_test_email --sync

    # Test Meilisearch indexing + AI agents (project must exist)
    uv run python manage.py inject_test_email --project-id 5 --sync

    # Test with a dummy PDF attachment
    uv run python manage.py inject_test_email --with-pdf --project-id 5 --sync

    # Queue via Celery and wait for result (worker must be running)
    uv run python manage.py inject_test_email --project-id 5 --wait

    # Full example
    uv run python manage.py inject_test_email \\
        --account inbox@company.com \\
        --sender billing@vendor.com \\
        --sender-name "Vendor Billing" \\
        --subject "Invoice March 2026" \\
        --body "Please see attached invoice for March." \\
        --with-pdf \\
        --project-id 3 \\
        --sync
"""
import uuid
import time
import textwrap
import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

logger = logging.getLogger(__name__)


# A minimal valid single-page PDF — no external libraries needed
_MINIMAL_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type /Catalog /Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type /Pages /Kids [3 0 R] /Count 1>>endobj\n"
    b"3 0 obj<</Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
    b" /Contents 4 0 R /Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
    b"4 0 obj<</Length 44>>\nstream\n"
    b"BT /F1 12 Tf 100 700 Td (Test Invoice) Tj ET\n"
    b"endstream\nendobj\n"
    b"5 0 obj<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>endobj\n"
    b"xref\n0 6\n"
    b"0000000000 65535 f \n"
    b"0000000009 00000 n \n"
    b"0000000058 00000 n \n"
    b"0000000115 00000 n \n"
    b"0000000266 00000 n \n"
    b"0000000360 00000 n \n"
    b"trailer<</Size 6 /Root 1 0 R>>\nstartxref\n441\n%%EOF\n"
)


class Command(BaseCommand):
    help = "Inject a fake email into the DB and run the full post-fetch processing pipeline"

    def add_arguments(self, parser):
        parser.add_argument(
            "--account",
            metavar="EMAIL",
            default=None,
            help="GmailAccount email to attach the email to. Defaults to first active account.",
        )
        parser.add_argument(
            "--sender",
            metavar="EMAIL",
            default="billing@testvendor.com",
            help="Sender email address (default: billing@testvendor.com)",
        )
        parser.add_argument(
            "--sender-name",
            metavar="NAME",
            default="Test Vendor",
            help="Sender display name (default: Test Vendor)",
        )
        parser.add_argument(
            "--subject",
            default="[TEST] Invoice #TEST-001",
            help="Email subject line",
        )
        parser.add_argument(
            "--body",
            default=(
                "Hi team,\n\n"
                "Please see the attached invoice for your records.\n\n"
                "Amount due: $1,000.00\n"
                "Due date: 2026-07-01\n"
                "Reference: TEST-001\n\n"
                "Please confirm receipt.\n\n"
                "Regards,\nTest Vendor"
            ),
            help="Plain-text email body",
        )
        parser.add_argument(
            "--with-pdf",
            action="store_true",
            help=(
                "Create a real minimal PDF Asset in storage and pre-populate "
                "attachments_metadata on the email. "
                "The attachment download step in the pipeline will skip because "
                "the metadata is already set."
            ),
        )
        parser.add_argument(
            "--project-id",
            type=int,
            metavar="ID",
            default=None,
            help="Link the email to this project (required for AI agent steps).",
        )
        parser.add_argument(
            "--client-id",
            type=int,
            metavar="ID",
            default=None,
            help="Link the email to this client (required for Sales Order agent step).",
        )
        parser.add_argument(
            "--sync",
            action="store_true",
            help=(
                "Run the pipeline synchronously (inline) and print step results. "
                "Use this when Celery worker is not running, or for quick debugging."
            ),
        )
        parser.add_argument(
            "--wait",
            action="store_true",
            help=(
                "Queue tasks via Celery and wait up to 120s for results. "
                "Celery worker must be running. Prints final DB state when done."
            ),
        )

    # =========================================================================
    # Main
    # =========================================================================

    def handle(self, *args, **options):
        self._print_header("Gmail Post-Fetch Pipeline Test")

        gmail_account = self._resolve_account(options["account"])
        project = self._resolve_project(options["project_id"])
        client = self._resolve_client(options["client_id"])

        email_obj = self._create_email(gmail_account, options, project, client)

        if options["with_pdf"]:
            self._inject_pdf_attachment(email_obj)

        self.stdout.write("")

        if options["sync"]:
            self._run_sync(email_obj)
        elif options["wait"]:
            self._run_celery_and_wait(email_obj)
        else:
            self._run_celery_fire_and_forget(email_obj)

        self._print_db_state(email_obj)
        self._print_footer()

    # =========================================================================
    # Setup helpers
    # =========================================================================

    def _resolve_account(self, account_email):
        from integration.models import GmailAccount

        self._section("Gmail Account")

        qs = GmailAccount.objects.filter(is_active=True)
        if account_email:
            qs = qs.filter(email_address=account_email)

        account = qs.first()
        if not account:
            hint = f"'{account_email}'" if account_email else "any account"
            raise CommandError(
                f"No active GmailAccount found for {hint}. "
                "Connect one first, or run: manage.py check_gmail"
            )

        self._ok(f"account: {account.email_address} (id={account.id})")
        return account

    def _resolve_project(self, project_id):
        if not project_id:
            self._section("Project")
            self._warn("No --project-id given. AI agent steps will be SKIPPED.")
            return None

        from project.models import Project

        self._section("Project")
        try:
            project = Project.objects.get(id=project_id)
            self._ok(f"project: #{project.id} — {project.name}")
            return project
        except Project.DoesNotExist:
            raise CommandError(f"Project id={project_id} not found.")

    def _resolve_client(self, client_id):
        if not client_id:
            return None

        from user.models import User
        from user.constants import UserRoleChoices

        self._section("Client")
        try:
            client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
            self._ok(f"client: #{client.id} — {client.email}")
            return client
        except User.DoesNotExist:
            raise CommandError(
                f"Client id={client_id} not found or is not a CLIENT role user."
            )

    def _create_email(self, gmail_account, options, project, client):
        from integration.models import GmailEmail

        self._section("Creating fake GmailEmail")

        fake_msg_id = f"FAKE_{uuid.uuid4().hex[:16].upper()}"
        fake_thread_id = f"THREAD_{uuid.uuid4().hex[:12].upper()}"
        sender = options["sender"].lower()
        sender_name = options["sender_name"]
        subject = options["subject"]
        body = options["body"]

        email_obj = GmailEmail.objects.create(
            gmail_account=gmail_account,
            message_id=fake_msg_id,
            thread_id=fake_thread_id,
            sender_email=sender,
            sender_name=sender_name,
            subject=subject,
            body_text=body,
            body_html=f"<p>{body.replace(chr(10), '<br>')}</p>",
            received_at=timezone.now(),
            gmail_labels=["INBOX", "UNREAD"],
            raw_headers={
                "from": f"{sender_name} <{sender}>",
                "to": gmail_account.email_address,
                "subject": subject,
                "date": timezone.now().strftime("%a, %d %b %Y %H:%M:%S %z"),
            },
            # Keep 0 so the pipeline's "download from Gmail API" step is skipped.
            # If --with-pdf is set we pre-populate attachments_metadata directly.
            attachments_count=0,
            project=project,
            client=client,
            is_active=True,
        )

        self._ok(f"GmailEmail id={email_obj.id} created")
        self.stdout.write(f"    message_id : {fake_msg_id}")
        self.stdout.write(f"    from       : {sender_name} <{sender}>")
        self.stdout.write(f"    subject    : {subject}")
        if project:
            self.stdout.write(f"    project    : #{project.id} — {project.name}")
        if client:
            self.stdout.write(f"    client     : #{client.id} — {client.email}")

        return email_obj

    def _inject_pdf_attachment(self, email_obj):
        from django.core.files.base import ContentFile
        from django.contrib.contenttypes.models import ContentType
        from library.models import Asset

        self._section("Injecting dummy PDF attachment")

        filename = f"test_invoice_{uuid.uuid4().hex[:8]}.pdf"
        pdf_file = ContentFile(_MINIMAL_PDF, name=filename)
        email_ct = ContentType.objects.get_for_model(email_obj)

        asset = Asset(
            file_type="document",
            asset_type="document",
            content_type=email_ct,
            object_id=email_obj.id,
        )
        asset.file.save(filename, pdf_file, save=False)
        asset.save()

        email_obj.attachments_metadata = [
            {
                "attachment_id": f"fake_{uuid.uuid4().hex[:8]}",
                "filename": filename,
                "mime_type": "application/pdf",
                "size": len(_MINIMAL_PDF),
                "asset_id": asset.id,
            }
        ]
        email_obj.save(update_fields=["attachments_metadata"])

        self._ok(f"Asset id={asset.id} — {filename} ({len(_MINIMAL_PDF)} bytes)")
        self.stdout.write(
            "    attachments_metadata pre-populated. "
            "Pipeline attachment-download step will be skipped (attachments_count=0)."
        )

    # =========================================================================
    # Run modes
    # =========================================================================

    def _run_sync(self, email_obj):
        """Run all tasks inline so we can see step-by-step output immediately."""
        from integration.tasks import (
            process_new_email_pipeline_task,
            process_email_with_ai_task,
        )

        self._section("Running pipeline (synchronous)")

        # --- Pipeline task ---
        self.stdout.write("  → process_new_email_pipeline_task ...")
        t0 = time.time()
        try:
            result = process_new_email_pipeline_task(email_obj.id)
            elapsed = time.time() - t0
            self._ok(f"pipeline done in {elapsed:.1f}s")
            self._print_result(result)
        except Exception as exc:
            self._error(f"pipeline raised: {exc}")
            import traceback
            self.stdout.write(textwrap.indent(traceback.format_exc(), "    "))
            return

        # --- AI task (pipeline queues it via .delay() in sync mode, so run manually) ---
        if email_obj.project_id:
            self.stdout.write("")
            self.stdout.write("  → process_email_with_ai_task ...")
            t0 = time.time()
            try:
                ai_result = process_email_with_ai_task(email_obj.id)
                elapsed = time.time() - t0
                self._ok(f"AI task done in {elapsed:.1f}s")
                self._print_result(ai_result)
            except Exception as exc:
                self._error(f"AI task raised: {exc}")
                import traceback
                self.stdout.write(textwrap.indent(traceback.format_exc(), "    "))
        else:
            self.stdout.write(
                "  [skip] AI task — no project linked (pass --project-id to test this step)"
            )

    def _run_celery_and_wait(self, email_obj, timeout=120):
        """Queue the pipeline task via Celery and poll until it finishes."""
        from integration.tasks import process_new_email_pipeline_task

        self._section("Queuing via Celery (--wait mode)")

        task = process_new_email_pipeline_task.delay(email_obj.id)
        self._ok(f"Queued pipeline task — task_id={task.id}")
        self.stdout.write(f"  Waiting up to {timeout}s for result...")

        deadline = time.time() + timeout
        while time.time() < deadline:
            if task.ready():
                break
            time.sleep(2)
            self.stdout.write("  .", ending="")
            self.stdout.flush()

        self.stdout.write("")

        if task.ready():
            result = task.result
            if task.successful():
                self._ok("pipeline task succeeded")
            else:
                self._error(f"pipeline task failed: {task.result}")
            self._print_result(result)
        else:
            self._warn(
                f"Pipeline task did not finish within {timeout}s. "
                "Check Celery worker logs. "
                f"Task id: {task.id}"
            )

    def _run_celery_fire_and_forget(self, email_obj):
        """Queue the pipeline task and return immediately."""
        from integration.tasks import process_new_email_pipeline_task

        self._section("Queuing via Celery")

        task = process_new_email_pipeline_task.delay(email_obj.id)
        self._ok(f"pipeline task queued — task_id={task.id}")
        self.stdout.write(
            "  Celery worker will execute this in the background.\n"
            "  Re-run with --wait to block and see results, or --sync to run inline."
        )

    # =========================================================================
    # Output helpers
    # =========================================================================

    def _print_db_state(self, email_obj):
        """Re-read the email from DB and print its final state."""
        from integration.models import GmailEmail

        self._section("Final DB state")
        try:
            email = GmailEmail.objects.get(id=email_obj.id)
            self.stdout.write(f"  id                  : {email.id}")
            self.stdout.write(f"  processing_status   : {email.processing_status}")
            self.stdout.write(f"  is_processed_by_ai  : {email.is_processed_by_ai}")
            self.stdout.write(f"  is_indexed          : {email.is_indexed}")
            meta = email.attachments_metadata or []
            self.stdout.write(f"  attachments_metadata: {len(meta)} record(s)")
            for a in meta:
                self.stdout.write(
                    f"    - {a.get('filename')} | asset_id={a.get('asset_id')} | "
                    f"mime={a.get('mime_type')}"
                )
            if email.ai_processing_result:
                self.stdout.write("  ai_processing_result:")
                task_r = email.ai_processing_result.get("task_agent", {})
                order_r = email.ai_processing_result.get("sales_order_agent", {})
                self.stdout.write(
                    f"    task_agent   success={task_r.get('success')}  "
                    f"tasks_created={task_r.get('tasks_created', 'n/a')}"
                )
                self.stdout.write(
                    f"    sales_agent  success={order_r.get('success')}  "
                    f"skipped={order_r.get('skipped', False)}"
                )
            self.stdout.write(
                f"\n  Admin: /admin/integration/gmailemail/{email.id}/change/"
            )
        except Exception as exc:
            self._error(f"Could not re-read email: {exc}")

    def _print_result(self, result):
        if not result:
            return
        for k, v in (result.items() if isinstance(result, dict) else []):
            line = f"    {k}: {v}"
            self.stdout.write(line)

    def _print_header(self, title):
        self.stdout.write("\n" + "=" * 65)
        self.stdout.write(self.style.MIGRATE_HEADING(f"  {title}"))
        self.stdout.write("=" * 65)

    def _print_footer(self):
        self.stdout.write("\n" + "=" * 65)
        self.stdout.write(self.style.SUCCESS("  Done."))
        self.stdout.write("=" * 65 + "\n")

    def _section(self, title):
        self.stdout.write(self.style.HTTP_INFO(f"\n[ {title} ]"))

    def _ok(self, msg):
        self.stdout.write(self.style.SUCCESS(f"  ✓ {msg}"))

    def _warn(self, msg):
        self.stdout.write(self.style.WARNING(f"  ! {msg}"))

    def _error(self, msg):
        self.stdout.write(self.style.ERROR(f"  ✗ {msg}"))

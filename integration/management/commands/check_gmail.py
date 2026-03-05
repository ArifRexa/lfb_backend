"""
Management command to test Gmail service account connection and watch status.

Usage:
    uv run python manage.py check_gmail
    uv run python manage.py check_gmail --renew-watch
    uv run python manage.py check_gmail --fetch-emails --limit 5
    uv run python manage.py check_gmail --setup-watch
"""
import json
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = "Test Gmail service account connection, watch status, and optionally fetch recent emails"

    def add_arguments(self, parser):
        parser.add_argument(
            "--renew-watch",
            action="store_true",
            help="Renew the Gmail push notification watch after testing",
        )
        parser.add_argument(
            "--setup-watch",
            action="store_true",
            help="Set up a new Gmail push notification watch",
        )
        parser.add_argument(
            "--fetch-emails",
            action="store_true",
            help="Fetch recent emails to verify data access",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=3,
            help="Number of recent emails to fetch (default: 3)",
        )

    def handle(self, *args, **options):
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.MIGRATE_HEADING("Gmail Service Account Health Check"))
        self.stdout.write("=" * 60 + "\n")

        # Step 1: Check DB config
        self._check_db_config()

        # Step 2: Test connection
        connected = self._test_connection()
        if not connected:
            return

        # Step 3: Check watch status
        self._check_watch_status(
            setup=options["setup_watch"],
            renew=options["renew_watch"],
        )

        # Step 4: Optionally fetch emails
        if options["fetch_emails"]:
            self._fetch_recent_emails(limit=options["limit"])

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.SUCCESS("Health check complete."))
        self.stdout.write("=" * 60 + "\n")

    # -------------------------------------------------------------------------
    # Internal helpers
    # -------------------------------------------------------------------------

    def _check_db_config(self):
        self.stdout.write(self.style.HTTP_INFO("[ 1 ] Checking ServiceAccountConfig in DB..."))
        try:
            from integration.models import ServiceAccountConfig

            configs = ServiceAccountConfig.objects.all()
            if not configs.exists():
                self.stdout.write(self.style.WARNING("    No ServiceAccountConfig found in DB."))
                self.stdout.write("    Fallback to settings.GMAIL_SERVICE_ACCOUNT_FILE / GMAIL_DELEGATED_USER")
                return

            active = configs.filter(is_active=True).first()
            if not active:
                self.stdout.write(self.style.WARNING(f"    {configs.count()} config(s) found but NONE is active."))
                return

            self.stdout.write(self.style.SUCCESS(f"    Active config found:"))
            self.stdout.write(f"      Service account : {active.service_account_email}")
            self.stdout.write(f"      Delegated user  : {active.delegated_user_email}")
            self.stdout.write(f"      is_watching     : {active.is_watching}")
            self.stdout.write(f"      history_id      : {active.history_id or '(none)'}")
            if active.watch_expiration:
                remaining = active.watch_expiration - timezone.now()
                hours = remaining.total_seconds() / 3600
                self.stdout.write(
                    f"      watch_expiration: {active.watch_expiration} "
                    f"({'%.1f' % hours}h remaining)"
                )
            else:
                self.stdout.write("      watch_expiration: (not set)")

            # Warn if scopes look unusual
            if active.scopes:
                self.stdout.write(f"      scopes          : {active.scopes}")
            else:
                self.stdout.write("      scopes          : (using defaults)")

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    DB check failed: {e}"))

    def _test_connection(self) -> bool:
        self.stdout.write(self.style.HTTP_INFO("\n[ 2 ] Testing service account connection..."))
        try:
            from integration.services.gmail_service_account import GmailServiceAccountService

            result = GmailServiceAccountService.test_connection()

            if result["success"]:
                self.stdout.write(self.style.SUCCESS("    Connection OK"))
                self.stdout.write(f"      email          : {result.get('email')}")
                self.stdout.write(f"      messages_total : {result.get('messages_total')}")
                self.stdout.write(f"      threads_total  : {result.get('threads_total')}")
                self.stdout.write(f"      history_id     : {result.get('history_id')}")
                return True
            else:
                self.stdout.write(self.style.ERROR(f"    Connection FAILED: {result.get('error')}"))
                self._print_fix_tips(result.get("error", ""))
                return False

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    Exception during connection test: {e}"))
            self._print_fix_tips(str(e))
            return False

    def _check_watch_status(self, setup: bool = False, renew: bool = False):
        self.stdout.write(self.style.HTTP_INFO("\n[ 3 ] Checking Gmail watch (push notifications)..."))
        try:
            from integration.models import ServiceAccountConfig
            from integration.services.gmail_watch import GmailWatchService
            import asyncio

            config = ServiceAccountConfig.objects.filter(is_active=True).first()
            if not config:
                self.stdout.write(self.style.WARNING("    No active ServiceAccountConfig - skipping watch check."))
                return

            is_watching = config.is_watching
            exp = config.watch_expiration

            if not is_watching:
                self.stdout.write(self.style.WARNING("    Watch is NOT active (is_watching=False in DB)."))
            else:
                self.stdout.write(self.style.SUCCESS("    Watch is active in DB."))

            if exp:
                remaining = exp - timezone.now()
                hours = remaining.total_seconds() / 3600
                if hours < 0:
                    self.stdout.write(self.style.ERROR(f"    Watch EXPIRED {abs(hours):.1f}h ago - needs renewal!"))
                elif hours < 24:
                    self.stdout.write(self.style.WARNING(f"    Watch expires in {hours:.1f}h - renew soon."))
                else:
                    self.stdout.write(f"    Expires in {hours:.1f}h ({exp})")
            else:
                self.stdout.write(self.style.WARNING("    No expiration timestamp recorded."))

            if setup or (not is_watching):
                self.stdout.write("\n    Setting up new watch...")
                result = asyncio.run(GmailWatchService.setup_watch_service_account(config))
                if result.get("success"):
                    self.stdout.write(self.style.SUCCESS(
                        f"    Watch set up. history_id={result.get('history_id')}, "
                        f"expires={result.get('expiration')}"
                    ))
                else:
                    self.stdout.write(self.style.ERROR(f"    Watch setup failed: {result}"))

            elif renew:
                self.stdout.write("\n    Renewing watch...")
                result = asyncio.run(GmailWatchService.setup_watch_service_account(config))
                if result.get("success"):
                    self.stdout.write(self.style.SUCCESS(
                        f"    Watch renewed. history_id={result.get('history_id')}, "
                        f"expires={result.get('expiration')}"
                    ))
                else:
                    self.stdout.write(self.style.ERROR(f"    Watch renewal failed: {result}"))

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    Watch check failed: {e}"))

    def _fetch_recent_emails(self, limit: int = 3):
        self.stdout.write(self.style.HTTP_INFO(f"\n[ 4 ] Fetching {limit} most recent emails via API..."))
        try:
            from integration.services.gmail_service_account import GmailServiceAccountService

            service = GmailServiceAccountService.get_gmail_service()
            response = service.users().messages().list(
                userId="me",
                labelIds=["INBOX"],
                maxResults=limit,
            ).execute()

            messages = response.get("messages", [])
            if not messages:
                self.stdout.write(self.style.WARNING("    No messages found in INBOX."))
                return

            self.stdout.write(self.style.SUCCESS(f"    Found {len(messages)} message(s) (showing up to {limit}):"))
            for msg_stub in messages:
                msg_id = msg_stub["id"]
                msg = service.users().messages().get(
                    userId="me",
                    id=msg_id,
                    format="metadata",
                    metadataHeaders=["From", "Subject", "Date"],
                ).execute()

                headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
                snippet = msg.get("snippet", "")[:80]
                self.stdout.write(
                    f"\n      ID      : {msg_id}\n"
                    f"      From    : {headers.get('From', '?')}\n"
                    f"      Subject : {headers.get('Subject', '?')}\n"
                    f"      Date    : {headers.get('Date', '?')}\n"
                    f"      Snippet : {snippet}..."
                )

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    Failed to fetch emails: {e}"))

    def _print_fix_tips(self, error_msg: str):
        self.stdout.write(self.style.WARNING("\n  Troubleshooting tips:"))
        if "403" in error_msg or "forbidden" in error_msg.lower():
            self.stdout.write("    - Domain-wide delegation may not be enabled for the service account.")
            self.stdout.write("    - Verify scopes in Google Workspace Admin > Security > API controls.")
            self.stdout.write("    - Scopes needed: gmail.readonly, gmail.modify")
        elif "401" in error_msg or "unauthorized" in error_msg.lower():
            self.stdout.write("    - Credentials JSON may be invalid or expired.")
            self.stdout.write("    - Regenerate the service account key in Google Cloud Console.")
        elif "not found" in error_msg.lower() or "404" in error_msg:
            self.stdout.write("    - The delegated user email may not exist in the Google Workspace.")
        else:
            self.stdout.write("    - Check GMAIL_SERVICE_ACCOUNT_FILE path in settings.")
            self.stdout.write("    - Ensure GMAIL_DELEGATED_USER is a valid Workspace user.")
            self.stdout.write("    - Verify the service account has Gmail API enabled in Google Cloud Console.")

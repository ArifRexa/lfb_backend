"""
Management command to create/update ServiceAccountConfig from environment variables
and optionally set up Gmail Pub/Sub watch.

Usage:
    # Create config from env vars (reads GMAIL_SERVICE_ACCOUNT_FILE & GMAIL_DELEGATED_USER)
    uv run python manage.py setup_service_account

    # Create config AND set up Gmail watch (Pub/Sub notifications)
    uv run python manage.py setup_service_account --setup-watch

    # Override delegated user email
    uv run python manage.py setup_service_account --delegated-user someone@wearelfb.com

    # Force overwrite existing config
    uv run python manage.py setup_service_account --force
"""
import asyncio
import json

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Create or update ServiceAccountConfig from environment variables "
        "and optionally set up Gmail Pub/Sub watch."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--setup-watch",
            action="store_true",
            help="Also set up Gmail Pub/Sub watch after creating the config",
        )
        parser.add_argument(
            "--delegated-user",
            type=str,
            default=None,
            help="Override GMAIL_DELEGATED_USER from settings",
        )
        parser.add_argument(
            "--sa-file",
            type=str,
            default=None,
            help="Override GMAIL_SERVICE_ACCOUNT_FILE from settings",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Overwrite credentials even if config already exists",
        )

    def handle(self, *args, **options):
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.MIGRATE_HEADING("Gmail Service Account Setup"))
        self.stdout.write("=" * 60 + "\n")

        # Step 1: Resolve settings
        sa_file = options["sa_file"] or getattr(
            settings, "GMAIL_SERVICE_ACCOUNT_FILE", ""
        )
        delegated_user = options["delegated_user"] or getattr(
            settings, "GMAIL_DELEGATED_USER", ""
        )

        if not sa_file:
            self.stdout.write(
                self.style.ERROR(
                    "GMAIL_SERVICE_ACCOUNT_FILE is not set. "
                    "Set it in .env or pass --sa-file."
                )
            )
            return

        if not delegated_user:
            self.stdout.write(
                self.style.ERROR(
                    "GMAIL_DELEGATED_USER is not set. "
                    "Set it in .env or pass --delegated-user."
                )
            )
            return

        self.stdout.write(f"  Service account file : {sa_file}")
        self.stdout.write(f"  Delegated user       : {delegated_user}")

        # Step 2: Read credentials file
        self.stdout.write(self.style.HTTP_INFO("\n[ 1 ] Reading service account credentials..."))
        try:
            with open(sa_file) as f:
                creds_data = json.load(f)
        except FileNotFoundError:
            self.stdout.write(
                self.style.ERROR(f"  File not found: {sa_file}")
            )
            self.stdout.write(
                "  Make sure the service account JSON key file exists at that path."
            )
            return
        except json.JSONDecodeError as e:
            self.stdout.write(
                self.style.ERROR(f"  Invalid JSON in {sa_file}: {e}")
            )
            return

        service_account_email = creds_data.get("client_email", "")
        if not service_account_email:
            self.stdout.write(
                self.style.ERROR(
                    "  credentials file has no 'client_email' field — is this a valid SA key?"
                )
            )
            return

        self.stdout.write(
            self.style.SUCCESS(f"  Service account email: {service_account_email}")
        )

        # Step 3: Create or update ServiceAccountConfig
        self.stdout.write(self.style.HTTP_INFO("\n[ 2 ] Creating/updating ServiceAccountConfig..."))

        from integration.models import ServiceAccountConfig

        existing = ServiceAccountConfig.objects.filter(
            delegated_user_email=delegated_user
        ).first()

        if existing and not options["force"]:
            self.stdout.write(
                self.style.SUCCESS(
                    f"  Config already exists (id={existing.id}, "
                    f"is_active={existing.is_active}, "
                    f"is_watching={existing.is_watching})"
                )
            )
            # Ensure it's active
            if not existing.is_active:
                existing.is_active = True
                existing.save(update_fields=["is_active"])
                self.stdout.write("  Reactivated existing config.")
            config = existing
        else:
            config, created = ServiceAccountConfig.objects.update_or_create(
                delegated_user_email=delegated_user,
                defaults={
                    "service_account_email": service_account_email,
                    "credentials_json": json.dumps(creds_data),
                    "is_active": True,
                    "scopes": [
                        "https://www.googleapis.com/auth/gmail.readonly",
                        "https://www.googleapis.com/auth/gmail.modify",
                    ],
                },
            )
            action = "Created" if created else "Updated"
            self.stdout.write(
                self.style.SUCCESS(f"  {action} ServiceAccountConfig (id={config.id})")
            )

        # Step 4: Test connection
        self.stdout.write(self.style.HTTP_INFO("\n[ 3 ] Testing service account connection..."))
        from integration.services.gmail_service_account import GmailServiceAccountService

        result = GmailServiceAccountService.test_connection(config)

        if result["success"]:
            self.stdout.write(self.style.SUCCESS("  Connection OK"))
            self.stdout.write(f"    Email          : {result.get('email')}")
            self.stdout.write(f"    Messages total : {result.get('messages_total')}")
            self.stdout.write(f"    History ID     : {result.get('history_id')}")
        else:
            self.stdout.write(
                self.style.ERROR(f"  Connection FAILED: {result.get('error')}")
            )
            self.stdout.write(
                self.style.WARNING(
                    "\n  Troubleshooting:\n"
                    "    1. Enable Gmail API in GCP Console\n"
                    "    2. Enable domain-wide delegation for the service account\n"
                    "    3. In Google Workspace Admin > Security > API Controls > Domain-wide Delegation,\n"
                    "       add the service account client_id with scopes:\n"
                    "         https://www.googleapis.com/auth/gmail.readonly\n"
                    "         https://www.googleapis.com/auth/gmail.modify\n"
                    f"    4. Verify {delegated_user} is a valid Google Workspace user"
                )
            )
            if not options["setup_watch"]:
                return

        # Step 5: Optionally set up watch
        if options["setup_watch"]:
            self.stdout.write(self.style.HTTP_INFO("\n[ 4 ] Setting up Gmail Pub/Sub watch..."))

            topic = getattr(settings, "GMAIL_PUBSUB_TOPIC", "")
            if not topic:
                self.stdout.write(
                    self.style.ERROR(
                        "  GMAIL_PUBSUB_TOPIC not set. "
                        "Set GCP_PROJECT_ID or GMAIL_PUBSUB_TOPIC in .env."
                    )
                )
                return

            self.stdout.write(f"  Pub/Sub topic: {topic}")

            from integration.services.gmail_watch import GmailWatchService

            try:
                watch_result = asyncio.run(
                    GmailWatchService.setup_watch_service_account(config)
                )

                if watch_result.get("success"):
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"  Watch set up successfully!\n"
                            f"    History ID      : {watch_result.get('history_id')}\n"
                            f"    Watch expires at: {watch_result.get('expiration')}\n"
                            f"    Email monitored : {watch_result.get('email')}"
                        )
                    )
                else:
                    self.stdout.write(
                        self.style.ERROR(f"  Watch setup failed: {watch_result}")
                    )
            except Exception as e:
                self.stdout.write(self.style.ERROR(f"  Watch setup error: {e}"))
                self.stdout.write(
                    self.style.WARNING(
                        "\n  Common causes:\n"
                        "    1. gmail-api-push@system.gserviceaccount.com needs\n"
                        "       'Pub/Sub Publisher' role on the topic\n"
                        "    2. Pub/Sub topic doesn't exist in GCP\n"
                        "    3. Gmail API not enabled in GCP project"
                    )
                )
                return
        else:
            self.stdout.write(
                self.style.HTTP_INFO(
                    "\n  Tip: Run with --setup-watch to also enable Pub/Sub notifications."
                )
            )

        # Summary
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.SUCCESS("Setup complete!"))
        self.stdout.write("=" * 60)
        self.stdout.write(
            f"\n  Config ID        : {config.id}"
            f"\n  Service account  : {config.service_account_email}"
            f"\n  Delegated user   : {config.delegated_user_email}"
            f"\n  is_active        : {config.is_active}"
            f"\n  is_watching      : {config.is_watching}"
        )
        if config.watch_expiration:
            self.stdout.write(f"  Watch expires    : {config.watch_expiration}")

        self.stdout.write(
            "\n  Next steps:"
            "\n    1. Ensure Pub/Sub subscription points to your webhook URL:"
            "\n       POST https://<your-domain>/api/v1/integration/gmail/pubsub/webhook/"
            "\n    2. Grant gmail-api-push@system.gserviceaccount.com"
            "\n       Pub/Sub Publisher role on your topic"
            "\n    3. Send a test email to verify the pipeline\n"
        )

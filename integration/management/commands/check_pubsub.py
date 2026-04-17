"""
Management command to test Gmail Pub/Sub push notification pipeline.

Checks:
  1. ServiceAccountConfig watch status
  2. Simulates a Pub/Sub push locally (hits the Django webhook view directly)
  3. Tests if the public webhook URL is reachable (optional)
  4. Re-registers the Gmail watch against GCP Pub/Sub topic

Usage:
    uv run python manage.py check_pubsub
    uv run python manage.py check_pubsub --check-url
    uv run python manage.py check_pubsub --renew-watch
    uv run python manage.py check_pubsub --simulate-push
"""
import base64
import json
import logging

from django.core.management.base import BaseCommand
from django.test import RequestFactory
from django.utils import timezone

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Test Gmail Pub/Sub push notification pipeline end-to-end"

    def add_arguments(self, parser):
        parser.add_argument(
            "--check-url",
            action="store_true",
            help="Test if the public webhook URL is reachable from this server",
        )
        parser.add_argument(
            "--renew-watch",
            action="store_true",
            help="Re-register Gmail watch with GCP Pub/Sub topic",
        )
        parser.add_argument(
            "--simulate-push",
            action="store_true",
            help="Simulate a Pub/Sub push message hitting the Django webhook view",
        )

    def handle(self, *args, **options):
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.MIGRATE_HEADING("Gmail Pub/Sub Pipeline Check"))
        self.stdout.write("=" * 60 + "\n")

        config = self._check_config()

        self._check_watch_state(config)

        if options["check_url"]:
            self._check_webhook_url()

        if options["simulate_push"]:
            self._simulate_push(config)
        else:
            self._simulate_push(config)  # always run local simulation

        if options["renew_watch"]:
            self._renew_watch(config)

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.SUCCESS("Pub/Sub check complete."))
        self.stdout.write("=" * 60 + "\n")

    # -------------------------------------------------------------------------

    def _check_config(self):
        self.stdout.write(self.style.HTTP_INFO("[ 1 ] ServiceAccountConfig..."))
        try:
            from integration.models import ServiceAccountConfig

            config = ServiceAccountConfig.objects.filter(is_active=True).first()
            if not config:
                self.stdout.write(self.style.ERROR("    No active ServiceAccountConfig found. Aborting."))
                raise SystemExit(1)

            self.stdout.write(self.style.SUCCESS(f"    OK  delegated_user : {config.delegated_user_email}"))
            self.stdout.write(f"         service_acct  : {config.service_account_email}")
            self.stdout.write(f"         is_watching   : {config.is_watching}")
            self.stdout.write(f"         history_id    : {config.history_id or '(none)'}")
            return config

        except SystemExit:
            raise
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    DB error: {e}"))
            raise SystemExit(1)

    def _check_watch_state(self, config):
        self.stdout.write(self.style.HTTP_INFO("\n[ 2 ] Watch state..."))
        from django.conf import settings

        topic = getattr(settings, "GMAIL_PUBSUB_TOPIC", "(not set)")
        webhook_base = getattr(settings, "GMAIL_WEBHOOK_BASE_URL", "(not set in settings)")

        self.stdout.write(f"    Pub/Sub topic    : {topic}")
        self.stdout.write(f"    Webhook base URL : {webhook_base}")
        self.stdout.write(f"    Full endpoint    : {webhook_base}/api/v1/integration/gmail/pubsub/webhook/")

        if not config.is_watching:
            self.stdout.write(self.style.WARNING("    Watch NOT active — run --renew-watch to fix."))
        else:
            self.stdout.write(self.style.SUCCESS("    Watch active in DB."))

        if config.watch_expiration:
            remaining = config.watch_expiration - timezone.now()
            hours = remaining.total_seconds() / 3600
            if hours < 0:
                self.stdout.write(self.style.ERROR(f"    Watch EXPIRED {abs(hours):.1f}h ago — run --renew-watch!"))
            elif hours < 24:
                self.stdout.write(self.style.WARNING(f"    Watch expires in {hours:.1f}h — renew soon."))
            else:
                self.stdout.write(f"    Expires in {hours:.1f}h")
        else:
            self.stdout.write(self.style.WARNING(
                "    watch_expiration not saved — watch may have been set up outside this system, "
                "or Gmail did not return expiration. Run --renew-watch to reset."
            ))

    def _check_webhook_url(self):
        """Hit the public webhook URL with a test payload to see if it's reachable."""
        self.stdout.write(self.style.HTTP_INFO("\n[ 3 ] Testing public webhook URL reachability..."))
        try:
            import httpx
            from django.conf import settings

            base = getattr(settings, "GMAIL_WEBHOOK_BASE_URL", None)
            if not base:
                self.stdout.write(self.style.WARNING(
                    "    GMAIL_WEBHOOK_BASE_URL not set in settings — skipping URL check."
                ))
                return

            url = f"{base.rstrip('/')}/api/v1/integration/gmail/pubsub/webhook/"

            # Send an empty POST — should return 400 (missing data), not 404/502/timeout
            self.stdout.write(f"    POST {url}")
            resp = httpx.post(url, json={}, timeout=10)

            if resp.status_code in (200, 400):
                self.stdout.write(self.style.SUCCESS(
                    f"    Reachable — status {resp.status_code} (expected 400 for empty payload)"
                ))
            elif resp.status_code == 404:
                self.stdout.write(self.style.ERROR(
                    "    404 Not Found — URL path is wrong or Django routing is broken."
                ))
            elif resp.status_code == 403:
                self.stdout.write(self.style.ERROR(
                    "    403 Forbidden — CSRF or auth blocking the endpoint. "
                    "Ensure @csrf_exempt / AllowAny is set on pubsub_webhook."
                ))
            elif resp.status_code == 502:
                self.stdout.write(self.style.ERROR(
                    "    502 Bad Gateway — reverse proxy (Traefik/Nginx) can't reach Django."
                ))
            else:
                self.stdout.write(self.style.WARNING(f"    Unexpected status: {resp.status_code} — {resp.text[:200]}"))

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    Could not reach URL: {e}"))
            self.stdout.write(self.style.WARNING(
                "    If this server is behind a firewall/NAT, the public URL test must be "
                "done from an external machine. The local simulation below will still work."
            ))

    def _simulate_push(self, config):
        """
        Simulate a Pub/Sub push message by calling the Django webhook view directly
        (in-process, no HTTP). This verifies that the view logic works correctly.
        """
        self.stdout.write(self.style.HTTP_INFO("\n[ 4 ] Simulating Pub/Sub push (local in-process test)..."))
        try:
            from integration.views.gmail import GmailViewSet
            from rest_framework.test import APIRequestFactory
            from rest_framework.request import Request
            from rest_framework.parsers import JSONParser

            email_address = config.delegated_user_email
            history_id = config.history_id or "999999"

            # Build the Pub/Sub push payload exactly as Google sends it
            notification_data = json.dumps({
                "emailAddress": email_address,
                "historyId": history_id,
            }).encode("utf-8")

            encoded_data = base64.b64encode(notification_data).decode("utf-8")

            payload = {
                "message": {
                    "data": encoded_data,
                    "messageId": "simulate-test-001",
                    "publishTime": "2026-01-01T00:00:00.000Z",
                },
                "subscription": "projects/marine-order-484308-e9/subscriptions/gmail-notifications-subscription",
            }

            self.stdout.write(f"    Payload email     : {email_address}")
            self.stdout.write(f"    Payload historyId : {history_id}")

            factory = APIRequestFactory()
            request = factory.post(
                "/api/v1/integration/gmail/pubsub/webhook/",
                data=payload,
                format="json",
            )

            view = GmailViewSet.as_view(
                {"post": "pubsub_webhook"},
                authentication_classes=[],
                permission_classes=[],
            )

            response = view(request)

            if response.status_code == 200:
                self.stdout.write(self.style.SUCCESS(
                    f"    Webhook returned 200 OK — Django accepted the push notification."
                ))
                self.stdout.write(f"    Response: {response.data}")
                self.stdout.write(self.style.SUCCESS(
                    "\n    Pipeline status: Django webhook is working correctly."
                    "\n    If emails are still not arriving, the issue is UPSTREAM:"
                    "\n      a) Gmail watch is expired → run --renew-watch"
                    "\n      b) GCP Pub/Sub cannot reach your server URL"
                    "\n      c) The subscription push endpoint URL is wrong in GCP"
                ))
            elif response.status_code == 400:
                self.stdout.write(self.style.WARNING(
                    f"    Webhook returned 400 — payload was rejected: {response.data}"
                ))
            else:
                self.stdout.write(self.style.ERROR(
                    f"    Webhook returned {response.status_code}: {response.data}"
                ))

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    Simulation failed: {e}"))
            import traceback
            self.stdout.write(traceback.format_exc())

    def _renew_watch(self, config):
        self.stdout.write(self.style.HTTP_INFO("\n[ 5 ] Renewing Gmail watch with GCP Pub/Sub..."))
        try:
            import asyncio
            from integration.services.gmail_watch import GmailWatchService

            result = asyncio.run(GmailWatchService.setup_watch_service_account(config))

            if result.get("success"):
                self.stdout.write(self.style.SUCCESS(
                    f"    Watch renewed successfully.\n"
                    f"    historyId  : {result.get('history_id')}\n"
                    f"    Expires at : {result.get('expiration')}"
                ))
                self.stdout.write(self.style.SUCCESS(
                    "\n    Next step: verify GCP shows the subscription is receiving messages."
                    "\n    In GCP Console > Pub/Sub > gmail-notifications-subscription > Metrics"
                    "\n    look for 'Push request count' — it should show 200 responses."
                ))
            else:
                self.stdout.write(self.style.ERROR(f"    Watch renewal failed: {result}"))

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"    Renewal error: {e}"))
            self.stdout.write(self.style.WARNING(
                "    Common causes:\n"
                "    - Service account does not have Pub/Sub Publisher role on the topic\n"
                "    - Topic name in settings is wrong\n"
                "    - gmail.googleapis.com API not enabled in GCP project"
            ))

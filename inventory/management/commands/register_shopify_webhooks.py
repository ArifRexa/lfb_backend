import os
from django.core.management.base import BaseCommand, CommandError

from inventory.integration.shopify import (
    WEBHOOK_TOPIC_INVENTORY_UPDATE,
    ensure_inventory_webhook,
    get_access_token,
    stores as configured_stores,
)

DEFAULT_CALLBACK_URL = os.getenv("SHOPIFY_APP_INVENTORY_CALLBACK_URL")


class Command(BaseCommand):
    help = "Register a Shopify inventory update webhook pointing at the provided callback URL."

    def add_arguments(self, parser):
        parser.add_argument(
            "store_code",
            nargs="?",
            default=None,
            help="Shopify store subdomain (without .myshopify.com). If omitted, all configured stores are used.",
        )
        parser.add_argument(
            "--callback-url",
            dest="callback_url",
            default=None,
            help=(
                "Webhook callback URL. Defaults to env SHOPIFY_INVENTORY_WEBHOOK_URL "
                f"or {DEFAULT_CALLBACK_URL}."
            ),
        )
        parser.add_argument(
            "--access-token",
            dest="access_token",
            default=None,
            help="Shopify access token. Defaults to env SHOPIFY_ACCESS_TOKEN or per-store SHOPIFY_ACCESS_TOKEN_<STORE_CODE>.",
        )

    def handle(self, *args, **options):
        store_code = options["store_code"]
        callback_url = (
            options.get("callback_url")
            or os.getenv("SHOPIFY_INVENTORY_WEBHOOK_URL")
            or DEFAULT_CALLBACK_URL
        )

        if not callback_url:
            raise CommandError(
                "Callback URL is required. Pass --callback-url or set SHOPIFY_INVENTORY_WEBHOOK_URL."
            )

        store_list = [store_code] if store_code else configured_stores
        if not store_list:
            raise CommandError(
                "No stores configured. Provide a store_code or populate inventory.integration.shopify.stores."
            )

        for store in store_list:
            access_token = self._resolve_access_token(
                store, options.get("access_token")
            )
            self.stdout.write(
                f"Ensuring webhook '{WEBHOOK_TOPIC_INVENTORY_UPDATE}' for '{store}' points to {callback_url}..."
            )

            webhook, created = ensure_inventory_webhook(
                store, access_token, callback_url
            )
            status = "created" if created else "already exists"
            self.stdout.write(
                self.style.SUCCESS(
                    f"{status.title()} webhook id={webhook.get('id')} topic={webhook.get('topic')}"
                )
            )

    @staticmethod
    def _resolve_access_token(store_code: str, cli_token: str | None) -> str:
        if cli_token:
            return cli_token

        env_key = f"SHOPIFY_ACCESS_TOKEN_{store_code.replace('-', '_').upper()}"
        access_token = os.getenv(env_key) or os.getenv("SHOPIFY_ACCESS_TOKEN")
        if access_token:
            return access_token

        try:
            return get_access_token(store_code)
        except Exception as exc:  # noqa: BLE001
            raise CommandError(
                f"Access token is required for store '{store_code}' "
                f"(pass --access-token, set {env_key}, or SHOPIFY_ACCESS_TOKEN). "
                f"Automatic fetch failed: {exc}"
            ) from exc

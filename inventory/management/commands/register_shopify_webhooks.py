import os

from django.core.management.base import BaseCommand, CommandError

from inventory.integration.shopify import (
    SHOPIFY_ORDER_WEBHOOK_URL,
    ShopifyWebhookTopics,
    ensure_webhooks,
    get_access_token,
)
from user.models import ClientUser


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
            default=SHOPIFY_ORDER_WEBHOOK_URL,
            help=(
                "Webhook callback URL. Defaults to env SHOPIFY_INVENTORY_WEBHOOK_URL "
                f"or {SHOPIFY_ORDER_WEBHOOK_URL}."
            ),
        )
        parser.add_argument(
            "--access-token",
            dest="access_token",
            default=None,
            help="Shopify access token. Defaults to env SHOPIFY_ACCESS_TOKEN or per-store SHOPIFY_ACCESS_TOKEN_<STORE_CODE>.",
        )

    def handle(self, *args, **options):
        store_codes = [options["store_code"]]
        if not store_codes:
            store_codes = [
                store.code
                for store in ClientUser.objects.filter(is_shopify_inventory=True).only(
                    "shopify_store_code"
                )
            ]
            self.stdout.write(f"Registering webhooks for {store_codes}...")

        for store_code in store_codes:
            access_token = self._resolve_access_token(
                store_code, options.get("access_token")
            )
            self.stdout.write(f"Ensuring webhooks for {store_code}...")
            ensure_webhooks(
                store_code,
                access_token,
                topics=[ShopifyWebhookTopics.ORDERS_CREATE],
                callback_url=SHOPIFY_ORDER_WEBHOOK_URL,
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

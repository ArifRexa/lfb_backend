import os

from django.core.management.base import BaseCommand, CommandError

from inventory.integration.shopify import (
    WEBHOOK_TOPIC_ORDERS_CREATE,
    ensure_order_create_webhook,
    get_access_token,
)


def normalize_store_code(value: str) -> str:
    """Accept subdomain or full *.myshopify.com domain."""
    store = value.strip().lower()
    suffix = ".myshopify.com"
    if store.endswith(suffix):
        store = store[: -len(suffix)]
    return store


class Command(BaseCommand):
    help = (
        "Register a Shopify orders/create webhook for a store. "
        "Access token is fetched from Shopify via client credentials."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "store_code",
            help=(
                "Shopify store subdomain or full domain "
                "(e.g. lfb-store-2 or lfb-store-2.myshopify.com)."
            ),
        )
        parser.add_argument(
            "--callback-url",
            dest="callback_url",
            default=None,
            help=(
                "Webhook callback URL. Defaults to env SHOPIFY_ORDER_WEBHOOK_URL."
            ),
        )

    def handle(self, *args, **options):
        store = normalize_store_code(options["store_code"])
        if not store:
            raise CommandError("store_code is required.")

        callback_url = options.get("callback_url") or os.getenv(
            "SHOPIFY_ORDER_WEBHOOK_URL"
        )
        if not callback_url:
            raise CommandError(
                "Callback URL is required. Pass --callback-url or set SHOPIFY_ORDER_WEBHOOK_URL."
            )

        try:
            access_token = get_access_token(store)
        except Exception as exc:  # noqa: BLE001
            raise CommandError(
                f"Failed to fetch Shopify access token for store '{store}': {exc}"
            ) from exc

        self.stdout.write(
            f"Ensuring webhook '{WEBHOOK_TOPIC_ORDERS_CREATE}' for '{store}' "
            f"points to {callback_url}..."
        )

        webhook, created = ensure_order_create_webhook(
            store, access_token, callback_url
        )
        status = "created" if created else "already exists"
        self.stdout.write(
            self.style.SUCCESS(
                f"{status.title()} webhook id={webhook.get('id')} "
                f"topic={webhook.get('topic')}"
            )
        )

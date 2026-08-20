from django.core.management.base import BaseCommand, CommandError

from inventory.integration.shopify import (
    SHOPIFY_ORDER_WEBHOOK_URL,
    ShopifyWebhookTopics,
    ensure_webhooks,
    get_access_token,
)
from user.models import ClientUser


class Command(BaseCommand):
    help = (
        "Register Shopify orders/create webhooks. "
        "If store_code is omitted, all Shopify-enabled stores are used."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--store_code",
            dest="store_code",
            default=None,
            help=(
                "Shopify store subdomain or full domain "
                "(e.g. lfb-store-2 or lfb-store-2.myshopify.com). "
                "If omitted, all clients with Shopify integration enabled are used."
            ),
        )

    def handle(self, *args, **options):
        store_code = options.get("store_code")
        if store_code:
            store_codes = [store_code]
        else:
            store_codes = [
                store.shopify_store_code
                for store in ClientUser.objects.filter(is_shopify_inventory=True)
                .exclude(shopify_store_code="")
                .only("shopify_store_code")
            ]
            if not store_codes:
                raise CommandError(
                    "No Shopify-enabled stores found. Pass --store_code or set "
                    "is_shopify_inventory with a shopify_store_code on a client."
                )
        self.stdout.write(f"Registering webhooks for {store_codes}...")
        for store_code in store_codes:
            access_token = get_access_token(store_code)
            ensure_webhooks(
                store_code,
                access_token,
                topics=[ShopifyWebhookTopics.ORDERS_CREATE],
                callback_url=SHOPIFY_ORDER_WEBHOOK_URL,
            )
        self.stdout.write(
            self.style.SUCCESS("Shopify Order Webhooks registered successfully.")
        )

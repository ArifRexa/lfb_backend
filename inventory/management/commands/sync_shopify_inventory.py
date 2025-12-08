from django.core.management.base import BaseCommand, CommandError

from inventory.integration.shopify import stores as configured_stores
from inventory.models import Product
from user.models import ClientUser


class Command(BaseCommand):
    help = "Sync Shopify products (and variants) into inventory.Product."

    def add_arguments(self, parser):
        parser.add_argument(
            "store_code",
            nargs="?",
            default=None,
            help="Shopify store subdomain (without .myshopify.com). If omitted, all configured stores are synced.",
        )
        parser.add_argument(
            "--access-token",
            dest="access_token",
            default=None,
            help="Shopify access token. Defaults to env SHOPIFY_ACCESS_TOKEN.",
        )
        parser.add_argument(
            "--callback-url",
            dest="callback_url",
            default=None,
            help="Webhook callback URL override (defaults to env).",
        )
        parser.add_argument(
            "--limit",
            dest="limit",
            type=int,
            default=100,
            help="Page size for Shopify product pagination.",
        )

    def handle(self, *args, **options):
        store_code = options["store_code"]
        access_token_option = options.get("access_token") if store_code else None
        limit = options["limit"]

        clients = self._resolve_clients(store_code)
        if not clients:
            raise CommandError(
                "No Shopify-enabled clients found. Ensure clients have "
                "is_shopify_inventory=True and a shopify_store_code."
            )

        summary_products = 0
        summary_variants = 0

        for client in clients:
            self.stdout.write(
                f"Syncing Shopify inventory for client '{client.name}' ({client.shopify_store_code})..."
            )
            result = Product.sync_shopify_inventory_for_client(
                client,
                register_webhook=True,
                callback_url=options.get("callback_url"),
                access_token=access_token_option,
                limit=limit,
            )
            summary_products += result["products_synced"]
            summary_variants += result["variants_synced"]

        self.stdout.write(
            self.style.SUCCESS(
                f"Synced {summary_products} products and {summary_variants} variants.")
        )

    @staticmethod
    def _resolve_clients(store_code: str | None):
        qs = ClientUser.objects.filter(
            is_shopify_inventory=True,
            shopify_store_code__isnull=False,
        ).exclude(shopify_store_code="")

        if store_code:
            qs = qs.filter(shopify_store_code__iexact=store_code)
        elif configured_stores:
            qs = qs.filter(shopify_store_code__in=configured_stores)

        return list(qs)

import os
from django.core.management.base import BaseCommand, CommandError

from inventory.integration.shopify import (
    get_access_token,
    iter_products,
    sync_product_with_variants,
    stores as configured_stores,
)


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
            "--limit",
            dest="limit",
            type=int,
            default=100,
            help="Page size for Shopify product pagination.",
        )

    def handle(self, *args, **options):
        store_code = options["store_code"]
        access_token_option = options.get("access_token")
        limit = options["limit"]

        store_list = [store_code] if store_code else configured_stores
        if not store_list:
            raise CommandError("No stores configured. Provide a store_code or populate inventory.integration.shopify.stores.")

        total_products = 0
        total_variants = 0

        for store in store_list:
            access_token = self._resolve_access_token(store, access_token_option)
            self.stdout.write(f"Syncing store '{store}'...")
            for product in iter_products(store, access_token, limit=limit):
                _, variants = sync_product_with_variants(product, store)
                total_products += 1
                total_variants += len(variants)

        self.stdout.write(
            self.style.SUCCESS(
                f"Synced {total_products} products and {total_variants} variants."
            )
        )

    @staticmethod
    def _resolve_access_token(store_code: str, cli_token: str | None) -> str:
        if cli_token:
            return cli_token

        per_store_env = f"SHOPIFY_ACCESS_TOKEN_{store_code.replace('-', '_').upper()}"
        access_token = os.getenv(per_store_env) or os.getenv("SHOPIFY_ACCESS_TOKEN")
        if access_token:
            return access_token

        # Attempt to fetch using client credentials (no code) with app keys
        try:
            return get_access_token(store_code)
        except Exception as exc:  # noqa: BLE001
            raise CommandError(
                f"Access token is required for store '{store_code}' "
                f"(pass --access-token, set {per_store_env}, or SHOPIFY_ACCESS_TOKEN). "
                f"Automatic fetch failed: {exc}"
            ) from exc

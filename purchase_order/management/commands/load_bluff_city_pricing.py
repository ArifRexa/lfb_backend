from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from purchase_order.models.vendor import (
    PricingGroup,
    Vendor,
    VendorService,
    VendorServicePricing,
)


PRICING_DATA = {
    "vendor": {
        "name": "Bluff City Sports",
    },
    "services": {
        "screen_print": {
            "name": "Screen Print",
        },
    },
    "pricing": [
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "1–12 pcs / 1 color",
            "min_qty": 1,
            "max_qty": 12,
            "price": 5.06,
            "price_type": "per_unit",
            "group": "screen_print_qty",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "1–12 pcs / 2 colors",
            "min_qty": 1,
            "max_qty": 12,
            "price": 6.09,
            "price_type": "per_unit",
            "group": "screen_print_qty",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "13–25 pcs / 1 color",
            "min_qty": 13,
            "max_qty": 25,
            "price": 2.57,
            "price_type": "per_unit",
            "group": "screen_print_qty",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "13–25 pcs / 2 colors",
            "min_qty": 13,
            "max_qty": 25,
            "price": 3.26,
            "price_type": "per_unit",
            "group": "screen_print_qty",
        },
        # Quantity-based pricing entries would continue here, all sharing
        # the "screen_print_qty" PricingGroup.
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Art Charge (per color per location)",
            "min_qty": None,
            "max_qty": None,
            "price": 15.0,
            "price_type": "flat",
            "group": "art_charge",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "PMS Color Match",
            "min_qty": None,
            "max_qty": None,
            "price": 15.0,
            "price_type": "flat",
            "group": "pms_match",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Pocket/Above Pocket/Sleeve (per color)",
            "min_qty": None,
            "max_qty": None,
            "price": 0.20,
            "price_type": "flat",
            "group": "pocket_print",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 7–9 days (100+ pcs)",
            "min_qty": 100,
            "max_qty": None,
            "price": 10.0,
            "price_type": "percent",
            "group": "rush_over_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 4–6 days (100+ pcs)",
            "min_qty": 100,
            "max_qty": None,
            "price": 15.0,
            "price_type": "percent",
            "group": "rush_over_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 2–3 days (100+ pcs)",
            "min_qty": 100,
            "max_qty": None,
            "price": 20.0,
            "price_type": "percent",
            "group": "rush_over_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 1 day (100+ pcs)",
            "min_qty": 100,
            "max_qty": None,
            "price": 30.0,
            "price_type": "percent",
            "group": "rush_over_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 7–9 days (<100 pcs)",
            "min_qty": None,
            "max_qty": 99,
            "price": 50.0,
            "price_type": "flat",
            "group": "rush_under_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 4–6 days (<100 pcs)",
            "min_qty": None,
            "max_qty": 99,
            "price": 100.0,
            "price_type": "flat",
            "group": "rush_under_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 2–3 days (<100 pcs)",
            "min_qty": None,
            "max_qty": 99,
            "price": 125.0,
            "price_type": "flat",
            "group": "rush_under_100",
        },
        {
            "service": {
                "name": "Screen Print",
                "vendor": {"name": "Bluff City Sports"},
            },
            "name": "Rush 1 day (<100 pcs)",
            "min_qty": None,
            "max_qty": 99,
            "price": 175.0,
            "price_type": "flat",
            "group": "rush_under_100",
        },
    ],
}


class Command(BaseCommand):
    help = (
        "Create Bluff City Sports vendor, services, pricing groups, and "
        "pricing entries."
    )

    def handle(self, *args, **options):
        with transaction.atomic():
            vendor = self._upsert_vendor(PRICING_DATA["vendor"])
            services = self._upsert_services(vendor, PRICING_DATA["services"])
            pricing_stats = self._upsert_pricing(
                services, PRICING_DATA["pricing"]
            )

        summary = (
            f"Vendor: {vendor.name} | "
            f"Services upserted: {pricing_stats['services']} | "
            f"Pricing entries upserted: {pricing_stats['pricing']} | "
            f"Pricing groups upserted: {pricing_stats['groups']}"
        )
        self.stdout.write(self.style.SUCCESS(summary))

    def _upsert_vendor(self, vendor_data):
        vendor, _ = Vendor.objects.get_or_create(name=vendor_data["name"])
        for attr, value in vendor_data.items():
            if attr == "name":
                continue
            setattr(vendor, attr, value)
        vendor.save()
        return vendor

    def _upsert_services(self, vendor, services_data):
        services_by_name = {}
        for data in services_data.values():
            service, _ = VendorService.objects.update_or_create(
                vendor=vendor,
                name=data["name"],
                defaults={"description": data.get("description", "")},
            )
            services_by_name[service.name] = service
        return services_by_name

    def _upsert_pricing(self, services, pricing_data):
        groups_cache = {}
        stats = {
            "services": len(services),
            "pricing": 0,
            "groups": 0,
        }

        for row in pricing_data:
            service_name = row["service"]["name"]
            service = services.get(service_name)
            if service is None:
                raise ValueError(f"Unknown service '{service_name}' in data.")

            group = None
            group_name = row.get("group")
            if group_name:
                group = groups_cache.get(group_name)
                if group is None:
                    group, _ = PricingGroup.objects.get_or_create(
                        name=group_name
                    )
                    groups_cache[group_name] = group
                    stats["groups"] = len(groups_cache)

            price_value = Decimal(str(row["price"]))
            defaults = {
                "min_qty": row.get("min_qty"),
                "max_qty": row.get("max_qty"),
                "price": price_value,
                "price_type": row.get("price_type"),
                "group": group,
            }

            VendorServicePricing.objects.update_or_create(
                service=service,
                name=row["name"],
                defaults=defaults,
            )
            stats["pricing"] += 1

        return stats

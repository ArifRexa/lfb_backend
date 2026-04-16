"""
Data migration: Seed composite pricing rules.

These encode Andy's pricing rules with full component definitions.
All rules are editable via Django admin.

REPLACES: The old 0002_seed_pricing_rules.py
"""

from django.db import migrations


def seed_rules(apps, schema_editor):
    PricingRule = apps.get_model("quoting", "PricingRule")
    ShippingMarkupRule = apps.get_model("quoting", "ShippingMarkupRule")

    rules = [
        {
            "name": "Shirts / Tees",
            "category": "shirts",
            "formula_display": "blank + print + tagging + $4.00",
            "cost_components": ["blank_cost", "print_cost", "tagging_cost"],
            "margin_type": "fixed_margin",
            "margin_value": 4.00,
            "use_baseline_cost": True,
            "one_time_fees": [],
            "vendor_setup_fees": [],
            "description": "Standard t-shirts: assembled component costs + $4/unit fixed margin. Components use baseline (blankstyle) pricing, not LFB's discounted vendor cost.",
            "sort_order": 1,
        },
        {
            "name": "Hoodies / Crewnecks",
            "category": "hoodies",
            "formula_display": "(blank + decoration) × 1.40",
            "cost_components": ["blank_cost", "decoration_cost"],
            "margin_type": "percent_margin",
            "margin_value": 0.40,
            "use_baseline_cost": True,
            "one_time_fees": [],
            "vendor_setup_fees": [],
            "description": "Hoodies and crewnecks: assembled cost × 1.40 (40% margin on assembled cost).",
            "sort_order": 2,
        },
        {
            "name": "Giveaways / Promos",
            "category": "giveaways",
            "formula_display": "total cost × 1.40",
            "cost_components": ["item_cost"],
            "margin_type": "percent_margin",
            "margin_value": 0.40,
            "use_baseline_cost": False,
            "one_time_fees": [],
            "vendor_setup_fees": [],
            "description": "Giveaway / promo items: total item cost × 1.40. Uses actual vendor cost.",
            "sort_order": 3,
        },
        {
            "name": "Hats",
            "category": "hats",
            "formula_display": "$11–$14 per unit + $75 prototype",
            "cost_components": [],
            "margin_type": "price_range",
            "margin_value": 0,
            "price_min": 11.00,
            "price_max": 14.00,
            "use_baseline_cost": True,
            "one_time_fees": [{"name": "Prototype Fee", "default_amount": 75.00}],
            "vendor_setup_fees": [],
            "description": "Hats: Jana picks unit price in $11–$14 range based on quantity/relationship. $75 prototype fee (one-time, editable).",
            "sort_order": 4,
        },
        {
            "name": "Socks",
            "category": "socks",
            "formula_display": "$7–$8 per pair",
            "cost_components": [],
            "margin_type": "price_range",
            "margin_value": 0,
            "price_min": 7.00,
            "price_max": 8.00,
            "use_baseline_cost": True,
            "one_time_fees": [],
            "vendor_setup_fees": [],
            "description": "Custom socks: Jana picks unit price in $7–$8 range.",
            "sort_order": 5,
        },
        {
            "name": "Spices (Domestic)",
            "category": "spices_domestic",
            "formula_display": "$2.00 each",
            "cost_components": [],
            "margin_type": "fixed_price",
            "margin_value": 2.00,
            "use_baseline_cost": False,
            "one_time_fees": [],
            "vendor_setup_fees": [],
            "description": "Spices for domestic Hattie B's locations: fixed $2.00/unit.",
            "sort_order": 6,
        },
        {
            "name": "Spices (Las Vegas)",
            "category": "spices_lv",
            "formula_display": "$3.00 each",
            "cost_components": [],
            "margin_type": "fixed_price",
            "margin_value": 3.00,
            "use_baseline_cost": False,
            "one_time_fees": [],
            "vendor_setup_fees": [],
            "description": "Spices for Hattie B's Las Vegas: fixed $3.00/unit (higher due to shipping).",
            "sort_order": 7,
        },
    ]

    for rule_data in rules:
        PricingRule.objects.get_or_create(
            category=rule_data["category"],
            defaults=rule_data,
        )

    ShippingMarkupRule.objects.get_or_create(
        name="Default Shipping Markup",
        defaults={
            "percentage_markup": 0.15,
            "flat_fee": 2.00,
            "is_active": True,
        },
    )


def reverse_seed(apps, schema_editor):
    PricingRule = apps.get_model("quoting", "PricingRule")
    ShippingMarkupRule = apps.get_model("quoting", "ShippingMarkupRule")
    PricingRule.objects.all().delete()
    ShippingMarkupRule.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("quoting", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_rules, reverse_seed),
    ]

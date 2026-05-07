"""
Backfill ClientMembership rows for existing ClientProfile records.

The Owner ClientMembership is seeded going forward by the `seed_owner_membership`
post_save signal, but every profile that existed before Phase 2 is missing its
row. This migration fills them in.

Idempotent: `get_or_create` so re-runs are safe.
"""

from django.db import migrations


OWNER = "owner"

_OWNER_DEFAULTS = {
    "financials": True,
    "approvals": True,
    "approve_designs": True,
    "orders": True,
    "invite": True,
    "customize": True,
}


def backfill(apps, schema_editor):
    ClientProfile = apps.get_model("client", "ClientProfile")
    ClientMembership = apps.get_model("client", "ClientMembership")

    for profile in ClientProfile.objects.all().iterator():
        if not profile.user_id:
            continue
        ClientMembership.objects.get_or_create(
            client=profile,
            user_id=profile.user_id,
            defaults={
                "role": OWNER,
                "permissions": dict(_OWNER_DEFAULTS),
            },
        )


def noop_reverse(apps, schema_editor):
    # Deliberate no-op: rolling back the forward migration shouldn't
    # erase Owner memberships — some may have been customized after
    # the fact. Drop the table via the previous migration if needed.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0025_clientflaggedquestion_clientmembership"),
    ]

    operations = [
        migrations.RunPython(backfill, noop_reverse),
    ]

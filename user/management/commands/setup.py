from __future__ import annotations

from typing import Any

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from project.management.catalog_seed import seed_catalog
from user.constants import UserRoleChoices
from user.models import User

USER_HIERARCHY: list[dict[str, Any]] = [
    {
        "email": "jacqueline@wearelfb.com",
        "name": "Jacqueline Carpenter",
        "role": UserRoleChoices.OWNER,
        "password": "Password123",
    },
    {
        "email": "michael@wearelfb.com",
        "name": "Michael Carpenter",
        "role": UserRoleChoices.OWNER,
        "password": "Password123",
    },
    {
        "email": "kate@wearelfb.com",
        "name": "Kate Boucek",
        "role": UserRoleChoices.PROJECT_MANAGER,
        "password": "Password123",
    },
    {
        "email": "jana@wearelfb.com",
        "name": "Jana Misener",
        "role": UserRoleChoices.PRODUCTION_LEAD,
        "password": "Password123",
        "reports_to": "kate@wearelfb.com",
    },
    {
        "email": "mariel@wearelfb.com",
        "name": "Mariel Ramsey",
        "role": UserRoleChoices.DESIGN_LEAD,
        "password": "Password123",
        "reports_to": "kate@wearelfb.com",
    },
    {
        "email": "zach@wearelfb.com",
        "name": "Zach Shappley",
        "role": UserRoleChoices.PHOTOGRAPHER_LEAD,
        "password": "Password123",
        "reports_to": "kate@wearelfb.com",
    },
    {
        "email": "marcos@wearelfb.com",
        "name": "Marcos David",
        "role": UserRoleChoices.JR_DESIGNER,
        "password": "Password123",
    },
    {
        "email": "katie@wearelfb.com",
        "name": "Katie Brock",
        "role": UserRoleChoices.JR_DESIGNER,
        "password": "Password123",
    },
    {
        "email": "carter@wearelfb.com",
        "name": "Carter Lane",
        "role": UserRoleChoices.JR_PHOTOGRAPHER,
        "password": "Password123",
        "reports_to": "carter@wearelfb.com",
    },
    {
        "email": "will@wearelfb.com",
        "name": "Will Moss",
        "role": UserRoleChoices.WAREHOUSE,
        "password": "Password123",
    },
    {
        "email": "caroline@wearelfb.com",
        "name": "Caroline Robinson",
        "role": UserRoleChoices.WAREHOUSE,
        "password": "Password123",
    },
    {
        "email": "samantha@wearelfb.com",
        "name": "Samantha Roberson",
        "role": UserRoleChoices.WAREHOUSE,
        "password": "Password123",
    },
    {
        "email": "client@wearelfb.com",
        "name": "Test Client",
        "role": UserRoleChoices.CLIENT,
        "password": "Password123",
    },
]


class Command(BaseCommand):
    help = "Create the default user hierarchy and merch catalog used by LFB."

    def handle(self, *args, **options):
        user_stats = self._seed_users()
        merch_stats = seed_catalog()

        self.stdout.write(
            self.style.SUCCESS(
                "Setup complete.\n"
                f"- Users: {user_stats['created']} created, {user_stats['updated']} updated\n"
                f"- Merch catalog: {merch_stats['work_types_created']} work types created, "
                f"{merch_stats['decorations_created']} decoration methods created, "
                f"{merch_stats['delivery_methods_created']} delivery methods created, "
                f"{merch_stats['merch_items_created']} merch items created"
            )
        )

    def _seed_users(self) -> dict[str, int]:
        stats = {"created": 0, "updated": 0}
        payload_by_email: dict[str, dict[str, Any]] = {}
        for entry in USER_HIERARCHY:
            email = entry["email"].lower()
            payload_by_email[email] = {**entry, "email": email}

        created_users: dict[str, User] = {}
        resolving: set[str] = set()

        def ensure_user(email: str) -> User:
            if email in created_users:
                return created_users[email]
            if email in resolving:
                raise CommandError(
                    f"Circular reports_to detected while resolving {email}."
                )
            payload = payload_by_email.get(email)
            if not payload:
                raise CommandError(
                    f"User hierarchy references unknown email '{email}'."
                )

            resolving.add(email)
            reports_to = payload.get("reports_to")
            superior: User | None = None
            if reports_to:
                manager_email = reports_to.lower()
                if manager_email != email:
                    manager = created_users.get(manager_email)
                    if manager is None:
                        manager_payload = payload_by_email.get(manager_email)
                        if manager_payload is None:
                            raise CommandError(
                                f"User '{email}' reports to unknown email '{reports_to}'."
                            )
                        manager = ensure_user(manager_email)
                    superior = manager

            user = self._create_or_update_user(payload, superior, stats)
            created_users[email] = user
            resolving.remove(email)
            return user

        for user_email in payload_by_email:
            ensure_user(user_email)

        return stats

    def _create_or_update_user(
        self, payload: dict[str, Any], superior: User | None, stats: dict[str, int]
    ) -> User:
        email = payload["email"].lower()
        password = payload.get("password")
        hashed_password = make_password(password or User.objects.make_random_password())
        defaults = {
            "username": email,
            "name": payload["name"],
            "role": payload["role"],
            "superior": superior,
            "password": hashed_password,
        }

        user, created = User.objects.get_or_create(email=email, defaults=defaults)

        updated = False
        if not created:
            for field, value in defaults.items():
                if getattr(user, field) != value:
                    setattr(user, field, value)
                    updated = True

        if password and not user.check_password(password):
            user.set_password(password)
            updated = True

        if created or updated:
            user.save()
            stats["created" if created else "updated"] += 1

        return user

from __future__ import annotations

from typing import Any

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand

from user.models import User

USER_HIERARCHY: list[dict[str, Any]] = [
    {
        "email": "michael@wearelfb.com",
        "name": "Michael Smith",
        "role": "owner",
        "password": "Password123",
        "role_display": "Owner",
        "subordinates": {
            "email": "kate@wearelfb.com",
            "name": "Kate Johnson",
            "role": "manager_project",
            "password": "Password123",
            "role_display": "Project Manager",
            "subordinates": [
                {
                    "email": "mariel@wearelfb.com",
                    "name": "Mariel Patel",
                    "role": "lead_designer",
                    "password": "Password123",
                    "role_display": "Lead Designer",
                    "subordinates": [
                        {
                            "email": "jrdesigner@wearelfb.com",
                            "name": "JR Designer",
                            "role": "jr_designer",
                            "password": "Password123",
                            "role_display": "Junior Designer",
                        },
                    ],
                },
                {
                    "email": "jana@wearelfb.com",
                    "name": "Jana Lee",
                    "role": "lead_production",
                    "password": "Password123",
                    "role_display": "Lead Production",
                    "subordinates": [
                        {
                            "email": "sam@wearelfb.com",
                            "name": "Sam Green",
                            "role": "jr_production",
                            "password": "Password123",
                            "role_display": "Junior Production",
                        },
                        {
                            "email": "katie@wearelfb.com",
                            "name": "Katie Brown",
                            "role": "jr_production",
                            "password": "Password123",
                            "role_display": "Junior Production",
                        },
                        {
                            "email": "will@wearelfb.com",
                            "name": "Will Thompson",
                            "role": "jr_production",
                            "password": "Password123",
                            "role_display": "Junior Production",
                        },
                    ],
                },
            ],
        },
    },
    {
        "email": "client@wearelfb.com",
        "name": "Client",
        "role": "client",
        "password": "Password123",
        "role_display": "Client",
    },
]


class Command(BaseCommand):
    help = "Create the default user hierarchy used by LFB."

    def handle(self, *args, **options):
        stats = {"created": 0, "updated": 0}
        for user_payload in USER_HIERARCHY:
            self._create_user_with_children(user_payload, None, stats)

        created = stats["created"]
        updated = stats["updated"]
        self.stdout.write(
            self.style.SUCCESS(
                f"Setup complete. {created} user{'s' if created != 1 else ''} created, "
                f"{updated} user{'s' if updated != 1 else ''} updated."
            )
        )

    def _create_user_with_children(
        self,
        payload: dict[str, Any],
        superior: User | None,
        stats: dict[str, int],
    ) -> User:
        user = self._create_or_update_user(payload, superior, stats)

        for subordinate_data in self._normalize_subordinates(payload.get("subordinates")):
            self._create_user_with_children(subordinate_data, user, stats)

        return user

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

    @staticmethod
    def _normalize_subordinates(subordinates: Any) -> list[dict[str, Any]]:
        if not subordinates:
            return []
        if isinstance(subordinates, dict):
            return [subordinates]
        return list(subordinates)

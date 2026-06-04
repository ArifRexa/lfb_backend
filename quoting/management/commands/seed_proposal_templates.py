"""
Seed ProposalTemplate rows from JSON fixture files.

Usage:
    python manage.py seed_proposal_templates --created-by-email admin@example.com
"""

import json
import logging
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from quoting.models import ProposalTemplate, ProposalTemplateType
from user.models import User

logger = logging.getLogger(__name__)

FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "fixtures" / "template_seeds"

TEMPLATES = [
    {
        "filename": "commercial_proposal.json",
        "name": "Commercial Proposal",
        "description": "Product-focused proposal for merchandise and production quotes.",
        "template_type": ProposalTemplateType.MERCHANDISE,
    },
    {
        "filename": "executive_proposal.json",
        "name": "Executive Proposal",
        "description": "Service-focused proposal for creative and consulting quotes.",
        "template_type": ProposalTemplateType.SERVICE,
    },
    {
        "filename": "strategy_timeline_deck.json",
        "name": "Strategy Timeline Deck",
        "description": "Mixed proposal for quotes combining merchandise and service lines.",
        "template_type": ProposalTemplateType.MIXED,
    },
]


class Command(BaseCommand):
    help = "Seed proposal templates from JSON fixture files in quoting/fixtures/template_seeds/"

    def add_arguments(self, parser):
        parser.add_argument(
            "--created-by-email",
            type=str,
            required=True,
            help="Email of the user to set as created_by on each template",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        email = options["created_by_email"]

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            raise CommandError(f"No user found with email: {email}")

        created_count = 0
        updated_count = 0

        for spec in TEMPLATES:
            fixture_path = FIXTURES_DIR / spec["filename"]
            if not fixture_path.exists():
                raise CommandError(f"Fixture file not found: {fixture_path}")

            json_design = json.loads(fixture_path.read_text(encoding="utf-8"))

            template, created = ProposalTemplate.objects.update_or_create(
                name=spec["name"],
                template_type=spec["template_type"],
                defaults={
                    "description": spec["description"],
                    "json_design": json_design,
                    "html_design": "",
                    "thumbnail": None,
                    "created_by": user,
                },
            )

            if created:
                created_count += 1
                self.stdout.write(f"  Created: {template}")
            else:
                updated_count += 1
                self.stdout.write(f"  Updated: {template}")

        self.stdout.write(
            self.style.SUCCESS(
                f"\nDone. Created: {created_count}, Updated: {updated_count}"
            )
        )

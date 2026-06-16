"""
Backfill routing_status on existing GmailEmail records.

- Emails already linked to a project → auto_routed
- Emails with no project → run through EmailRoutingService
"""

from django.core.management.base import BaseCommand

from integration.models.gmail import GmailEmail, RoutingStatus


class Command(BaseCommand):
    help = "Backfill routing_status on existing GmailEmail records"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview changes without saving",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Max emails to process (0 = all)",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        limit = options["limit"]

        qs = GmailEmail.objects.filter(routing_status=RoutingStatus.PENDING)
        if limit:
            qs = qs[:limit]

        total = qs.count()
        self.stdout.write(f"Found {total} emails with routing_status=pending")

        already_routed = 0
        newly_routed = 0
        unrouted = 0
        skipped = 0
        errors = 0

        for email in qs.iterator():
            try:
                if email.project_id:
                    if not dry_run:
                        email.routing_status = RoutingStatus.AUTO_ROUTED
                        email.routing_strategy = "sender_match"
                        email.save(update_fields=["routing_status", "routing_strategy"])
                    already_routed += 1
                else:
                    from integration.services.email_router import EmailRoutingService

                    if dry_run:
                        unrouted += 1
                    else:
                        result = EmailRoutingService.route_email(email)
                        if result.skipped:
                            skipped += 1
                        elif result.project:
                            newly_routed += 1
                        else:
                            unrouted += 1
            except Exception as e:
                self.stderr.write(f"Error on email {email.pk}: {e}")
                errors += 1

        self.stdout.write(
            f"\n{'DRY RUN — ' if dry_run else ''}"
            f"Processed: already_routed={already_routed}, "
            f"newly_routed={newly_routed}, unrouted={unrouted}, "
            f"skipped={skipped}, errors={errors}"
        )

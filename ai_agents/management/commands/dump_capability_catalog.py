"""Inspect the Bravo Brain capability catalog.

Usage:
    uv run python manage.py dump_capability_catalog
    uv run python manage.py dump_capability_catalog --agent quote_management
    uv run python manage.py dump_capability_catalog --writes
    uv run python manage.py dump_capability_catalog --discover "create a quote and email it"
    uv run python manage.py dump_capability_catalog --discover "show my orders" --client
    uv run python manage.py dump_capability_catalog --flows
    uv run python manage.py dump_capability_catalog --discover "create a proposal" --flows
"""

from django.core.management.base import BaseCommand

from ai_agents.brain.catalog import get_catalog


class Command(BaseCommand):
    help = "Dump / query the Bravo Brain capability catalog (tool-level index)."

    def add_arguments(self, parser):
        parser.add_argument("--agent", type=str, help="Only show tools for this agent.")
        parser.add_argument("--writes", action="store_true", help="Only show write tools.")
        parser.add_argument("--discover", type=str, help="Run discovery for an intent string.")
        parser.add_argument(
            "--client", action="store_true", help="Apply CLIENT role filtering to --discover."
        )
        parser.add_argument(
            "--flows", action="store_true",
            help="Show dedicated guided flows (or flow discovery when paired with --discover).",
        )

    def handle(self, *args, **opts):
        catalog = get_catalog()

        role = None
        if opts.get("client"):
            try:
                from user.constants import UserRoleChoices

                role = UserRoleChoices.CLIENT
            except Exception:
                pass

        if opts.get("discover"):
            self.stdout.write(self.style.MIGRATE_HEADING(f"\nDiscovery for: {opts['discover']!r}"))
            if opts.get("flows"):
                flows = catalog.discover_flows(opts["discover"], role=role)
                self.stdout.write(self.style.HTTP_INFO("Guided flows:"))
                if not flows:
                    self.stdout.write("  (no flows matched)")
                for fc in flows:
                    self.stdout.write("  " + fc.to_prompt_line())
                return
            cards = catalog.discover(opts["discover"], role=role)
            if not cards:
                self.stdout.write("  (no tools matched)")
            for c in cards:
                self.stdout.write("  " + c.to_prompt_line())
            return

        if opts.get("flows"):
            flows = catalog.all_flows()
            self.stdout.write(
                self.style.MIGRATE_HEADING(f"\nDedicated guided flows: {len(flows)}\n")
            )
            for fc in sorted(flows, key=lambda f: (f.agent, f.workflow or "")):
                tag = "  [client-safe]" if fc.allowed_for_clients else "  [internal]"
                self.stdout.write("  " + fc.to_prompt_line() + tag)
            return

        cards = catalog.all_cards()
        if opts.get("agent"):
            cards = [c for c in cards if c.owner_agent == opts["agent"]]
        if opts.get("writes"):
            cards = [c for c in cards if c.is_write]

        cards.sort(key=lambda c: (c.owner_agent, c.name))
        writes = sum(1 for c in cards if c.is_write)
        reads = len(cards) - writes

        self.stdout.write(
            self.style.MIGRATE_HEADING(
                f"\nCapability catalog: {len(cards)} tools ({reads} read, {writes} write)\n"
            )
        )
        current = None
        for c in cards:
            if c.owner_agent != current:
                current = c.owner_agent
                flag = "" if c.allowed_for_clients else "  [internal]"
                self.stdout.write(self.style.HTTP_INFO(f"\n{current}{flag}"))
            self.stdout.write("  " + c.to_prompt_line())

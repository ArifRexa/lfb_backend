"""Dump the operational badge rules registry as markdown.

Usage:
    uv run python manage.py dump_badge_rules_catalog
    uv run python manage.py dump_badge_rules_catalog --output docs/bravo/03-badge-rules.md
    uv run python manage.py dump_badge_rules_catalog --type project
"""

from pathlib import Path

from django.core.management.base import BaseCommand

from ai_agents.services.badge_rules import BADGE_RULES, RULE_METADATA, get_rule_metadata


def _format_options(options: list | None) -> str:
    if not options:
        return "—"
    parts = []
    for opt in options:
        label = opt.get("label", opt.get("key", "?"))
        handler = opt.get("handler", "")
        if handler:
            parts.append(f"{label} (`{handler}`)")
        else:
            parts.append(label)
    return "; ".join(parts)


def _format_owner_role(owner_role) -> str:
    if isinstance(owner_role, list):
        return ", ".join(owner_role)
    return str(owner_role)


def render_badge_rules_markdown(object_filter: str | None = None) -> str:
    """Build markdown for BADGE_RULES, optionally filtered by object type."""
    lines = [
        "# Badge Rules Catalog",
        "",
        "> **Auto-generated.** Regenerate with:",
        "> `uv run python manage.py dump_badge_rules_catalog --output docs/bravo/03-badge-rules.md`",
        "",
        "Operational badge rules evaluated by `BadgeRulesEngine` in",
        "`ai_agents/services/badge_rules.py`. Resolution handlers live in",
        "`ai_agents/services/badge_actions.py`.",
        "",
        "**Note:** Blocking enforcement is currently kill-switched — blocking badges",
        "fire as alerts only until `has_blocking_badges` is re-enabled.",
        "",
    ]

    total = 0
    types = sorted(BADGE_RULES.keys())
    if object_filter:
        types = [t for t in types if t == object_filter]

    for obj_type in types:
        rules = BADGE_RULES[obj_type]
        lines.append(f"## {obj_type} ({len(rules)} rules)")
        lines.append("")
        lines.append(
            "| rule_key | spec_id | badge_type | timing | owner_role | description "
            "| options | recommended_agent | remediation_hint |"
        )
        lines.append(
            "|----------|---------|------------|--------|------------|-------------"
            "|---------|-------------------|------------------|"
        )
        for rule in rules:
            rk = rule.get("rule_key", "?")
            meta = get_rule_metadata(rk)
            spec = rule.get("spec_id", "—")
            badge_type = rule.get("badge_type", "—")
            timing = rule.get("timing", "real-time")
            owner = _format_owner_role(rule.get("owner_role", "—"))
            desc = rule.get("description", "").replace("|", "\\|")
            opts = _format_options(rule.get("options")).replace("|", "\\|")
            agent = meta.get("recommended_agent") or "—"
            hint = (meta.get("remediation_hint") or "—").replace("|", "\\|")
            lines.append(
                f"| `{rk}` | {spec} | {badge_type} | {timing} | {owner} "
                f"| {desc} | {opts} | {agent} | {hint} |"
            )
            total += 1
        lines.append("")

    insert_at = next(
        i for i, line in enumerate(lines) if line.startswith("`ai_agents/services/badge_actions.py`")
    )
    summary_block = [
        "",
        f"**Total rules:** {total} across {len(types)} object type(s). "
        f"**RULE_METADATA entries:** {len(RULE_METADATA)}.",
        "",
    ]
    for offset, item in enumerate(summary_block):
        lines.insert(insert_at + 1 + offset, item)
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Dump the operational badge rules registry as markdown."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            type=str,
            help="Write markdown to this file path instead of stdout.",
        )
        parser.add_argument(
            "--type",
            type=str,
            dest="object_type",
            help="Only include rules for this object type key (e.g. project).",
        )

    def handle(self, *args, **opts):
        md = render_badge_rules_markdown(object_filter=opts.get("object_type"))

        out_path = opts.get("output")
        if out_path:
            path = Path(out_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(md, encoding="utf-8")
            self.stdout.write(self.style.SUCCESS(f"Wrote {path} ({len(md)} bytes)"))
        else:
            self.stdout.write(md)

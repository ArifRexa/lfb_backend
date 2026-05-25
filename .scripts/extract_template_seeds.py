"""
Extract template_data JSON from the frontend templateSeeds.ts,
inject {{token}} placeholders, add metadata bar + investment sections,
and write to quoting/fixtures/template_seeds/*.json.

Run from lfb_backend/:
    python .scripts/extract_template_seeds.py
"""

import json
import re
import copy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_SEEDS = ROOT.parent / "lfb_frontend" / "src" / "pages" / "quoteBuilderPreview" / "proposalBuilder" / "templateSeeds.ts"
OUTPUT_DIR = ROOT / "quoting" / "fixtures" / "template_seeds"

# ---------------------------------------------------------------------------
# Step 1: Extract the 3 template_data JSON blobs from the TS file
# ---------------------------------------------------------------------------

def extract_template_data_blocks(ts_path: Path) -> list[dict]:
    """Extract template_data JSON objects from TS file using brace counting."""
    text = ts_path.read_text()
    blocks = []

    # Find each "template_data:" or "template_data :" position
    pattern = re.compile(r'template_data\s*:\s*\{')
    for match in pattern.finditer(text):
        start = match.start() + match.group().index('{')
        depth = 0
        end = start
        for i in range(start, len(text)):
            if text[i] == '{':
                depth += 1
            elif text[i] == '}':
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        json_str = text[start:end]
        blocks.append(json.loads(json_str))

    return blocks


# ---------------------------------------------------------------------------
# Step 2: Tree walking helpers
# ---------------------------------------------------------------------------

def _find_in_component(node, row_id: str):
    """Recursively search a component node for data-template-row-id."""
    if isinstance(node, dict):
        attrs = node.get("attributes", {})
        if attrs.get("data-template-row-id") == row_id:
            return node
        for child in node.get("components", []):
            result = _find_in_component(child, row_id)
            if result:
                return result
    elif isinstance(node, list):
        for item in node:
            result = _find_in_component(item, row_id)
            if result:
                return result
    return None


def find_section_by_row_id(template: dict, row_id: str) -> dict | None:
    """Find a section component by its data-template-row-id attribute.
    Navigates into pages[0].frames[0].component first."""
    try:
        root = template["pages"][0]["frames"][0]["component"]
    except (KeyError, IndexError):
        root = template
    return _find_in_component(root, row_id)


def find_all_textnodes(node: dict | list) -> list[dict]:
    """Collect all textnode dicts from the tree (mutable references)."""
    results = []
    if isinstance(node, dict):
        if node.get("type") == "textnode" and "content" in node:
            results.append(node)
        for child in node.get("components", []):
            results.extend(find_all_textnodes(child))
    elif isinstance(node, list):
        for item in node:
            results.extend(find_all_textnodes(item))
    return results


def get_page_sections(template: dict) -> list:
    """Return the list of top-level section components inside pages[0].frames[0]."""
    page_component = template["pages"][0]["frames"][0]["component"]
    # Navigate to the proposal-page wrapper that holds all sections
    body = page_component["components"][0]  # wrapper div
    attrs = body.get("attributes", {})
    if attrs.get("data-proposal-page"):
        return body["components"]
    # Fallback: search deeper
    for child in body.get("components", []):
        if child.get("attributes", {}).get("data-proposal-page"):
            return child["components"]
    return body["components"]


def find_parent_list_of_section(template: dict, row_id: str) -> tuple[list, int] | None:
    """Find the parent components list and index of a section by row_id."""
    sections = get_page_sections(template)
    for i, section in enumerate(sections):
        if section.get("attributes", {}).get("data-template-row-id") == row_id:
            return sections, i
    return None


# ---------------------------------------------------------------------------
# Step 3: Build metadata bar and investment section components
# ---------------------------------------------------------------------------

def make_metadata_bar() -> dict:
    """Build a metadata bar section with 4 columns: client_name, prepared_by, quote_code, valid_until."""
    def _label_value_col(label: str, token: str, col_id: str) -> dict:
        return {
            "attributes": {"id": f"imt-{col_id}"},
            "components": [
                {
                    "tagName": "span",
                    "type": "text",
                    "attributes": {"id": f"imt-{col_id}-lbl"},
                    "components": [{"type": "textnode", "content": label}]
                },
                {
                    "tagName": "span",
                    "type": "text",
                    "attributes": {"id": f"imt-{col_id}-val"},
                    "components": [{"type": "textnode", "content": "{{" + token + "}}"}]
                }
            ]
        }

    return {
        "tagName": "section",
        "attributes": {
            "data-template-row-id": "metadata-bar",
            "id": "imt-section"
        },
        "components": [{
            "attributes": {"id": "imt-container"},
            "components": [{
                "attributes": {"id": "imt-grid"},
                "components": [
                    _label_value_col("Client", "client_name", "col1"),
                    _label_value_col("Prepared By", "prepared_by", "col2"),
                    _label_value_col("Quote", "quote_code", "col3"),
                    _label_value_col("Valid Until", "valid_until", "col4"),
                ]
            }]
        }]
    }


def make_investment_section() -> dict:
    """Build an investment section with line_items_html, service_lines_html, and totals."""
    return {
        "tagName": "section",
        "attributes": {
            "data-template-row-id": "investment",
            "id": "iiv-section"
        },
        "components": [{
            "attributes": {"id": "iiv-container"},
            "components": [{
                "attributes": {"id": "iiv-grid"},
                "components": [{
                    "attributes": {"id": "iiv-card"},
                    "components": [
                        {
                            "tagName": "h2",
                            "type": "text",
                            "attributes": {"id": "iiv-heading"},
                            "components": [{"type": "textnode", "content": "Investment"}]
                        },
                        {
                            "tagName": "p",
                            "type": "text",
                            "attributes": {"id": "iiv-subtitle"},
                            "components": [{"type": "textnode", "content": "Pricing breakdown for this engagement."}]
                        },
                        {
                            "attributes": {"id": "iiv-line-items"},
                            "components": [{"type": "textnode", "content": "{{line_items_html}}"}]
                        },
                        {
                            "attributes": {"id": "iiv-service-lines"},
                            "components": [{"type": "textnode", "content": "{{service_lines_html}}"}]
                        },
                        {
                            "attributes": {"id": "iiv-totals"},
                            "components": [
                                {
                                    "tagName": "span",
                                    "type": "text",
                                    "attributes": {"id": "iiv-subtotal-lbl"},
                                    "components": [{"type": "textnode", "content": "Subtotal: "}]
                                },
                                {
                                    "tagName": "span",
                                    "type": "text",
                                    "attributes": {"id": "iiv-subtotal-val"},
                                    "components": [{"type": "textnode", "content": "{{subtotal}}"}]
                                },
                                {
                                    "tagName": "span",
                                    "type": "text",
                                    "attributes": {"id": "iiv-tax-lbl"},
                                    "components": [{"type": "textnode", "content": " | Tax: "}]
                                },
                                {
                                    "tagName": "span",
                                    "type": "text",
                                    "attributes": {"id": "iiv-tax-val"},
                                    "components": [{"type": "textnode", "content": "{{tax}}"}]
                                },
                                {
                                    "tagName": "span",
                                    "type": "text",
                                    "attributes": {"id": "iiv-total-lbl"},
                                    "components": [{"type": "textnode", "content": " | Total: "}]
                                },
                                {
                                    "tagName": "span",
                                    "type": "text",
                                    "attributes": {"id": "iiv-total-val"},
                                    "components": [{"type": "textnode", "content": "{{total}}"}]
                                }
                            ]
                        }
                    ]
                }]
            }]
        }]
    }


# ---------------------------------------------------------------------------
# Step 4: Token injection per template
# ---------------------------------------------------------------------------

# Mapping: section_row_id -> list of (text_index_in_section, token_name)
# text_index is the order of textnode found via DFS in that section

EXECUTIVE_TOKEN_MAP = {
    # Hero: p[0]="Executive Proposal" (keep), h1[1]=title, p[2]=opportunity_summary
    "executive-hero": {1: "{{title}}", 2: "{{opportunity_summary}}"},
    # Intro: p[0]="Proposal Overview" (keep), h2[1] heading (keep), p[2]=intro_letter
    "executive-intro": {2: "{{intro_letter}}"},
    # Callout (terms): p[0]="Decision Point" (keep), h2[1] heading (keep), p[2]=terms
    "executive-callout": {2: "{{terms}}"},
}

TIMELINE_TOKEN_MAP = {
    # Hero: similar structure
    "timeline-hero": {1: "{{title}}", 2: "{{opportunity_summary}}"},
    # Summary section has intro text
    "timeline-summary": {2: "{{intro_letter}}"},
}

COMMERCIAL_TOKEN_MAP = {
    # Hero
    "commercial-hero": {1: "{{title}}", 2: "{{opportunity_summary}}"},
    # Terms section
    "commercial-terms": {2: "{{terms}}"},
}


def inject_tokens_in_sections(template: dict, token_map: dict) -> None:
    """Replace textnode content at specific positions within named sections."""
    for row_id, replacements in token_map.items():
        section = find_section_by_row_id(template, row_id)
        if not section:
            print(f"  WARNING: Section '{row_id}' not found")
            continue
        textnodes = find_all_textnodes(section)
        for idx, token in replacements.items():
            if idx < len(textnodes):
                textnodes[idx]["content"] = token
            else:
                print(f"  WARNING: Textnode index {idx} out of range in '{row_id}' (found {len(textnodes)})")


def inject_approach_in_summary_cards(template: dict, section_id: str) -> None:
    """Find the summary-cards/scope section and inject {{approach}} in first body paragraph."""
    section = find_section_by_row_id(template, section_id)
    if not section:
        return
    textnodes = find_all_textnodes(section)
    # Summary cards typically have heading textnodes then body text
    # Find the longest textnode (most likely to be the body paragraph)
    if textnodes:
        longest_idx = max(range(len(textnodes)), key=lambda i: len(textnodes[i].get("content", "")))
        textnodes[longest_idx]["content"] = "{{approach}}"


def add_metadata_and_investment(template: dict, hero_row_id: str, before_row_id: str | None) -> None:
    """Insert metadata bar after hero, investment section before the specified section."""
    sections = get_page_sections(template)

    # Find hero index
    hero_idx = None
    before_idx = None
    for i, section in enumerate(sections):
        rid = section.get("attributes", {}).get("data-template-row-id", "")
        if rid == hero_row_id:
            hero_idx = i
        if before_row_id and rid == before_row_id:
            before_idx = i

    if hero_idx is not None:
        sections.insert(hero_idx + 1, make_metadata_bar())
        # Adjust before_idx since we inserted
        if before_idx is not None and before_idx > hero_idx:
            before_idx += 1

    if before_idx is not None:
        sections.insert(before_idx, make_investment_section())
    else:
        # Append before last section
        sections.insert(len(sections) - 1, make_investment_section())


def replace_pricing_cards_with_investment(template: dict) -> None:
    """For Commercial template: replace pricing section content with investment tokens."""
    sections = get_page_sections(template)
    for i, section in enumerate(sections):
        rid = section.get("attributes", {}).get("data-template-row-id", "")
        if rid == "commercial-pricing":
            # Replace entire section with investment section
            sections[i] = make_investment_section()
            return
    print("  WARNING: commercial-pricing section not found for replacement")


# ---------------------------------------------------------------------------
# Step 5: Process each template
# ---------------------------------------------------------------------------

REQUIRED_TOKENS = {
    "title", "opportunity_summary", "intro_letter", "approach", "terms",
    "client_name", "prepared_by", "quote_code", "valid_until",
    "line_items_html", "service_lines_html", "subtotal", "tax", "total",
}


def verify_tokens(template: dict, name: str) -> bool:
    """Verify all 14 required tokens appear in the template."""
    raw = json.dumps(template)
    missing = []
    for token in REQUIRED_TOKENS:
        placeholder = "{{" + token + "}}"
        if placeholder not in raw:
            missing.append(token)
    if missing:
        print(f"  MISSING tokens in {name}: {missing}")
        return False
    print(f"  All 14 tokens present in {name}")
    return True


def process_executive(template: dict) -> dict:
    """Process Executive Proposal template."""
    print("Processing Executive Proposal...")
    t = copy.deepcopy(template)
    inject_tokens_in_sections(t, EXECUTIVE_TOKEN_MAP)
    inject_approach_in_summary_cards(t, "executive-summary-cards")
    add_metadata_and_investment(t, "executive-hero", "executive-callout")
    verify_tokens(t, "executive_proposal")
    return t


def process_timeline(template: dict) -> dict:
    """Process Strategy Timeline Deck template."""
    print("Processing Strategy Timeline Deck...")
    t = copy.deepcopy(template)
    inject_tokens_in_sections(t, TIMELINE_TOKEN_MAP)

    # Inject approach in the phases or governance description
    inject_approach_in_summary_cards(t, "timeline-phases-a")

    # Inject terms in governance-cards (last descriptive section)
    section = find_section_by_row_id(t, "timeline-governance-cards")
    if section:
        textnodes = find_all_textnodes(section)
        if textnodes:
            longest_idx = max(range(len(textnodes)), key=lambda i: len(textnodes[i].get("content", "")))
            textnodes[longest_idx]["content"] = "{{terms}}"

    add_metadata_and_investment(t, "timeline-hero", None)
    verify_tokens(t, "strategy_timeline_deck")
    return t


def process_commercial(template: dict) -> dict:
    """Process Commercial Proposal template."""
    print("Processing Commercial Proposal...")
    t = copy.deepcopy(template)
    inject_tokens_in_sections(t, COMMERCIAL_TOKEN_MAP)

    # Inject intro_letter in scope section body
    section = find_section_by_row_id(t, "commercial-scope")
    if section:
        textnodes = find_all_textnodes(section)
        if textnodes:
            longest_idx = max(range(len(textnodes)), key=lambda i: len(textnodes[i].get("content", "")))
            textnodes[longest_idx]["content"] = "{{intro_letter}}"

    # Inject approach in scope heading area
    inject_approach_in_summary_cards(t, "commercial-scope-heading")

    # Add metadata bar after hero
    sections = get_page_sections(t)
    hero_idx = None
    for i, section in enumerate(sections):
        rid = section.get("attributes", {}).get("data-template-row-id", "")
        if rid == "commercial-hero":
            hero_idx = i
    if hero_idx is not None:
        sections.insert(hero_idx + 1, make_metadata_bar())

    # Replace pricing cards with investment
    replace_pricing_cards_with_investment(t)

    verify_tokens(t, "commercial_proposal")
    return t


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print(f"Reading {FRONTEND_SEEDS}...")
    blocks = extract_template_data_blocks(FRONTEND_SEEDS)
    if len(blocks) != 3:
        print(f"ERROR: Expected 3 template_data blocks, found {len(blocks)}")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    executive = process_executive(blocks[0])
    timeline = process_timeline(blocks[1])
    commercial = process_commercial(blocks[2])

    outputs = [
        ("executive_proposal.json", executive),
        ("strategy_timeline_deck.json", timeline),
        ("commercial_proposal.json", commercial),
    ]

    for filename, data in outputs:
        path = OUTPUT_DIR / filename
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        print(f"  Wrote {path} ({path.stat().st_size:,} bytes)")

    print("\nDone. Verify with:")
    print(f"  python -c \"import json; [print(f) for f in sorted({list(OUTPUT_DIR.glob('*.json'))})]\"")


if __name__ == "__main__":
    main()

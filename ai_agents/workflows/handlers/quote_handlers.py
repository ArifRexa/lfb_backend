"""
Deterministic handlers for the create_quote workflow.

These are plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.

Workflow: create_quote
  resolve_client_for_quote  → load_pricing_context → compute_and_preview → execute_create_quote

Pricing rules are loaded from the DB (PricingRule model) and applied using
the same QuoteLineItem.calculate_price() logic the manual frontend uses.
"""

import logging
from decimal import Decimal, ROUND_HALF_UP

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Handler 0: Gather smart context — client profile + quote history + products
# ---------------------------------------------------------------------------

def gather_quote_context(workflow_state: dict) -> dict:
    """
    Load all DB context Bravo needs to suggest costs proactively:
      - Client profile (tax rate, billing type, retainer, markup settings)
      - Last 5 quotes for this client → cost suggestions per category
      - Client's products that match described items (keyword search)
      - Active vendor services

    Runs AFTER resolve_client so resolved_client_id is available.
    If client was not found, returns empty context gracefully.

    draft_payload keys set:
      client_profile        — billing/tax/retainer info
      cost_suggestions      — {category: {blank_cost, ...}} from most recent quote
      recent_quotes_summary — last 5 quotes with item summaries
      vendor_services       — names of active vendor services
      context_loaded        — bool
    """
    from quoting.models import Quote, QuoteLineItem
    from purchase_order.models import VendorService

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    client_id = entities.get("resolved_client_id")
    if not client_id:
        return {
            **workflow_state,
            "draft_payload": {**draft_payload, "context_loaded": False},
        }

    from user.models import User
    client = User.objects.filter(id=client_id).select_related().first()
    if not client:
        return {
            **workflow_state,
            "draft_payload": {**draft_payload, "context_loaded": False},
        }

    # ── Client profile ────────────────────────────────────────────────────────
    client_profile = {
        "name": client.name,
        "email": client.email,
        "billing_type": getattr(client, "billing_type", None),
        "retainer_amount": str(getattr(client, "retainer_amount", "") or ""),
        "tax_type": getattr(client, "tax_type", None),
        "tax_value": str(getattr(client, "tax_value", "") or ""),
        "service_markup_type": getattr(client, "service_markup_type", None),
        "service_markup_value": str(getattr(client, "service_markup_value", "") or ""),
        "payment_terms_days": getattr(client, "payment_terms_days", None),
    }
    # Remove empty/None entries
    client_profile = {k: v for k, v in client_profile.items() if v not in (None, "", "None")}

    # Auto-populate tax_rate from client profile if not already set
    if client_profile.get("tax_value") and "tax_rate" not in entities:
        entities = {**entities, "tax_rate": client_profile["tax_value"]}

    # ── Historical quotes → cost suggestions ──────────────────────────────────
    recent_quotes = (
        Quote.objects.filter(client_id=client_id)
        .prefetch_related("line_items", "service_lines")
        .order_by("-created_at")[:5]
    )

    cost_suggestions = {}
    recent_quotes_summary = []

    for quote in recent_quotes:
        items_summary = []
        for li in quote.line_items.all():
            items_summary.append(
                {
                    "description": li.description,
                    "category": li.category,
                    "quantity": li.quantity,
                    "unit_price": str(li.client_unit_price),
                    "color": li.color,
                }
            )
            # Keep only the most recent suggestion per category
            if li.category not in cost_suggestions:
                suggestion = {
                    "unit_price": str(li.client_unit_price),
                    "from_quote": quote.code,
                    "quote_date": str(quote.quote_date),
                }
                for cost_field in ["blank_cost", "print_cost", "tagging_cost", "decoration_cost", "item_cost", "range_price"]:
                    val = getattr(li, cost_field, None)
                    if val is not None and val > 0:
                        suggestion[cost_field] = str(val)
                cost_suggestions[li.category] = suggestion

        svc_summary = [
            {"description": sl.description, "line_total": str(sl.line_total)}
            for sl in quote.service_lines.all()
        ]

        recent_quotes_summary.append(
            {
                "code": quote.code,
                "date": str(quote.quote_date),
                "total": str(quote.total),
                "status": quote.status,
                "items": items_summary,
                "services": svc_summary,
            }
        )

    # ── Vendor services ───────────────────────────────────────────────────────
    vendor_services = list(
        VendorService.objects.filter(is_active=True)
        .select_related("vendor")
        .values("name", "vendor__name")[:20]
    )

    # ── Products matching the items mentioned ─────────────────────────────────
    initial_items = entities.get("line_items", [])
    product_matches = []
    if initial_items and client_id:
        from inventory.models import Product
        for item in initial_items[:3]:
            desc = item.get("description", "")
            if desc:
                keywords = desc.split()[:3]
                from django.db.models import Q
                q_filter = Q()
                for kw in keywords:
                    if len(kw) > 2:
                        q_filter |= Q(name__icontains=kw) | Q(sku__icontains=kw)
                if q_filter:
                    matches = (
                        Product.objects.filter(q_filter, client_id=client_id, is_active=True)
                        .values("id", "name", "sku", "category", "unit_cost", "unit_price", "brand", "colors")[:5]
                    )
                    if matches:
                        product_matches.extend(
                            [
                                {
                                    **m,
                                    "unit_cost": str(m.get("unit_cost") or ""),
                                    "unit_price": str(m.get("unit_price") or ""),
                                    "matched_for": desc,
                                }
                                for m in matches
                            ]
                        )

    draft_payload = {
        **draft_payload,
        "client_profile": client_profile,
        "cost_suggestions": cost_suggestions,
        "recent_quotes_summary": recent_quotes_summary,
        "vendor_services": vendor_services,
        "product_matches": product_matches,
        "has_quote_history": len(recent_quotes_summary) > 0,
        "context_loaded": True,
    }

    return {
        **workflow_state,
        "collected_entities": entities,
        "draft_payload": draft_payload,
    }


# ---------------------------------------------------------------------------
# Handler 1b: Auto-search inventory for each line item → surface candidates
# ---------------------------------------------------------------------------

def resolve_products_for_items(workflow_state: dict) -> dict:
    """
    For each line item collected, search the Product catalog for matches
    and store the top candidates in draft_payload["product_candidates"].

    If only ONE result is found and it's a strong match (score >= 0.75),
    the product_id is auto-filled on the line item (no confirmation needed).
    Otherwise, candidates are stored for the confirm_products LLM step.

    draft_payload keys set:
      product_candidates — list of {item_index, description, auto_matched, candidates[]}
      all_products_resolved — True if every item has a confirmed product_id
    """
    from django.db.models import Q
    from difflib import SequenceMatcher

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    line_items = list(entities.get("line_items", []))
    if not line_items:
        return {
            **workflow_state,
            "draft_payload": {
                **draft_payload,
                "product_candidates": [],
                "all_products_resolved": True,
            },
        }

    from inventory.models import Product

    # Pricing category → inventory category names (what's stored in Product.category)
    CATEGORY_TO_INVENTORY = {
        "shirts": ["T-Shirts", "T-Shirt", "Tees"],
        "hoodies": ["Sweatshirts/Fleece", "Sweatshirts", "Fleece", "Hoodies"],
        "hats": ["Headwear", "Caps", "Hats", "Beanies"],
        "giveaways": ["Bags", "Drinkware", "Gifts", "Accessories", "Promotional"],
        "socks": ["Socks"],
    }
    # Fallback name keywords when category filter is too narrow
    CATEGORY_NAME_KEYWORDS = {
        "shirts": ["tee", "t-shirt", "shirt"],
        "hoodies": ["hoodie", "sweatshirt", "pullover", "fleece"],
        "hats": ["hat", "cap", "headwear", "beanie"],
        "giveaways": ["mug", "pen", "bag", "bottle", "cup", "tote", "journal", "tumbler"],
        "socks": ["sock"],
    }

    def _score(query: str, name: str, brand: str = "") -> float:
        q = query.lower()
        p = (name + " " + brand).lower()
        seq = SequenceMatcher(None, q, p).ratio()
        tokens = [t for t in q.split() if len(t) > 2]
        tok = sum(1 for t in tokens if t in p) / max(len(tokens), 1) if tokens else 0
        return max(seq, tok)

    product_candidates = []
    updated_items = list(line_items)
    all_resolved = True

    for i, item in enumerate(line_items):
        # Skip if product_id already confirmed
        if item.get("product_id"):
            product_candidates.append({
                "item_index": i,
                "description": item.get("description", ""),
                "auto_matched": True,
                "confirmed": True,
                "candidates": [],
            })
            continue

        description = item.get("description", "")
        category = item.get("category", "")
        color = item.get("color", "")
        sku = item.get("sku", "")

        # --- SKU exact lookup (also check product name — many catalog items embed SKU in name) ---
        if sku:
            sku_match = (
                Product.objects.filter(is_active=True, parent__isnull=True)
                .filter(Q(sku__iexact=sku) | Q(name__icontains=sku))
                .first()
            )
            if sku_match:
                updated_items[i] = {**item, "product_id": sku_match.id, "sku": sku_match.sku}
                product_candidates.append({
                    "item_index": i,
                    "description": description,
                    "auto_matched": True,
                    "confirmed": True,
                    "candidates": [{
                        "id": sku_match.id,
                        "name": sku_match.name,
                        "sku": sku_match.sku,
                        "brand": sku_match.brand or "",
                        "category": sku_match.category or "",
                        "score": 1.0,
                    }],
                })
                continue

        # --- Build category-aware filter (parent products only) ---
        base_qs = Product.objects.filter(is_active=True, parent__isnull=True)

        inv_categories = CATEGORY_TO_INVENTORY.get(category, [])
        cat_filter = Q()
        for ic in inv_categories:
            cat_filter |= Q(category__icontains=ic)

        name_kws = CATEGORY_NAME_KEYWORDS.get(category, [])
        name_kw_filter = Q()
        for kw in name_kws:
            name_kw_filter |= Q(name__icontains=kw)

        # Description words + brand hint from user
        desc_words = [w for w in description.split() if len(w) > 2
                      and w.lower() not in {"with", "for", "and", "the", "color", "print", "front", "back"}]
        desc_filter = Q()
        for word in desc_words[:5]:
            desc_filter |= Q(name__icontains=word) | Q(brand__icontains=word)

        # Try: category filter + description words first
        if cat_filter and desc_filter:
            qs = base_qs.filter(cat_filter & desc_filter)
        elif cat_filter and name_kw_filter:
            qs = base_qs.filter(cat_filter | name_kw_filter)
        elif desc_filter:
            qs = base_qs.filter(desc_filter)
        else:
            qs = base_qs.none()

        products = list(qs.select_related("supplier").order_by("name")[:30])

        # Fallback: name keywords alone if no results
        if not products and name_kw_filter:
            products = list(base_qs.filter(name_kw_filter).select_related("supplier").order_by("name")[:20])

        # Score and rank
        scored = []
        for p in products:
            score = _score(description, p.name, p.brand or "")
            # Boost for inventory category match
            if any(ic.lower() in (p.category or "").lower() for ic in inv_categories):
                score = min(score + 0.1, 1.0)
            scored.append({
                "id": p.id,
                "name": p.name,
                "sku": p.sku or "",
                "brand": p.brand or "",
                "category": p.category or "",
                "unit_cost": str(p.unit_cost) if p.unit_cost is not None else None,
                "supplier": p.supplier.name if p.supplier else None,
                "score": round(score, 2),
            })

        scored.sort(key=lambda x: x["score"], reverse=True)
        top = scored[:5]

        # Auto-match rules:
        #   score >= 0.90 → very confident match, auto-link regardless of gap
        #   score >= 0.75 → confident only if clear winner (gap >= 0.20 over #2)
        auto_matched = False
        if top:
            best = top[0]
            if best["score"] >= 0.90:
                updated_items[i] = {**item, "product_id": best["id"], "sku": best["sku"] or item.get("sku", "")}
                auto_matched = True
            elif best["score"] >= 0.75 and (len(top) == 1 or best["score"] - top[1]["score"] >= 0.20):
                updated_items[i] = {**item, "product_id": best["id"], "sku": best["sku"] or item.get("sku", "")}
                auto_matched = True

        product_candidates.append({
            "item_index": i,
            "description": description,
            "auto_matched": auto_matched,
            "confirmed": auto_matched,
            "candidates": top,
        })

        if not auto_matched:
            all_resolved = False

    return {
        **workflow_state,
        "collected_entities": {**entities, "line_items": updated_items},
        "draft_payload": {
            **draft_payload,
            "product_candidates": product_candidates,
            "all_products_resolved": all_resolved,
        },
    }


# ---------------------------------------------------------------------------
# Handler 1: Resolve client from whatever the user provided
# ---------------------------------------------------------------------------

def resolve_client_for_quote(workflow_state: dict) -> dict:
    """
    Resolve a client User record from the collected entities.

    Tries: client_id → client_email → client_name (fuzzy).
    Sets resolved_client_id + resolved_client_name on success.
    Sets client_lookup_status = "not_found" if no match — the following
    LLM step will ask the user to clarify.
    """
    from django.db.models import Q
    from user.models import User
    from user.constants import UserRoleChoices

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    client_id = entities.get("client_id")
    client_email = entities.get("client_email")
    client_name = entities.get("client_name") or entities.get("client")

    client = None

    if client_id:
        client = User.objects.filter(
            id=client_id, role=UserRoleChoices.CLIENT
        ).first()
    elif client_email:
        client = User.objects.filter(
            email__iexact=client_email, role=UserRoleChoices.CLIENT
        ).first()
    elif client_name:
        client = User.objects.filter(
            Q(name__icontains=client_name),
            role=UserRoleChoices.CLIENT,
        ).first()

    if client:
        entities = {
            **entities,
            "resolved_client_id": client.id,
            "resolved_client_name": client.name,
        }
        draft_payload = {
            **draft_payload,
            "client_lookup_status": "found",
            "client_display": client.name,
        }
    else:
        draft_payload = {
            **draft_payload,
            "client_lookup_status": "not_found",
            "client_search_tried": client_name or client_email or str(client_id),
        }

    return {
        **workflow_state,
        "collected_entities": entities,
        "draft_payload": draft_payload,
    }


# ---------------------------------------------------------------------------
# Handler 2: Load pricing rules from DB + identify missing cost components
# ---------------------------------------------------------------------------

def load_pricing_context(workflow_state: dict) -> dict:
    """
    Load all active PricingRules from the DB.

    For each line item in collected_entities["line_items"], compare the
    rule's required cost_components against what's actually present. Any
    missing component is captured in draft_payload["missing_components"]
    so the next LLM step knows exactly what to ask for.

    draft_payload["pricing_rules"] is injected into the agent's context
    so it can quote correct formulas back to the user.
    """
    from quoting.models import PricingRule

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    line_items = entities.get("line_items", [])

    rules = PricingRule.objects.filter(is_active=True).order_by("sort_order")
    rule_map = {r.category: r for r in rules}

    pricing_rules_context = [
        {
            "category": r.category,
            "formula": r.formula_display,
            "margin_type": r.margin_type,
            "margin_value": str(r.margin_value),
            "components": r.cost_components,
            "price_min": str(r.price_min) if r.price_min is not None else None,
            "price_max": str(r.price_max) if r.price_max is not None else None,
            "one_time_fees": r.one_time_fees,
        }
        for r in rules
    ]

    missing_components = []
    for i, item in enumerate(line_items):
        cat = item.get("category", "")
        rule = rule_map.get(cat)
        if rule and rule.cost_components:
            # Only flag components that are actually required by this rule
            missing = [
                c for c in rule.cost_components
                if not _has_value(item.get(c))
            ]
            if missing:
                missing_components.append(
                    {
                        "item_index": i,
                        "description": item.get("description", f"Item {i + 1}"),
                        "category": cat,
                        "missing": missing,
                    }
                )
        elif rule and rule.margin_type == "price_range":
            # price_range rules need range_price
            if not _has_value(item.get("range_price")):
                missing_components.append(
                    {
                        "item_index": i,
                        "description": item.get("description", f"Item {i + 1}"),
                        "category": cat,
                        "missing": ["range_price"],
                        "price_min": str(rule.price_min) if rule.price_min else None,
                        "price_max": str(rule.price_max) if rule.price_max else None,
                    }
                )

    draft_payload = {
        **draft_payload,
        "pricing_rules": pricing_rules_context,
        "missing_components": missing_components,
        "all_costs_present": len(missing_components) == 0,
    }

    return {
        **workflow_state,
        "draft_payload": draft_payload,
    }


# ---------------------------------------------------------------------------
# Handler 3: Compute prices + build formatted preview
# ---------------------------------------------------------------------------

def compute_and_preview(workflow_state: dict) -> dict:
    """
    Compute client-facing prices for every line item and service line,
    then build a formatted preview card stored in draft_payload["preview"].

    Uses QuoteLineItem.calculate_price() on unsaved instances so the exact
    same pricing logic as the live frontend is applied.
    """
    from quoting.models import QuoteLineItem, PricingRule

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    line_items = entities.get("line_items", [])
    service_lines = entities.get("service_lines", [])
    client_name = entities.get("resolved_client_name") or entities.get("client_name", "Client")
    quote_title = entities.get("title", f"Quote for {client_name}")

    # Pre-load pricing rules once
    rules = PricingRule.objects.filter(is_active=True)
    rule_map = {r.category: r for r in rules}

    computed_items = []
    subtotal = Decimal("0.00")

    for i, item in enumerate(line_items):
        cat = item.get("category", "shirts")
        qty = max(1, int(item.get("quantity", 1)))
        rule = rule_map.get(cat)

        temp = QuoteLineItem(
            description=item.get("description", f"Item {i + 1}"),
            category=cat,
            quantity=qty,
            color=item.get("color", ""),
            pricing_rule=rule,
            blank_cost=_to_decimal(item.get("blank_cost")),
            print_cost=_to_decimal(item.get("print_cost")),
            tagging_cost=_to_decimal(item.get("tagging_cost")),
            decoration_cost=_to_decimal(item.get("decoration_cost")),
            item_cost=_to_decimal(item.get("item_cost")),
            range_price=_to_decimal(item.get("range_price")),
            is_price_override=bool(item.get("override_price")),
            override_price=_to_decimal(item.get("override_price")),
            fee_overrides=item.get("fee_overrides") or {},
        )
        temp.calculate_price()  # populates assembled_cost, client_unit_price, line_total

        margin_amount = (temp.client_unit_price - temp.assembled_cost) * qty
        margin_pct = (
            (margin_amount / temp.line_total * 100)
            if temp.line_total > 0
            else Decimal("0")
        ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

        computed_item = {
            **item,
            "assembled_cost": str(temp.assembled_cost),
            "client_unit_price": str(temp.client_unit_price),
            "one_time_fee_total": str(temp.one_time_fee_total),
            "line_total": str(temp.line_total),
            "margin_amount": str(margin_amount.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)),
            "margin_pct": str(margin_pct),
        }
        computed_items.append(computed_item)
        subtotal += temp.line_total

    computed_service_lines = []
    for svc in service_lines:
        hours = _to_decimal(svc.get("hours")) or Decimal("1")
        rate = _to_decimal(svc.get("rate_per_hour")) or Decimal("200")
        svc_total = (hours * rate).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        computed_service_lines.append({**svc, "line_total": str(svc_total)})
        subtotal += svc_total

    tax_rate = _to_decimal(entities.get("tax_rate")) or Decimal("0")
    tax_amount = (subtotal * tax_rate).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    grand_total = (subtotal + tax_amount).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    preview = _build_preview_text(
        client_name=client_name,
        quote_title=quote_title,
        items=computed_items,
        service_lines=computed_service_lines,
        subtotal=subtotal,
        tax_rate=tax_rate,
        tax_amount=tax_amount,
        total=grand_total,
    )

    draft_payload = {
        **draft_payload,
        "computed_items": computed_items,
        "computed_service_lines": computed_service_lines,
        "subtotal": str(subtotal),
        "tax_amount": str(tax_amount),
        "total": str(grand_total),
        "preview": preview,
    }

    return {
        **workflow_state,
        "draft_payload": draft_payload,
    }


# ---------------------------------------------------------------------------
# Handler 4: Write Quote + QuoteLineItems + QuoteServiceLines to DB atomically
# ---------------------------------------------------------------------------

def execute_create_quote(workflow_state: dict) -> dict:
    """
    Create the Quote record and all line items in a single atomic transaction.

    Reads from:
      collected_entities: resolved_client_id, title, notes, client_message,
                          tax_rate, project_id (optional), line_items,
                          service_lines
      draft_payload:      computed_items (priced items from compute_and_preview),
                          computed_service_lines

    QuoteLineItem.save() recalculates all prices, so we pass raw component
    costs and let the model do the final computation (idempotent with preview).
    """
    from django.db import transaction
    from user.models import User
    from quoting.models import Quote, QuoteLineItem, QuoteServiceLine, QuoteStatusChoices, PricingRule

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    client_id = entities.get("resolved_client_id")
    if not client_id:
        return {
            **workflow_state,
            "draft_payload": {
                **draft_payload,
                "result": {"success": False, "error": "Client not resolved. Run resolve_client_for_quote first."},
            },
        }

    computed_items = draft_payload.get("computed_items", [])
    computed_service_lines = draft_payload.get("computed_service_lines", [])

    try:
        with transaction.atomic():
            client = User.objects.get(id=client_id)

            prepared_by = None
            user_id = workflow_state.get("user_id")
            if user_id:
                prepared_by = User.objects.filter(id=user_id).first()

            quote = Quote(
                client=client,
                prepared_by=prepared_by,
                title=entities.get("title") or f"Quote for {client.name}",
                notes=entities.get("notes", ""),
                client_message=entities.get("client_message", ""),
                tax_rate=_to_decimal(entities.get("tax_rate")) or Decimal("0"),
                status=QuoteStatusChoices.DRAFT,
            )

            project_id = entities.get("project_id")
            if project_id:
                try:
                    from project.models import Project
                    quote.project = Project.objects.get(id=project_id)
                except Exception:
                    pass

            quote.save()

            # Pre-load pricing rules once
            rule_map = {
                r.category: r
                for r in PricingRule.objects.filter(is_active=True)
            }

            # Vendor lookup cache — resolve by name (case-insensitive)
            from purchase_order.models import Vendor
            _vendor_cache: dict = {}

            def _resolve_vendor(vendor_name: str | None):
                if not vendor_name:
                    return None
                key = vendor_name.lower().strip()
                if key not in _vendor_cache:
                    _vendor_cache[key] = (
                        Vendor.objects.filter(name__icontains=vendor_name).first()
                    )
                return _vendor_cache[key]

            # Product lookup cache — resolve by id
            from inventory.models import Product as InventoryProduct
            _product_cache: dict = {}

            def _resolve_product(product_id):
                if not product_id:
                    return None
                pid = int(product_id)
                if pid not in _product_cache:
                    _product_cache[pid] = InventoryProduct.objects.filter(id=pid).first()
                return _product_cache[pid]

            for item in computed_items:
                cat = item.get("category", "shirts")
                QuoteLineItem.objects.create(
                    quote=quote,
                    description=item.get("description", ""),
                    category=cat,
                    quantity=max(1, int(item.get("quantity", 1))),
                    color=item.get("color", ""),
                    sku=item.get("sku", ""),
                    product=_resolve_product(item.get("product_id")),
                    vendor=_resolve_vendor(item.get("vendor_name")),
                    pricing_rule=rule_map.get(cat),
                    blank_cost=_to_decimal(item.get("blank_cost")),
                    print_cost=_to_decimal(item.get("print_cost")),
                    tagging_cost=_to_decimal(item.get("tagging_cost")),
                    decoration_cost=_to_decimal(item.get("decoration_cost")),
                    item_cost=_to_decimal(item.get("item_cost")),
                    range_price=_to_decimal(item.get("range_price")),
                    fee_overrides=item.get("fee_overrides") or {},
                    is_price_override=bool(item.get("override_price")),
                    override_price=_to_decimal(item.get("override_price")),
                    # calculate_price() runs automatically on save()
                )

            for svc in computed_service_lines:
                hours = _to_decimal(svc.get("hours")) or Decimal("1")
                rate = _to_decimal(svc.get("rate_per_hour")) or Decimal("200")
                description = svc.get("description", "Service")
                QuoteServiceLine.objects.create(
                    quote=quote,
                    description=f"{description} ({hours} hrs @ ${rate}/hr)",
                    quantity=int(hours),          # hours as quantity units
                    vendor_rate=Decimal("0"),
                    markup_method="fixed_price",
                    markup_value=rate,            # client_rate = rate/hr; line_total = rate × qty
                )

            quote.recalculate_totals()

            result = {
                "success": True,
                "quote_id": quote.id,
                "quote_code": quote.code,
                "total": str(quote.total),
                "subtotal": str(quote.subtotal),
                "line_item_count": len(computed_items),
                "service_line_count": len(computed_service_lines),
                "status": "draft",
                "message": (
                    f"Quote **{quote.code}** created as DRAFT for {client.name}. "
                    f"Total: ${quote.total}. "
                    f"Ready to review and send to client."
                ),
            }

    except Exception as exc:
        logger.error("execute_create_quote failed: %s", exc, exc_info=True)
        result = {"success": False, "error": str(exc)}

    return {
        **workflow_state,
        "draft_payload": {**draft_payload, "result": result},
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _has_value(value) -> bool:
    """Return True if value is a non-None, non-empty, non-zero decimal."""
    if value is None:
        return False
    try:
        return Decimal(str(value)) > 0
    except Exception:
        return bool(value)


def _build_preview_text(
    client_name: str,
    quote_title: str,
    items: list,
    service_lines: list,
    subtotal: Decimal,
    tax_rate: Decimal,
    tax_amount: Decimal,
    total: Decimal,
) -> str:
    bar = "─" * 52
    lines = [
        f"QUOTE PREVIEW",
        f"Client:  {client_name}",
        f"Title:   {quote_title}",
        bar,
    ]

    for i, item in enumerate(items, 1):
        qty = item.get("quantity", 1)
        desc = item.get("description", "Item")
        cat = item.get("category", "")
        unit_price = item.get("client_unit_price", "0.00")
        line_total = item.get("line_total", "0.00")
        margin_pct = item.get("margin_pct", "0")
        one_time = item.get("one_time_fee_total", "0.00")

        lines.append(f"{i}. {qty}× {desc} ({cat})")
        lines.append(f"   Unit price: ${unit_price}  |  Line total: ${line_total}  |  Margin: {margin_pct}%")
        if _has_value(one_time):
            lines.append(f"   One-time fees: ${one_time}")

    for svc in service_lines:
        desc = svc.get("description", "Service")
        hours = svc.get("hours", "")
        rate = svc.get("rate_per_hour", "")
        line_total = svc.get("line_total", "0.00")
        lines.append(f"   {desc}  {hours} hrs @ ${rate}/hr = ${line_total}")

    tax_pct = int(float(tax_rate) * 100)
    lines.extend(
        [
            bar,
            f"Subtotal:    ${subtotal}",
            f"Shipping:    TBD",
            f"Tax ({tax_pct}%):   ${tax_amount}",
            f"TOTAL:       ${total}",
            bar,
            "Confirm to create as DRAFT?",
        ]
    )
    return "\n".join(lines)

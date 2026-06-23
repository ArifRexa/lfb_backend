"""
Deterministic handlers for proposal workflows.

Plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.

Handlers for three workflows:
- prepare_proposal (ProjectProposal versioning — existing)
- create_quote_proposal (quoting.Proposal from Quote)
- create_standalone_proposal (ProjectProposal + first version from scratch)
"""

import logging

logger = logging.getLogger(__name__)


def load_proposal(workflow_state: dict) -> dict:
    """
    Load proposal details into workflow state.
    No LLM — direct DB query.
    """
    from ai_agents.tools.proposal_tools import GetProposalDetailsTool

    tool = GetProposalDetailsTool()
    proposal_id = workflow_state.get("collected_entities", {}).get("proposal_id")

    if not proposal_id:
        return {**workflow_state, "error": "proposal_id is required"}

    result = tool._run(proposal_identifier=str(proposal_id), include_versions=True)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "current_proposal": result,
        },
    }


def check_readiness(workflow_state: dict) -> dict:
    """
    Run the proposal readiness check.
    No LLM — direct tool call.
    """
    from ai_agents.tools.proposal_tools import CheckProposalReadinessTool

    tool = CheckProposalReadinessTool()
    proposal_id = workflow_state.get("collected_entities", {}).get("proposal_id")

    if not proposal_id:
        return {**workflow_state, "error": "proposal_id is required for readiness check"}

    result = tool._run(proposal_id=int(proposal_id))

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "readiness_result": result,
        },
    }


def build_version_preview(workflow_state: dict) -> dict:
    """
    Format a preview card for the new proposal version.
    No LLM — pure data formatting.
    """
    entities = workflow_state.get("collected_entities", {})

    preview = {
        "proposal_id": entities.get("proposal_id"),
        "change_summary": entities.get("change_summary", ""),
        "change_reason": entities.get("change_reason", ""),
        "est_price": entities.get("est_price"),
        "est_delivery_date": entities.get("est_delivery_date"),
        "scope_notes": entities.get("scope_notes", ""),
        "line_items": entities.get("line_items", []),
        "proposal_title": entities.get("proposal_title"),
        "intro_letter": entities.get("intro_letter"),
        "opportunity_summary": entities.get("opportunity_summary"),
        "approach": entities.get("approach"),
        "objectives": entities.get("objectives"),
        "phases": entities.get("phases"),
        "timeline_summary": entities.get("timeline_summary"),
        "timeline_weeks": entities.get("timeline_weeks"),
        "revision_rounds": entities.get("revision_rounds"),
        "fee_schedule": entities.get("fee_schedule"),
        "terms": entities.get("terms"),
        "hourly_rate": entities.get("hourly_rate"),
    }

    # Remove None fields for clean preview
    preview = {k: v for k, v in preview.items() if v is not None}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "version_preview": preview,
        },
    }


def execute_create_version(workflow_state: dict) -> dict:
    """
    Create the new proposal version using the existing tool.
    No LLM — direct DB operation.
    """
    from ai_agents.tools.proposal_tools import CreateProposalVersionTool

    tool = CreateProposalVersionTool()
    payload = workflow_state.get("draft_payload", {}).get("version_preview", {})

    if not payload.get("proposal_id"):
        return {**workflow_state, "error": "proposal_id is required"}
    if not payload.get("change_summary"):
        return {**workflow_state, "error": "change_summary is required for a new version"}

    result = tool._run(**payload)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }


# ---------------------------------------------------------------------------
# create_quote_proposal workflow handlers
# ---------------------------------------------------------------------------


def resolve_quote_for_proposal(workflow_state: dict) -> dict:
    """Load quote, verify no existing proposal, extract context into draft_payload."""
    from quoting.models import Quote

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    quote_id = entities.get("quote_id")
    if not quote_id:
        return {**workflow_state, "error": "quote_id is required"}

    try:
        quote = (
            Quote.objects
            .select_related("client", "prepared_by")
            .prefetch_related(
                "line_items__product", "line_items__vendor",
                "line_items__pricing_rule", "service_lines",
            )
            .get(id=quote_id)
        )
    except Quote.DoesNotExist:
        return {**workflow_state, "error": f"Quote {quote_id} not found"}

    if hasattr(quote, "proposal") and quote.proposal is not None:
        p = quote.proposal
        return {
            **workflow_state,
            "error": (
                f"A proposal already exists for {quote.code} "
                f"(id={p.id}, status={p.status}). "
                "Use the existing proposal or delete it first."
            ),
            "draft_payload": {
                **draft_payload,
                "already_exists": True,
                "existing_proposal_id": p.id,
                "existing_status": p.status,
            },
        }

    client = quote.client
    client_name = client.name if client else "Unknown"
    client_email = (
        entities.get("client_email")
        or (client.email if client else None)
        or ""
    )

    from quoting.services.proposal_builder import determine_investment_section_type
    investment_type = determine_investment_section_type(quote)

    from ai_agents.tools.proposal_creation_tools import _fmt
    quote_summary = {
        "quote_id": quote.id,
        "quote_code": quote.code,
        "title": quote.title or "",
        "client_name": client_name,
        "client_email": client_email,
        "subtotal": _fmt(quote.subtotal),
        "tax": _fmt(getattr(quote, "tax_amount", None)),
        "total": _fmt(quote.total),
        "line_items_count": quote.line_items.count(),
        "service_lines_count": quote.service_lines.count(),
        "investment_type": investment_type,
    }

    return {
        **workflow_state,
        "collected_entities": {
            **entities,
            "resolved_quote_id": quote.id,
            "client_email": client_email,
        },
        "draft_payload": {
            **draft_payload,
            "quote_summary": quote_summary,
            "quote_resolved": True,
        },
    }


def generate_proposal_sections(workflow_state: dict) -> dict:
    """Call the section generator and cache results in Redis."""
    from ai_agents.tools.proposal_creation_tools import GenerateProposalSectionsTool

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    quote_id = entities.get("resolved_quote_id") or entities.get("quote_id")
    if not quote_id:
        return {**workflow_state, "error": "quote_id is required"}

    tool = GenerateProposalSectionsTool()
    result = tool._run(
        quote_id=quote_id,
        client_name=entities.get("client_name"),
        client_contact_name=entities.get("client_contact_name"),
        project_type=entities.get("project_type", "other"),
        project_description=entities.get("project_description"),
        why_now=entities.get("why_now"),
        client_industry=entities.get("client_industry"),
        tone=entities.get("tone"),
    )

    if result.get("error"):
        return {**workflow_state, "error": result["error"]}

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "generation_result": result,
            "sections_generated": True,
        },
    }


def preview_quote_proposal(workflow_state: dict) -> dict:
    """Build a preview card with section summaries and quote metadata."""
    draft_payload = workflow_state.get("draft_payload", {})
    quote_summary = draft_payload.get("quote_summary", {})
    gen_result = draft_payload.get("generation_result", {})

    from quoting.services.proposal_builder import pick_template_for_quote
    from quoting.models import Quote

    quote_id = quote_summary.get("quote_id")
    template_name = "Unknown"
    if quote_id:
        try:
            quote = Quote.objects.prefetch_related(
                "line_items", "service_lines"
            ).get(id=quote_id)
            tmpl = pick_template_for_quote(quote)
            if tmpl:
                template_name = tmpl.name
        except Quote.DoesNotExist:
            pass

    preview = {
        "quote_code": quote_summary.get("quote_code", ""),
        "client_name": quote_summary.get("client_name", ""),
        "client_email": quote_summary.get("client_email", ""),
        "total": quote_summary.get("total", ""),
        "investment_type": quote_summary.get("investment_type", ""),
        "template": template_name,
        "sections_generated": gen_result.get("sections_generated", []),
        "section_previews": gen_result.get("section_previews", {}),
        "total_chars": gen_result.get("total_chars", 0),
    }

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "proposal_preview": preview,
        },
    }


def execute_create_quote_proposal(workflow_state: dict) -> dict:
    """Create the quoting.Proposal using cached sections."""
    from ai_agents.tools.proposal_creation_tools import CreateProposalFromQuoteTool

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    quote_id = entities.get("resolved_quote_id") or entities.get("quote_id")
    client_email = entities.get("client_email", "")
    template_id = entities.get("template_id")
    valid_days = entities.get("valid_days", 30)

    if not quote_id:
        return {**workflow_state, "error": "quote_id is required"}
    if not client_email:
        return {**workflow_state, "error": "client_email is required"}

    tool = CreateProposalFromQuoteTool()
    result = tool._run(
        quote_id=quote_id,
        client_email=client_email,
        template_id=template_id,
        valid_days=valid_days,
    )

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "result": result,
        },
    }


# ---------------------------------------------------------------------------
# create_standalone_proposal workflow handlers
# ---------------------------------------------------------------------------


def resolve_client_for_standalone(workflow_state: dict) -> dict:
    """Resolve client from name, email, or focus context client_id."""
    from ai_agents.tools.client_tools import SearchClientsTool
    from user.models import User

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    # Try direct client_id first (from focus context or explicit)
    client_id = entities.get("client_id") or entities.get("client")
    if client_id and str(client_id).isdigit():
        client = User.objects.filter(id=int(client_id)).first()
        if client:
            return {
                **workflow_state,
                "collected_entities": {
                    **entities,
                    "resolved_client_id": client.id,
                    "client_name": client.name or client.email,
                    "client_email": client.email,
                },
                "draft_payload": {
                    **draft_payload,
                    "client_resolved": True,
                },
            }

    # Try searching by name or email
    query = (
        entities.get("client_name")
        or entities.get("client_email")
        or entities.get("client")
        or ""
    )
    if not query:
        return {
            **workflow_state,
            "draft_payload": {
                **draft_payload,
                "client_resolved": False,
                "client_search_results": [],
            },
        }

    tool = SearchClientsTool()
    results = tool._run(query=str(query), limit=5)
    clients = results.get("clients", [])

    if len(clients) == 1:
        c = clients[0]
        return {
            **workflow_state,
            "collected_entities": {
                **entities,
                "resolved_client_id": c["id"],
                "client_name": c.get("name", c.get("email", "")),
                "client_email": c.get("email", ""),
            },
            "draft_payload": {
                **draft_payload,
                "client_resolved": True,
            },
        }

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "client_resolved": False,
            "client_search_results": clients,
        },
    }


def _cache_standalone_draft(client_id: int, title: str, content: dict) -> str:
    """Cache generated standalone proposal content. Returns cache key."""
    from django.core.cache import cache
    import hashlib
    slug = hashlib.md5(f"{client_id}:{title}".encode()).hexdigest()[:12]
    key = f"standalone_proposal_draft:{slug}"
    cache.set(key, content, timeout=3600)
    return key


def _pop_standalone_draft(cache_key: str) -> dict | None:
    """Retrieve and remove cached standalone proposal draft."""
    from django.core.cache import cache
    content = cache.get(cache_key)
    if content:
        cache.delete(cache_key)
    return content


def generate_standalone_proposal_content(workflow_state: dict) -> dict:
    """AI-generate polished proposal sections from rough user inputs."""
    import json as _json
    from langchain_openai import ChatOpenAI
    from langchain_core.messages import HumanMessage, SystemMessage
    from ai_agents.services.proposal_skills import compose_rules_prompt

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    if not entities.get("resolved_client_id"):
        return {**workflow_state, "error": "Client must be resolved before generating content"}

    client_name = entities.get("client_name", "Valued Client")
    contact_name = client_name.split()[0] if client_name else "there"
    title = entities.get("title", "Untitled Proposal")
    proposal_type = entities.get("proposal_type", "other")
    scope_summary = entities.get("scope_summary", "")
    approach_notes = entities.get("approach_notes", "")
    objectives = entities.get("objectives", [])
    phases = entities.get("phases", [])
    timeline_notes = entities.get("timeline_notes", "")
    terms_notes = entities.get("terms_notes", "")
    est_delivery_date = entities.get("est_delivery_date", "")
    est_price = entities.get("est_price")

    rules_prompt = compose_rules_prompt(project_type=proposal_type)

    system_parts = [
        "You are a senior proposal writer for LFB (Loaded For Bear), a creative agency "
        "in Memphis, TN that delivers branded merchandise, website design/development, "
        "SEO strategy, and marketing campaigns. The founder is Michael Carpenter.\n\n"
        "You write long-form, high-quality proposals that read like a narrative — "
        "not a menu of services. Every section must be substantive, specific to the "
        "client's situation, and written in Michael's voice: professional but "
        "conversational, confident without being salesy, direct and declarative.\n\n"
        "CRITICAL LENGTH REQUIREMENT: Each section must be AT LEAST 3-5 substantial "
        "paragraphs (except timeline which can use phases). One-sentence sections are "
        "unacceptable. The total proposal should fill 8-12 pages when formatted. "
        "Write as if this proposal needs to win a $10K-$50K engagement.",
    ]
    if rules_prompt:
        system_parts.append(rules_prompt)
    system_parts.append(
        "\nOutput ONLY valid JSON with these exact keys: "
        "intro_letter, opportunity_summary, approach, objectives, "
        "scope_of_work, timeline_summary, terms. "
        "intro_letter, opportunity_summary, approach, scope_of_work, timeline_summary, "
        "and terms are plain text strings with paragraph breaks (use \\n\\n). "
        "objectives is a JSON array of strings. "
        "No markdown formatting, no headers, no bullet markers in text fields. No extra keys."
    )
    system = "\n\n".join(system_parts)

    prompt_parts = [
        f"Write a complete, detailed proposal based on these inputs:\n",
        f"Proposal title: {title}",
        f"Client company: {client_name}",
        f"Client contact (first name): {contact_name}",
        f"Proposal type: {proposal_type}",
    ]
    if scope_summary:
        prompt_parts.append(f"What the client needs: {scope_summary}")
    if approach_notes:
        prompt_parts.append(f"How we'll approach this: {approach_notes}")
    if objectives:
        obj_text = ", ".join(objectives) if isinstance(objectives, list) else str(objectives)
        prompt_parts.append(f"Key objectives: {obj_text}")
    if phases:
        phases_text = _json.dumps(phases) if isinstance(phases, list) else str(phases)
        prompt_parts.append(f"Phases/pricing: {phases_text}")
    if timeline_notes:
        prompt_parts.append(f"Timeline: {timeline_notes}")
    if terms_notes:
        prompt_parts.append(f"Terms/assumptions: {terms_notes}")
    if est_delivery_date:
        prompt_parts.append(f"Target delivery: {est_delivery_date}")

    prompt_parts.append(
        "\nReturn JSON with these keys. EACH section must be detailed and substantive:\n\n"

        "- intro_letter: A warm, personal letter addressed to the client contact by "
        "first name. 3-5 paragraphs. Reference their specific situation, what you "
        "discussed, why this project matters to them. End with 'Best,\\nMichael'.\n\n"

        "- opportunity_summary: 3-5 paragraphs framing why this matters RIGHT NOW for "
        "the client. Describe the landscape they operate in. What problem or opportunity "
        "are they facing? Frame the problem fully before any solution.\n\n"

        "- approach: 4-6 paragraphs describing HOW LFB will execute this project. "
        "Break into named sub-strategies or phases with detailed explanations.\n\n"

        "- objectives: JSON array of 4-8 concrete project objectives as strings.\n\n"

        "- scope_of_work: 3-5 paragraphs listing concrete deliverables organized by "
        "category. Be specific about what will be produced.\n\n"

        "- timeline_summary: Break into numbered phases with timeframes. Include total "
        "estimated timeline. At minimum 2-3 paragraphs.\n\n"

        "- terms: Include ALL of these subsections as separate paragraphs: "
        "assumptions and client responsibilities, scope disclaimer (out-of-scope at $200/hr), "
        "payment schedule, lead times, client responsibilities, "
        "self-promotion rights, miscellaneous (estimate valid 30 days)."
    )
    prompt = "\n".join(prompt_parts)

    try:
        llm = ChatOpenAI(model="gpt-4o", temperature=0.5, max_tokens=8000)
        response = llm.invoke([SystemMessage(content=system), HumanMessage(content=prompt)])
        raw = response.content.strip()

        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip().rstrip("```").strip()

        content = _json.loads(raw)
    except Exception as exc:
        logger.warning("AI generation failed for standalone proposal: %s", exc)
        content = {
            "intro_letter": (
                f"Dear {contact_name},\n\n"
                "Thank you for the opportunity to work together. We are pleased to present "
                "this proposal for your upcoming project.\n\nBest,\nMichael"
            ),
            "opportunity_summary": scope_summary or "To be detailed during discovery.",
            "approach": approach_notes or "LFB will execute this in clearly defined phases.",
            "objectives": objectives if isinstance(objectives, list) else [],
            "scope_of_work": "Deliverables will be confirmed during the discovery phase.",
            "timeline_summary": timeline_notes or "Timeline to be confirmed during kickoff.",
            "terms": terms_notes or (
                "A 50% deposit is required to begin. The remaining balance is "
                "due upon delivery. This proposal is valid for 30 days."
            ),
        }

    if not isinstance(content.get("objectives"), list):
        content["objectives"] = []

    client_id = entities.get("resolved_client_id", 0)
    cache_key = _cache_standalone_draft(client_id, title, content)

    section_previews = {}
    total_chars = 0
    for key, val in content.items():
        if isinstance(val, str):
            section_previews[key] = val[:150] + ("..." if len(val) > 150 else "")
            total_chars += len(val)
        elif isinstance(val, list):
            section_previews[key] = f"{len(val)} items"

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "content_generated": True,
            "cache_key": cache_key,
            "section_previews": section_previews,
            "total_chars": total_chars,
            "objectives_count": len(content.get("objectives", [])),
        },
    }


def build_standalone_proposal_preview(workflow_state: dict) -> dict:
    """Build a preview card for standalone proposal before creation."""
    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    preview = {
        "title": entities.get("title", "Untitled Proposal"),
        "client_name": entities.get("client_name", "Unknown"),
        "client_email": entities.get("client_email", ""),
        "proposal_type": entities.get("proposal_type", "other"),
        "est_delivery_date": entities.get("est_delivery_date"),
        "est_price": entities.get("est_price"),
        "phases": entities.get("phases", []),
        "section_previews": draft_payload.get("section_previews", {}),
        "total_chars": draft_payload.get("total_chars", 0),
        "objectives_count": draft_payload.get("objectives_count", 0),
        "content_generated": draft_payload.get("content_generated", False),
    }

    if isinstance(preview["phases"], list) and preview["phases"]:
        total = sum(
            float(p.get("fee", 0) or 0)
            for p in preview["phases"]
            if isinstance(p, dict)
        )
        if total > 0 and not preview.get("est_price"):
            preview["est_price"] = total

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "proposal_preview": preview,
        },
    }


def execute_create_standalone_proposal(workflow_state: dict) -> dict:
    """Atomically create ProjectProposal + first ProposalVersion."""
    from datetime import date as date_type
    from decimal import Decimal
    from django.db import transaction
    from project.models import ProjectProposal, ProposalVersion
    from project.constants import (
        OpportunityTypeChoices,
        ProjectProposalStatusChoices as S,
    )
    from user.models import User

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    client_id = entities.get("resolved_client_id")
    if not client_id:
        return {**workflow_state, "error": "No client resolved — cannot create proposal"}

    client = User.objects.filter(id=client_id).first()
    if not client:
        return {**workflow_state, "error": f"Client {client_id} not found"}

    title = entities.get("title", "Untitled Proposal")
    proposal_type = entities.get("proposal_type", OpportunityTypeChoices.MERCHANDISE)

    valid_types = {c for c, _ in OpportunityTypeChoices.choices}
    if proposal_type not in valid_types:
        proposal_type = OpportunityTypeChoices.OTHER

    delivery = None
    if entities.get("est_delivery_date"):
        try:
            delivery = date_type.fromisoformat(str(entities["est_delivery_date"]))
        except (ValueError, TypeError):
            pass

    # Retrieve AI-generated content from cache
    cache_key = draft_payload.get("cache_key")
    content = {}
    if cache_key:
        content = _pop_standalone_draft(cache_key) or {}

    # Calculate total price from phases if available
    phases = entities.get("phases", [])
    est_price = Decimal(0)
    if isinstance(phases, list) and phases:
        for p in phases:
            if isinstance(p, dict):
                try:
                    est_price += Decimal(str(p.get("fee", 0) or 0))
                except Exception:
                    pass
    if entities.get("est_price"):
        try:
            est_price = Decimal(str(entities["est_price"]))
        except Exception:
            pass

    # Fee schedule: default 50/50 split when pricing is available
    fee_schedule = []
    if est_price > 0:
        fee_schedule = [
            {"milestone": "Project kickoff", "percent": 50, "amount": float(est_price * Decimal("0.5"))},
            {"milestone": "Final delivery", "percent": 50, "amount": float(est_price * Decimal("0.5"))},
        ]

    try:
        with transaction.atomic():
            proposal = ProjectProposal.objects.create(
                client=client,
                title=title,
                proposal_type=proposal_type,
                status=S.DRAFT,
                est_delivery_date=delivery,
                est_price=est_price,
                num_allowed_task_revisions=3,
            )

            version = ProposalVersion.objects.create(
                proposal=proposal,
                version_number=1,
                change_summary="Initial draft generated by Bravo",
                proposal_title=title,
                intro_letter=content.get("intro_letter", ""),
                opportunity_summary=content.get("opportunity_summary", ""),
                approach=content.get("approach", ""),
                scope_notes=content.get("scope_of_work", ""),
                objectives=content.get("objectives", []),
                phases=phases,
                timeline_summary=content.get("timeline_summary", ""),
                fee_schedule=fee_schedule,
                terms=content.get("terms", ""),
                est_price=est_price if est_price > 0 else None,
                est_delivery_date=delivery,
                hourly_rate=Decimal("200"),
            )
    except Exception as exc:
        logger.exception("Failed to create standalone proposal")
        return {**workflow_state, "error": f"Failed to create proposal: {exc}"}

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "result": {
                "success": True,
                "proposal_id": proposal.id,
                "version_number": version.version_number,
                "status": proposal.status,
                "title": proposal.title,
                "client_name": client.name or client.email,
                "est_price": float(est_price) if est_price else None,
                "message": (
                    f"Proposal '{title}' created in DRAFT for {client.name or client.email} "
                    f"(ID: {proposal.id}, Version 1). "
                    f"Use 'advance proposal status' to move through the lifecycle, "
                    f"or 'push to Qwilr' when ready to send."
                ),
            },
        },
    }

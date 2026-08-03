from __future__ import annotations

from typing import Any

SCHEMA_VERSION = "1"

RUSH_OPTIONS = [
    {"value": True, "label": "Yes — rush order"},
    {"value": False, "label": "No — standard timeline"},
]


def _question(
    key: str,
    number: int,
    label: str,
    input_type: str,
    *,
    required: bool = True,
    options: list | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {
        "key": key,
        "number": number,
        "label": label,
        "input_type": input_type,
        "required": required,
    }
    if options is not None:
        q["options"] = options
    return q


def _address_label(address) -> str:
    name = (address.name or "").strip() or "Location"
    parts = [
        address.address_line1,
        address.city,
        address.state,
        address.postal_code,
    ]
    line = ", ".join(p for p in parts if p)
    return f"{name}: {line}" if line else name


def build_conversion_questions(quote) -> list[dict[str, Any]]:
    """
    Build the question list for a quote.

    - ship_to: only when the client has 2+ addresses and quote has no ship_to yet
    - is_rush: always
    - vendor_instructions: always (optional)
    """
    questions: list[dict[str, Any]] = []
    number = 1

    client = getattr(quote, "client", None)
    if client is not None and not quote.ship_to_address_id:
        from user.models import Address

        addresses = list(Address.objects.filter(user=client).order_by("id"))
        if len(addresses) > 1:
            options = [
                {"value": a.pk, "label": _address_label(a)} for a in addresses
            ]
            questions.append(
                _question(
                    "ship_to",
                    number,
                    "Which store should this ship to?",
                    "select",
                    options=options,
                )
            )
            number += 1

    questions.append(
        _question(
            "is_rush",
            number,
            "Is this a rush order?",
            "radio",
            options=RUSH_OPTIONS,
        )
    )
    number += 1

    questions.append(
        _question(
            "vendor_instructions",
            number,
            "Any special instructions for the vendor?",
            "textarea",
            required=False,
        )
    )

    return questions


def get_schema(quote=None) -> dict[str, Any]:
    """Static/dynamic schema for FE cards. Pass quote for address options."""
    questions = build_conversion_questions(quote) if quote is not None else [
        _question("is_rush", 1, "Is this a rush order?", "radio", options=RUSH_OPTIONS),
        _question(
            "vendor_instructions",
            2,
            "Any special instructions for the vendor?",
            "textarea",
            required=False,
        ),
    ]
    return {"version": SCHEMA_VERSION, "questions": questions}

"""
Interactive Message Schemas for AI Chatbot

Defines structured message types that the frontend can render as interactive UI:
- choice: Single selection buttons
- multi_select: Multiple selection checkboxes
- form: Dynamic form with fields
- text: Plain text message (default)

Frontend (React) will parse these and render appropriate UI components.
"""

from typing import Any, Literal
from pydantic import BaseModel, Field


class ChoiceOption(BaseModel):
    """Single option in a choice or multi-select."""
    label: str = Field(description="Display text for this option")
    value: str = Field(description="Value sent back when selected")
    description: str | None = Field(None, description="Optional help text")
    recommended: bool = Field(default=False, description="Mark as recommended")


class TextMessage(BaseModel):
    """Plain text message (default)."""
    type: Literal["text"] = "text"
    content: str = Field(description="Message content")


class ChoiceMessage(BaseModel):
    """
    Single-choice selection (renders as buttons or radio group).

    Example: Work type selection, decoration method choice, yes/no confirmation
    """
    type: Literal["choice"] = "choice"
    message: str = Field(description="Question or prompt to display")
    options: list[ChoiceOption] = Field(description="List of choices (2-6 options)")
    allow_custom: bool = Field(
        default=False,
        description="Allow user to enter custom value (shows 'Other' option)"
    )


class MultiSelectMessage(BaseModel):
    """
    Multiple-choice selection (renders as checkboxes).

    Example: Selecting multiple merchandise items, file formats needed
    """
    type: Literal["multi_select"] = "multi_select"
    message: str = Field(description="Question or prompt to display")
    options: list[ChoiceOption] = Field(description="List of choices")
    min_selections: int = Field(default=1, description="Minimum selections required")
    max_selections: int | None = Field(None, description="Maximum selections allowed")


class FormField(BaseModel):
    """Single field in a dynamic form."""
    name: str = Field(description="Field name (sent back in response)")
    label: str = Field(description="Display label")
    type: Literal["text", "number", "email", "textarea", "select"] = Field(
        description="Input type"
    )
    required: bool = Field(default=True, description="Is this field required?")
    placeholder: str | None = Field(None, description="Placeholder text")
    options: list[ChoiceOption] | None = Field(
        None,
        description="Options for select fields"
    )


class FormMessage(BaseModel):
    """
    Dynamic form with multiple fields (renders as a form).

    Example: Shipping address form, project details form
    """
    type: Literal["form"] = "form"
    message: str = Field(description="Form heading or instructions")
    fields: list[FormField] = Field(description="Form fields")
    submit_label: str = Field(default="Submit", description="Submit button text")


class ConfirmationMessage(BaseModel):
    """
    Yes/No confirmation dialog (renders as buttons).

    Example: "Does this summary look correct?"
    """
    type: Literal["confirmation"] = "confirmation"
    message: str = Field(description="Confirmation question")
    details: str | None = Field(None, description="Additional details to show")
    yes_label: str = Field(default="Yes", description="Confirm button text")
    no_label: str = Field(default="No", description="Reject button text")


# Union type for all message types
InteractiveMessage = (
    TextMessage | ChoiceMessage | MultiSelectMessage | FormMessage | ConfirmationMessage
)


# Map of `type` -> validating model. Only these LLM-authored interactive types
# are schema-validated; others (email_list, data_table) are produced by tools,
# not hand-written JSON, so they pass through unvalidated.
_VALIDATED_TYPES: dict[str, type[BaseModel]] = {
    "choice": ChoiceMessage,
    "multi_select": MultiSelectMessage,
    "form": FormMessage,
    "confirmation": ConfirmationMessage,
}

# Interactive types the orchestrator will emit from a parsed ```json block,
# even when there's no Pydantic model to validate them against.
PASSTHROUGH_TYPES: frozenset[str] = frozenset({"email_list", "data_table"})

# All interactive types the parser recognises.
RECOGNISED_TYPES: frozenset[str] = frozenset(_VALIDATED_TYPES) | PASSTHROUGH_TYPES


def validate_interactive(data: dict) -> dict | None:
    """Validate + normalise a parsed interactive-UI dict.

    Returns a clean dict ready to emit to the frontend, or ``None`` if the
    payload isn't a recognised/valid interactive message. For the four
    LLM-authored types this runs the Pydantic model (dropping malformed
    payloads instead of shipping broken UI); pass-through types are returned
    as-is. Never raises.
    """
    if not isinstance(data, dict):
        return None
    msg_type = data.get("type")
    if msg_type in _VALIDATED_TYPES:
        try:
            model = _VALIDATED_TYPES[msg_type]
            return model.model_validate(data).model_dump()
        except Exception:
            return None
    if msg_type in PASSTHROUGH_TYPES:
        return data
    return None


def create_choice_message(
    message: str,
    options: list[dict[str, Any]],
    allow_custom: bool = False
) -> dict:
    """
    Helper to create a choice message.

    Args:
        message: Question to ask
        options: List of dicts with 'label', 'value', optional 'description', 'recommended'
        allow_custom: Allow custom input

    Returns:
        Dict representation of ChoiceMessage

    Example:
        >>> create_choice_message(
        ...     "Which decoration method?",
        ...     [
        ...         {"label": "Screen Printing", "value": "screen_printing", "recommended": True},
        ...         {"label": "Embroidery", "value": "embroidery"},
        ...     ]
        ... )
    """
    choice_options = [ChoiceOption(**opt) for opt in options]
    msg = ChoiceMessage(
        message=message,
        options=choice_options,
        allow_custom=allow_custom
    )
    return msg.model_dump()


def create_multi_select_message(
    message: str,
    options: list[dict[str, Any]],
    min_selections: int = 1,
    max_selections: int | None = None
) -> dict:
    """
    Helper to create a multi-select message.

    Example:
        >>> create_multi_select_message(
        ...     "Which items do you need?",
        ...     [
        ...         {"label": "T-Shirt", "value": "tshirt"},
        ...         {"label": "Hoodie", "value": "hoodie"},
        ...         {"label": "Mug", "value": "mug"},
        ...     ],
        ...     min_selections=1,
        ...     max_selections=3
        ... )
    """
    choice_options = [ChoiceOption(**opt) for opt in options]
    msg = MultiSelectMessage(
        message=message,
        options=choice_options,
        min_selections=min_selections,
        max_selections=max_selections
    )
    return msg.model_dump()


def create_form_message(
    message: str,
    fields: list[dict[str, Any]],
    submit_label: str = "Submit"
) -> dict:
    """
    Helper to create a form message.

    Example:
        >>> create_form_message(
        ...     "Please provide shipping address:",
        ...     [
        ...         {"name": "name", "label": "Full Name", "type": "text"},
        ...         {"name": "address", "label": "Street Address", "type": "textarea"},
        ...         {"name": "city", "label": "City", "type": "text"},
        ...         {"name": "state", "label": "State", "type": "text"},
        ...         {"name": "zip", "label": "ZIP Code", "type": "text"},
        ...     ]
        ... )
    """
    form_fields = [FormField(**field) for field in fields]
    msg = FormMessage(
        message=message,
        fields=form_fields,
        submit_label=submit_label
    )
    return msg.model_dump()


def create_confirmation_message(
    message: str,
    details: str | None = None,
    yes_label: str = "Yes",
    no_label: str = "No"
) -> dict:
    """
    Helper to create a confirmation message.

    Example:
        >>> create_confirmation_message(
        ...     "Does everything look correct?",
        ...     details="Project: Summer Campaign\\nItems: 100 T-Shirts\\nDelivery: June 15"
        ... )
    """
    msg = ConfirmationMessage(
        message=message,
        details=details,
        yes_label=yes_label,
        no_label=no_label
    )
    return msg.model_dump()

"""
Interactive-UI tool.

`present_interactive` lets an agent render a structured choice / confirmation /
form / multi-select card WITHOUT hand-writing a ```json block in its prose.

Why this exists: the legacy approach (agent writes raw interactive JSON into its
reply, orchestrator regex-extracts it) is fragile — LLMs drop the closing fence
or emit malformed payloads, leaking raw JSON to the user. Calling this tool
instead returns a Pydantic-validated payload that the orchestrator emits
directly as an `interactive` frame (captured into `_pending_interactive`).

The tool is READ-ONLY (no DB writes); it must be listed in TOOLS_AUTO_APPROVE
so it runs without an approval card.
"""

from typing import Any, List, Literal, Optional, Type

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.schemas.interactive_messages import validate_interactive


class _OptionIn(BaseModel):
    label: str = Field(description="Button text the user sees")
    value: str = Field(description="Value sent back when the user picks this")
    description: Optional[str] = Field(default=None, description="Optional help text")
    recommended: bool = Field(default=False, description="Mark as recommended")


class _FieldIn(BaseModel):
    name: str = Field(description="Field key sent back on submit")
    label: str = Field(description="Display label")
    type: Literal["text", "number", "email", "textarea", "select"] = "text"
    required: bool = True
    placeholder: Optional[str] = None
    options: Optional[List[_OptionIn]] = Field(
        default=None, description="Options when type='select'"
    )


class PresentInteractiveInput(BaseModel):
    ui_type: Literal["choice", "multi_select", "form", "confirmation"] = Field(
        description=(
            "choice = pick ONE of several options; multi_select = pick several; "
            "confirmation = yes/no; form = collect typed fields."
        )
    )
    message: str = Field(description="The question or prompt shown above the controls")
    options: List[_OptionIn] = Field(
        default_factory=list,
        description="Options for choice / multi_select (2-6 recommended)",
    )
    fields: List[_FieldIn] = Field(
        default_factory=list, description="Fields for a form"
    )
    details: Optional[str] = Field(
        default=None, description="Extra details to show on a confirmation"
    )
    yes_label: str = Field(default="Yes", description="Confirm button text (confirmation)")
    no_label: str = Field(default="No", description="Reject button text (confirmation)")
    min_selections: int = Field(default=1, description="Min picks (multi_select)")
    max_selections: Optional[int] = Field(default=None, description="Max picks (multi_select)")
    submit_label: str = Field(default="Submit", description="Submit button text (form)")


class PresentInteractiveTool(BaseTool):
    """Render an interactive choice/confirmation/form/multi-select card."""

    name: str = "present_interactive"
    description: str = (
        "Show the user an interactive UI card instead of plain text. Use this "
        "whenever you want them to PICK from options, CONFIRM yes/no, or FILL a "
        "short form — e.g. choosing a design style, a work type, or confirming a "
        "summary. Prefer this over listing options as text. Read-only."
    )
    args_schema: Type[BaseModel] = PresentInteractiveInput

    def _run(
        self,
        ui_type: str,
        message: str,
        options: Optional[List[dict]] = None,
        fields: Optional[List[dict]] = None,
        details: Optional[str] = None,
        yes_label: str = "Yes",
        no_label: str = "No",
        min_selections: int = 1,
        max_selections: Optional[int] = None,
        submit_label: str = "Submit",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": ui_type, "message": message}

        if ui_type in ("choice", "multi_select"):
            payload["options"] = [_coerce(o) for o in (options or [])]
            if ui_type == "multi_select":
                payload["min_selections"] = min_selections
                if max_selections is not None:
                    payload["max_selections"] = max_selections
        elif ui_type == "form":
            payload["fields"] = [_coerce(f) for f in (fields or [])]
            payload["submit_label"] = submit_label
        elif ui_type == "confirmation":
            if details:
                payload["details"] = details
            payload["yes_label"] = yes_label
            payload["no_label"] = no_label

        validated = validate_interactive(payload)
        if validated is None:
            return {
                "status": "error",
                "error": (
                    f"Could not build a valid '{ui_type}' card. Check that "
                    "options have both label and value, or fields have name+label."
                ),
            }

        # The orchestrator detects this key and emits the interactive frame.
        return {
            "status": "presented",
            "_interactive_ui": validated,
            "summary": message,
        }

    async def _arun(self, *args, **kwargs) -> dict[str, Any]:
        return self._run(*args, **kwargs)


def _coerce(item: Any) -> dict:
    """Accept pydantic models or plain dicts; drop None values."""
    if hasattr(item, "model_dump"):
        item = item.model_dump()
    if isinstance(item, dict):
        return {k: v for k, v in item.items() if v is not None}
    return item

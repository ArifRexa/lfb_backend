"""
Example: How to Use Interactive UI in Custom Agents

This shows how to programmatically create interactive messages
if you're building custom agents (not using the prompt-based approach).

For the ProfessionalProjectManagerAgent, the system prompt guides the LLM
to return JSON directly. This is for advanced/custom agents.
"""

from ai_agents.schemas.interactive_messages import (
    create_choice_message,
    create_multi_select_message,
    create_form_message,
    create_confirmation_message,
)


# Example 1: Create a choice message for decoration methods
def example_decoration_choice():
    """Show decoration method options as buttons."""

    # Get decoration methods from database
    from project.models import DecorationMethod

    methods = DecorationMethod.objects.filter(is_active=True)

    # Build options
    options = []
    for method in methods:
        options.append(
            {
                "label": method.name,
                "value": str(method.id),
                "description": method.description or method.best_for,
                # Recommend screen printing for common use
                "recommended": "screen" in method.name.lower(),
            }
        )

    # Create choice message
    choice_msg = create_choice_message(
        message="How would you like the logo applied to the merchandise?",
        options=options,
        allow_custom=False,
    )

    # This returns a dict that can be sent to frontend
    return choice_msg

    # Frontend will render as:
    # "How would you like the logo applied to the merchandise?"
    # [ Screen Printing ⭐ ] (recommended)
    # [ Embroidery ]
    # [ Heat Transfer ]


# Example 2: Multi-select for merchandise items
def example_merch_items_multiselect(work_type_id: int):
    """Show merchandise items as checkboxes."""

    from project.models import MerchItem

    items = MerchItem.objects.filter(
        work_type_id=work_type_id, is_active=True
    ).order_by("order", "name")

    options = []
    for item in items:
        options.append(
            {
                "label": item.name,
                "value": str(item.id),
                "description": item.sizing_notes if item.sizing_notes else None,
            }
        )

    multi_select_msg = create_multi_select_message(
        message="Which merchandise items would you like? (Select all that apply)",
        options=options,
        min_selections=1,
        max_selections=None,  # No limit
    )

    return multi_select_msg

    # Frontend will render as:
    # "Which merchandise items would you like? (Select all that apply)"
    # ☐ T-Shirt
    # ☐ Hoodie
    # ☐ Mug
    # ☐ Hat
    # [Continue] button


# Example 3: Shipping address form
def example_shipping_address_form():
    """Show shipping address form."""

    form_msg = create_form_message(
        message="Please provide the shipping address for delivery:",
        fields=[
            {
                "name": "name",
                "label": "Full Name",
                "type": "text",
                "required": True,
                "placeholder": "John Smith",
            },
            {
                "name": "address",
                "label": "Street Address",
                "type": "textarea",
                "required": True,
                "placeholder": "123 Main Street, Apt 4B",
            },
            {
                "name": "city",
                "label": "City",
                "type": "text",
                "required": True,
                "placeholder": "Chicago",
            },
            {
                "name": "state",
                "label": "State",
                "type": "text",
                "required": True,
                "placeholder": "IL",
            },
            {
                "name": "zip",
                "label": "ZIP Code",
                "type": "text",
                "required": True,
                "placeholder": "60601",
            },
        ],
        submit_label="Continue to Summary",
    )

    return form_msg

    # Frontend will render as:
    # "Please provide the shipping address for delivery:"
    # [Full Name: _____________]
    # [Street Address: ________]
    # [City: __________________]
    # [State: _________________]
    # [ZIP Code: ______________]
    # [Continue to Summary]


# Example 4: Final confirmation
def example_project_confirmation(project_summary: str):
    """Show project summary for final confirmation."""

    confirmation_msg = create_confirmation_message(
        message="Does this project summary look correct?",
        details=project_summary,
        yes_label="Yes, create this project",
        no_label="No, let me make changes",
    )

    return confirmation_msg

    # Frontend will render as:
    # "Does this project summary look correct?"
    #
    # ┌─────────────────────────────────┐
    # │ Project: Summer Campaign 2025   │
    # │ Items: 100 T-Shirts             │
    # │ Decoration: Screen Printing     │
    # │ Deadline: June 15, 2025         │
    # │ Delivery: Standard Shipping     │
    # └─────────────────────────────────┘
    #
    # [Yes, create this project] [No, let me make changes]


# Example 5: Using in a custom agent node
def custom_agent_node(state: dict) -> dict:
    """
    Example of how to use interactive messages in a custom LangGraph node.

    This is for advanced users building custom agents.
    ProfessionalProjectManagerAgent uses prompt-based approach instead.
    """

    # Determine what to ask based on state
    if not state.get("decoration_method"):
        # Need to ask about decoration method
        interactive_msg = example_decoration_choice()

        return {
            "messages": [
                {
                    "role": "assistant",
                    "content": "Let me show you the available decoration methods.",
                    "interactive_ui": interactive_msg,  # Special field for UI
                }
            ]
        }

    # Continue conversation...
    return {"messages": [...]}


# Example 6: How the consumer processes these
def consumer_example():
    """
    This is what happens in the consumer.

    The consumer automatically:
    1. Detects interactive messages in agent responses
    2. Sends them to frontend via WebSocket
    3. Receives user selections
    4. Converts them to text for conversation history
    """

    # When agent returns this:
    agent_response = {"type": "text", "content": "I see you need branded apparel."}

    # Or this (with interactive UI):
    agent_response_with_ui = {
        "type": "interactive",
        "data": {
            "type": "choice",
            "message": "Which decoration method?",
            "options": [
                {"label": "Screen Printing", "value": "screen_printing"},
                {"label": "Embroidery", "value": "embroidery"},
            ],
        },
    }

    # Consumer sends to frontend:
    # ws.send(json.dumps(agent_response_with_ui))

    # User clicks "Screen Printing" → Frontend sends:
    user_selection = {
        "type": "choice",
        "value": "screen_printing",
        "label": "Screen Printing",
    }

    # Consumer receives and converts to text message:
    # "Screen Printing"
    # Agent sees: User: "Screen Printing"
    # And continues conversation naturally!


if __name__ == "__main__":
    """Run examples to see JSON output."""

    print("=" * 60)
    print("EXAMPLE 1: Decoration Method Choice")
    print("=" * 60)
    import json

    print(json.dumps(example_decoration_choice(), indent=2))

    print("\n" + "=" * 60)
    print("EXAMPLE 2: Merchandise Items Multi-Select")
    print("=" * 60)
    # print(json.dumps(example_merch_items_multiselect(work_type_id=1), indent=2))

    print("\n" + "=" * 60)
    print("EXAMPLE 3: Shipping Address Form")
    print("=" * 60)
    print(json.dumps(example_shipping_address_form(), indent=2))

    print("\n" + "=" * 60)
    print("EXAMPLE 4: Project Confirmation")
    print("=" * 60)
    summary = """Project: Summer Campaign 2025
Items: 100 T-Shirts (Mixed sizes)
Decoration: Screen Printing
Deadline: June 15, 2025
Delivery: Standard Shipping to Chicago, IL"""

    print(json.dumps(example_project_confirmation(summary), indent=2))

    print("\n" + "=" * 60)
    print("Ready to use! See INTERACTIVE_UI_GUIDE.md for frontend integration.")
    print("=" * 60)

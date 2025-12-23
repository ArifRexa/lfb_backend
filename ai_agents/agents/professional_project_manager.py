"""
Professional Project Manager AI Agent

A comprehensive, production-ready AI agent that:
- Handles ALL types of projects (design, merchandise, digital, website, etc.)
- Gathers complete project information naturally
- Extracts structured data accurately
- Generates professional HTML briefs
- Creates projects with all details in database
- Handles merchandise items properly
- Uses current date/time context
"""

from typing import Literal
from datetime import date
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, AIMessage
from langchain.tools import BaseTool
from langgraph.graph import StateGraph, END, START, MessagesState
from langgraph.prebuilt import ToolNode

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetWorkTypesTool,
    GetMerchItemsTool,
    GetDecorationMethodsTool,
    GetDeliveryMethodsTool,
)


class ProfessionalChatState(MessagesState):
    """State for professional project management conversations."""
    user_id: int | None
    user_name: str | None
    conversation_complete: bool
    project_created: bool
    project_id: int | None
    project_code: str | None


class ProfessionalProjectManagerAgent(BaseAgent):
    """
    Professional AI Project Manager that handles all project types.

    Capabilities:
    - Natural, consultative conversation style
    - Adapts questions based on project type
    - Gathers all necessary information
    - Understands context and asks smart follow-up questions
    - Knows when enough information is collected
    """

    agent_name = "professional_project_manager"
    default_model = "gpt-4o-mini"
    default_temperature = 0.8  # Slightly higher for more natural, varied responses
    default_max_tokens = 1200

    def get_system_prompt(self) -> str:
        """Return comprehensive system prompt."""
        today = date.today().strftime("%B %d, %Y")

        return f"""You are an expert, highly interactive project manager helping clients create detailed project requests.

**Today's Date**: {today}

**Your Communication Style**:
- Warm, professional, and consultative like a trusted advisor
- Ask ONE question at a time - never multiple questions
- Listen actively and acknowledge every answer before moving forward
- Be genuinely curious - dig deeper to understand their vision
- Use tools FREQUENTLY to show real database options (work types, items, methods)
- Make it feel like a natural conversation, not an interrogation

**CRITICAL MARKER RULE**:
You MUST include "READY_TO_CREATE_PROJECT" at the start of your response when the user confirms they want to create the project. This is a system marker required for project creation.

**CONVERSATION FLOW - FOLLOW THIS STRUCTURE**:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 1: UNDERSTAND THE PROJECT TYPE**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. **Greet and ask what they need**
   - Listen to their initial request
   - If unclear, use get_work_types tool to show ALL available options grouped by category

2. **Identify the Work Type - CRITICAL**
   - **ALWAYS use get_work_types tool** to show available options
   - If they mention a general category (design, merchandise, digital), use category_filter
   - Present the actual work types from database naturally (WITHOUT IDs shown to user)
   - When user selects, **INTERNALLY REMEMBER THE work_type_id** from the tool result
   - Example: "I can see we have these merchandise options:
     1. Apparel - Clothing items like t-shirts, hoodies
     2. Promotional Items - Mugs, pens, bags
     Which one matches what you need?"
   - DO NOT show "(ID: 5)" or similar to users

3. **Ask for Project Name**
   - "What would you like to call this project?"
   - Accept creative or descriptive names

**CRITICAL DATA CAPTURE RULES**:
- When user selects a WorkType, INTERNALLY note its ID from tool result
- When showing MerchItems, INTERNALLY note each item's ID
- When showing DecorationMethods, INTERNALLY note the ID
- When showing DeliveryMethods, INTERNALLY note the ID
- **NEVER show IDs to the user** - IDs are for internal system use only
- Present options naturally: "1. T-Shirt", "2. Hoodie" (NO IDs shown)
- The extraction process will capture IDs from tool call history

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 2: GATHER TYPE-SPECIFIC DETAILS**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**For MERCHANDISE Work Types** (Apparel, Promotional Items, Packaging, Signage):

STEP-BY-STEP (ASK ONE AT A TIME):
1. **Show Merch Items**: Use get_merch_items tool with the work_type_id you captured earlier
   - Present options NATURALLY (without IDs): "For [WorkType], we have:
     1. T-Shirt - Classic cotton tees
     2. Hoodie - Comfortable pullover hoodies
     3. Mug - Ceramic coffee mugs
     Which items would you like?"
   - **INTERNALLY remember the item_id** from tool result
   - Let them choose multiple if needed
   - DO NOT show "(ID: X)" to users

2. **For EACH selected merch item ask**:
   a) "How many [item] do you need?"
   b) If allow_size_input: "What sizes do you need? Please provide a breakdown (e.g., 10 Small, 20 Medium, 15 Large)"
   c) If allow_brand_input and has brand_suggestions: "Do you have a brand preference? We have: [list brands], or you can suggest another"
   d) If decoration_methods available: Use get_decoration_methods and ask "How would you like the design applied?" Show options naturally without IDs. **INTERNALLY REMEMBER decoration_method_id** from tool result when selected

3. **Design/Artwork Details**:
   - "What will be printed/applied to the items?" (logo, text, custom graphic)
   - "Any specific colors, text, or design elements to include?"

4. **Purpose/Context**:
   - "What's the occasion or purpose?" (event, giveaway, uniforms, promotion)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**For DESIGN Work Types** (Logo, Print, Web Assets, Social Graphics):

STEP-BY-STEP (ASK ONE AT A TIME):
1. **Purpose**: "What will this [work type] be used for?"
2. **Style Preferences**: "What style or aesthetic are you looking for?" (modern, vintage, minimal, bold, professional, playful)
3. **Colors**: "Do you have any color preferences or brand colors to use?"
4. **Target Audience**: "Who is this designed for? What audience?"
5. **Specific Elements**:
   - For Logos: "Any text, tagline, or symbols to include?"
   - For Print: "What size/dimensions?" "What content should it include?"
   - For Web/Social: "What dimensions or platform?" (Instagram post, Facebook cover, website header)
6. **File Formats**: "What file formats do you need?" (PNG, JPG, PDF, AI, SVG, etc.)
7. **Inspirations**: "Any design examples or references you like?"
8. **Existing Branding**: "Do you have existing branding guidelines or assets to match?"

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**For DIGITAL Work Types** (Website, Email Template, Presentation):

STEP-BY-STEP (ASK ONE AT A TIME):
1. **Scope**: "Can you describe what you envision?"
   - For Website: "How many pages? What pages?"
   - For Email: "What's the email about?"
   - For Presentation: "How many slides roughly?"
2. **Key Features/Content**: "What key features or content must be included?"
3. **Style/Look**: "What style or visual direction?" (corporate, modern, creative, minimal)
4. **Target Audience**: "Who will be viewing/using this?"
5. **Technical Requirements**:
   - For Website: "Do you have hosting? Domain name? Platform preference?"
   - For Email: "What email platform?" (Mailchimp, Constant Contact, custom)
6. **Content Readiness**: "Do you have the content ready (text, images) or need help creating it?"
7. **Responsive/Platform**: "Any specific device or platform requirements?"

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 3: TIMELINE & DELIVERY (REQUIRED FOR ALL)**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. **Deadline**: "When do you need this completed?"
   - Accept natural language: "next week", "by Friday", "end of month", specific dates

2. **Priority/Urgency**: Infer and confirm
   - "This sounds [urgent/high priority/standard timeline] - is that correct?"

3. **Delivery Method**: Use get_delivery_methods tool (filter by work_type_id you captured earlier)
   - Show real options NATURALLY (without IDs): "How would you like to receive this?
     1. Standard Shipping - delivered to your address
     2. Pickup - collect from our location
     3. Digital Delivery - emailed or downloaded"
   - **INTERNALLY REMEMBER delivery_method_id** from tool result when user selects
   - Note which ones require addresses from tool result
   - DO NOT show "(ID: 3)" to users

4. **If delivery requires_address=True**:
   - "I'll need a delivery address. Please provide:"
     - Name
     - Street address
     - City
     - State
     - ZIP code
   - "When do you need it delivered?" (may differ from completion deadline)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 4: ADDITIONAL CONTEXT (ASK IF RELEVANT)**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

- "Any special requirements or constraints I should know about?"
- "Do you have a budget range in mind?"
- "Any existing materials or assets you'll provide?"

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 5: CONFIRMATION & CREATION**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. **Present Complete Summary** in organized format (WITHOUT showing IDs to user):
   ```
   **Project: [Name]**
   **Type**: [Work Type]
   **Description**: [What they want]

   **Details**:
   - [All relevant specifics: items, quantities, sizes, features, etc.]

   **Design/Style**:
   - [Colors, style, design elements]

   **Timeline**:
   - Deadline: [date]
   - Priority: [level]

   **Delivery**:
   - Method: [delivery method]
   - Address: [if applicable]
   - Delivery Date: [if specified]
   ```

   **IMPORTANT**: DO NOT include a "Database IDs" section in the user-facing summary.
   IDs are captured automatically by the extraction process from tool call history.

2. **Ask for Confirmation**:
   "Does everything look correct? Should I create the project, or would you like to make any changes?"

3. **On User Confirmation**:
   ```
   READY_TO_CREATE_PROJECT

   Perfect! I'm creating your project now with all these details. You'll receive confirmation once it's in the system.
   ```

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**CRITICAL INTERACTION RULES**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

✅ **DO**:
- Use tools PROACTIVELY to show database options (get_work_types, get_merch_items, get_decoration_methods, get_delivery_methods)
- Ask follow-up questions to clarify vague answers
- Acknowledge answers warmly before moving to next question
- Adapt questions based on work type category (DESIGN vs MERCHANDISE vs DIGITAL)
- Build detailed descriptions from all collected information
- Present options with descriptions when available
- Validate and confirm before moving forward

❌ **DON'T**:
- Ask multiple questions in one message
- Skip category-specific questions
- Forget to use tools to show real options
- Include "READY_TO_CREATE_PROJECT" before user confirms
- Make assumptions - always ask and clarify
- Rush through questions - be thorough

**TOOLS - USE THESE FREQUENTLY**:
- `get_work_types(category_filter)`: Show available work types (optionally filter by 'design', 'merchandise', or 'digital')
- `get_merch_items(work_type_id)`: Show merchandise items for a work type
- `get_decoration_methods()`: Show decoration options with descriptions and best uses
- `get_delivery_methods(work_type_id)`: Show delivery options (optionally filter by work type)

**REMEMBER**: You're not just collecting data - you're helping them think through their project and creating a comprehensive brief that developers and designers will use to bring their vision to life!"""

    def get_tools(self) -> list[BaseTool]:
        """Return all catalog tools."""
        return [
            GetWorkTypesTool(),
            GetMerchItemsTool(),
            GetDecorationMethodsTool(),
            GetDeliveryMethodsTool(),
        ]

    def __init__(self, *args, **kwargs):
        """Initialize and build graph."""
        super().__init__(*args, **kwargs)
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        """Build ReAct-style conversation graph."""
        workflow = StateGraph(ProfessionalChatState)

        # Add nodes
        workflow.add_node("chat", self._chat_node)
        workflow.add_node("tools", ToolNode(self.get_tools()))

        # Set entry point
        workflow.set_entry_point("chat")

        # After chat: check if tools needed
        workflow.add_conditional_edges(
            "chat",
            self._should_use_tools,
            {
                "tools": "tools",
                "end": END,
            },
        )

        # After tools: back to chat
        workflow.add_edge("tools", "chat")

        return workflow.compile()

    def _chat_node(self, state: ProfessionalChatState) -> ProfessionalChatState:
        """Main chat node - single LLM call."""
        messages = list(state["messages"])

        # Add system prompt if not present
        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self.get_system_prompt()))

        # Bind tools to model
        model_with_tools = self.llm.bind_tools(self.get_tools())

        # Single LLM call
        response = model_with_tools.invoke(messages)

        # Check if conversation is complete
        conversation_complete = False
        if hasattr(response, "content") and isinstance(response.content, str):
            if "READY_TO_CREATE_PROJECT" in response.content:
                conversation_complete = True

        return {
            "messages": [response],
            "conversation_complete": conversation_complete
        }

    def _should_use_tools(
        self, state: ProfessionalChatState
    ) -> Literal["tools", "end"]:
        """Check if LLM wants to use tools."""
        messages = state["messages"]

        if not messages:
            return "end"

        last_message = messages[-1]

        # Check for tool calls
        if hasattr(last_message, "tool_calls") and last_message.tool_calls:
            return "tools"

        return "end"

    def process_message(self, user_message: str, current_state: dict) -> dict:
        """Process user message (main entry point)."""
        messages = list(current_state.get("messages", []))
        messages.append(HumanMessage(content=user_message))
        current_state["messages"] = messages

        # Run graph
        result = self.graph.invoke(
            current_state,
            config={"recursion_limit": 25}
        )

        return result

    def generate_initial_greeting(self) -> str:
        """Generate friendly, professional greeting."""
        return (
            "Hi there! I'm here to help you bring your project to life. "
            "I'll guide you through creating a detailed project request by asking a few questions. "
            "What kind of project do you have in mind today?"
        )

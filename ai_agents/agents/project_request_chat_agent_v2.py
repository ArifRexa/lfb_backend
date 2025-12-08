"""
Project Request Chat Agent (Updated for LangGraph v1.x)

This agent uses the latest LangGraph v1.x best practices:
- Uses MessagesState pattern with add_messages reducer
- Proper streaming with stream_mode="messages"
- Auto-streaming support from model.invoke()
- Simplified graph structure with better conditional logic
- Proper recursion limit handling

Updated: December 2025
"""

from typing import Literal, Sequence
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, AIMessage
from langchain.tools import BaseTool
from langgraph.graph import StateGraph, END, START, MessagesState
from langgraph.prebuilt import ToolNode
from typing_extensions import TypedDict

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetWorkTypesTool,
    GetMerchItemsTool,
    GetDecorationMethodsTool,
    GetDeliveryMethodsTool,
)
from ai_agents.prompts.project_request_chat_prompt import (
    get_system_prompt,
    get_brief_generation_prompt,
)
from ai_agents.schemas.extraction import ProjectInfoExtraction


# Extended state that includes both messages and custom fields
class ProjectChatState(MessagesState):
    """
    Extended state for project request chatbot.

    Inherits `messages` field with add_messages reducer from MessagesState.
    Adds custom fields for tracking project information extraction.
    """
    # User information
    user_id: int | None
    user_name: str | None

    # Extracted project information
    project_name: str | None
    project_description: str | None
    work_type_id: int | None
    work_type_name: str | None
    priority: int | None
    desired_due_date: str | None

    # Delivery information
    delivery_method_id: int | None
    delivery_method_name: str | None
    ship_to_name: str | None
    ship_to_address: str | None
    ship_to_city: str | None
    ship_to_state: str | None
    ship_to_zip: str | None

    # Merchandise items
    merch_items: list[dict] | None

    # Generated brief and tracking
    comprehensive_brief: str | None
    missing_fields: list[str] | None
    ready_to_create: bool
    project_created: bool
    project_id: int | None
    project_code: str | None

    # File attachments
    attachment_asset_ids: list[int] | None


class ProjectRequestChatAgent(BaseAgent):
    """
    Conversational AI agent for project request creation.

    Uses LangGraph v1.x with modern best practices:
    - MessagesState for proper message handling
    - Auto-streaming support via model.invoke()
    - Simplified conditional routing
    - Proper recursion tracking
    """

    agent_name = "project_request_chat_agent_v2"
    default_model = "gpt-4o"
    default_temperature = 0.7
    default_max_tokens = 4000

    def __init__(self, *args, **kwargs):
        """Initialize agent and build graph."""
        super().__init__(*args, **kwargs)
        self.graph = self._build_graph()

    def get_system_prompt(self) -> str:
        """Return the system prompt."""
        return get_system_prompt()

    def get_tools(self) -> list[BaseTool]:
        """Return tools for querying catalog data."""
        return [
            GetWorkTypesTool(),
            GetMerchItemsTool(),
            GetDecorationMethodsTool(),
            GetDeliveryMethodsTool(),
        ]

    def _build_graph(self) -> StateGraph:
        """
        Build the LangGraph state machine with modern patterns.

        Graph flow:
        START → chat → (tools OR extract) → chat OR generate_brief → END

        The graph automatically handles:
        - Message history with add_messages reducer
        - Token streaming when using graph.astream()
        - Tool calling and execution
        - Information extraction and validation
        """
        workflow = StateGraph(ProjectChatState)

        # Add nodes
        workflow.add_node("chat", self._chat_node)
        workflow.add_node("tools", ToolNode(self.get_tools()))
        workflow.add_node("extract_and_validate", self._extract_and_validate_node)
        workflow.add_node("generate_brief", self._generate_brief_node)

        # Define flow
        workflow.set_entry_point("chat")

        # After chat: route to tools, extract_and_validate, or brief generation
        workflow.add_conditional_edges(
            "chat",
            self._route_after_chat,
            {
                "tools": "tools",
                "extract": "extract_and_validate",
                "generate_brief": "generate_brief",
                "end": END,
            },
        )

        # After tools: go back to chat
        workflow.add_edge("tools", "chat")

        # After extract_and_validate: either continue chatting or generate brief
        workflow.add_conditional_edges(
            "extract_and_validate",
            self._route_after_extract,
            {
                "chat": "chat",
                "generate_brief": "generate_brief",
                "end": END,
            },
        )

        # After generating brief: end
        workflow.add_edge("generate_brief", END)

        return workflow.compile()

    def _chat_node(self, state: ProjectChatState) -> ProjectChatState:
        """
        Main chat node using LangGraph v1.x patterns.

        Key features:
        - System prompt automatically added to messages
        - model.invoke() auto-streams when graph uses stream_mode="messages"
        - Tools bound to model for automatic tool calling
        """
        messages = list(state["messages"])

        # Ensure system prompt is first
        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self.get_system_prompt()))

        # Bind tools to model
        model_with_tools = self.llm.bind_tools(self.get_tools())

        # Invoke model - auto-streams when using stream_mode="messages"
        response = model_with_tools.invoke(messages)

        return {"messages": [response]}

    def _extract_and_validate_node(self, state: ProjectChatState) -> ProjectChatState:
        """
        Extract structured information from conversation and validate completeness.

        Uses LLM with structured output (Pydantic) to extract project details.
        """
        messages = state["messages"]

        # Skip if no conversation yet
        if not messages:
            return {}

        # Create extraction prompt
        extraction_prompt = """
        Analyze the conversation and extract all project information mentioned.

        Extract:
        - Project name/title
        - Type of work (design, merchandise, digital)
        - What they want created
        - Priority and timeline
        - Delivery preferences
        - Merchandise items with details (if applicable)
        - Style preferences, target audience, special requirements

        Only extract information actually mentioned. Leave fields empty if not discussed.
        """

        # Use structured output
        llm_with_structure = self.llm.with_structured_output(ProjectInfoExtraction)

        extraction_messages = [
            SystemMessage(content=extraction_prompt),
            HumanMessage(content=self._format_conversation(messages))
        ]

        try:
            extracted: ProjectInfoExtraction = llm_with_structure.invoke(extraction_messages)

            # Update state with extracted info
            updates = {}

            if extracted.project_name:
                updates["project_name"] = extracted.project_name
            if extracted.work_type_name:
                updates["work_type_name"] = extracted.work_type_name
                work_type_id = self._resolve_work_type_id(extracted.work_type_name)
                if work_type_id:
                    updates["work_type_id"] = work_type_id
            if extracted.project_description:
                updates["project_description"] = extracted.project_description
            if extracted.desired_due_date:
                updates["desired_due_date"] = extracted.desired_due_date
            if extracted.priority_mentioned:
                priority = self._resolve_priority(extracted.priority_mentioned)
                if priority:
                    updates["priority"] = priority
            if extracted.delivery_method_name:
                updates["delivery_method_name"] = extracted.delivery_method_name
                delivery_id = self._resolve_delivery_method_id(extracted.delivery_method_name)
                if delivery_id:
                    updates["delivery_method_id"] = delivery_id

            # Shipping address
            if extracted.ship_to_name:
                updates["ship_to_name"] = extracted.ship_to_name
            if extracted.ship_to_address:
                updates["ship_to_address"] = extracted.ship_to_address
            if extracted.ship_to_city:
                updates["ship_to_city"] = extracted.ship_to_city
            if extracted.ship_to_state:
                updates["ship_to_state"] = extracted.ship_to_state
            if extracted.ship_to_zip:
                updates["ship_to_zip"] = extracted.ship_to_zip

            # Merchandise items
            if extracted.merch_items:
                merch_items_list = []
                for item in extracted.merch_items:
                    merch_item_dict = {}
                    if item.merch_item_name:
                        merch_item_dict["merch_item_name"] = item.merch_item_name
                        merch_id = self._resolve_merch_item_id(item.merch_item_name)
                        if merch_id:
                            merch_item_dict["merch_item_id"] = merch_id
                    if item.quantity:
                        merch_item_dict["quantity"] = item.quantity
                    if item.sizes:
                        merch_item_dict["sizes"] = item.sizes
                    if item.brand:
                        merch_item_dict["brand"] = item.brand
                    if item.decoration_method_name:
                        merch_item_dict["decoration_method_name"] = item.decoration_method_name
                        decoration_id = self._resolve_decoration_method_id(item.decoration_method_name)
                        if decoration_id:
                            merch_item_dict["decoration_method_id"] = decoration_id

                    if merch_item_dict:
                        merch_items_list.append(merch_item_dict)

                if merch_items_list:
                    updates["merch_items"] = merch_items_list

            # Check what's missing
            missing = self._check_missing_fields(state, updates)
            updates["missing_fields"] = missing

            # If we have missing info, add guidance for next question
            if missing:
                missing_descriptions = self._get_missing_descriptions(missing)
                guidance = SystemMessage(content=f"""
You still need: {', '.join(missing_descriptions)}.

Ask about the FIRST missing item naturally.
Only ONE question at a time.
                """.strip())
                updates["messages"] = [guidance]

            return updates

        except Exception as e:
            print(f"Extraction error: {e}")
            return {}

    def _generate_brief_node(self, state: ProjectChatState) -> ProjectChatState:
        """
        Generate comprehensive project brief.

        This creates the detailed 400+ word brief that the team will use.
        """
        brief_prompt = get_brief_generation_prompt(dict(state))

        response = self.llm.invoke([HumanMessage(content=brief_prompt)])
        brief = response.content if hasattr(response, "content") else str(response)

        return {
            "comprehensive_brief": brief,
            "ready_to_create": True,
        }

    def _route_after_chat(
        self, state: ProjectChatState
    ) -> Literal["tools", "extract", "generate_brief", "end"]:
        """
        Route after chat node based on the AI's response.

        Routing logic:
        - If AI made tool calls → "tools"
        - If project already created → "end"
        - If brief already exists → "end"
        - Otherwise → "extract" to extract info
        """
        messages = state["messages"]

        if not messages:
            return "end"

        last_message = messages[-1]

        # Check for tool calls
        if hasattr(last_message, "tool_calls") and last_message.tool_calls:
            return "tools"

        # Check if already done
        if state.get("project_created"):
            return "end"

        if state.get("comprehensive_brief") and not state.get("ready_to_create"):
            return "end"

        # Extract information from conversation
        return "extract"

    def _route_after_extract(
        self, state: ProjectChatState
    ) -> Literal["chat", "generate_brief", "end"]:
        """
        Route after extraction based on completeness.

        Routing logic:
        - If project created → "end"
        - If have everything and no brief yet → "generate_brief"
        - If missing info → "chat" to ask more questions
        - Otherwise → "end"
        """
        if state.get("project_created"):
            return "end"

        missing = state.get("missing_fields", [])

        # If nothing missing and no brief yet, generate it
        if not missing and not state.get("comprehensive_brief"):
            return "generate_brief"

        # If missing info, go back to chat
        if missing:
            return "chat"

        return "end"

    def _check_missing_fields(self, state: ProjectChatState, updates: dict) -> list[str]:
        """Check which required fields are still missing."""
        missing = []

        # Merge state with updates for checking
        current = {**state, **updates}

        if not current.get("project_name"):
            missing.append("project_name")
        if not current.get("work_type_id"):
            missing.append("work_type")
        if not current.get("project_description"):
            missing.append("description")
        if not current.get("desired_due_date"):
            missing.append("due_date")

        # Check merchandise-specific fields
        work_type_category = self._get_work_type_category(current.get("work_type_id"))
        if work_type_category == "merchandise":
            if not current.get("merch_items"):
                missing.append("merchandise_items")
            if not current.get("delivery_method_id"):
                missing.append("delivery_method")

        return missing

    def _get_missing_descriptions(self, missing: list[str]) -> list[str]:
        """Convert missing field names to human-readable descriptions."""
        descriptions_map = {
            "project_name": "project name/title",
            "work_type": "type of work (design, merchandise, digital)",
            "description": "what they want created",
            "due_date": "when they need it by",
            "merchandise_items": "what merchandise items they want",
            "delivery_method": "how they want delivery",
        }
        return [descriptions_map.get(field, field) for field in missing]

    def _format_conversation(self, messages: Sequence[BaseMessage]) -> str:
        """Format messages for extraction analysis."""
        formatted = []
        for msg in messages:
            if isinstance(msg, SystemMessage):
                continue
            elif isinstance(msg, HumanMessage):
                formatted.append(f"User: {msg.content}")
            elif isinstance(msg, AIMessage):
                if isinstance(msg.content, str):
                    formatted.append(f"Assistant: {msg.content}")

        return "\n\n".join(formatted)

    # Helper methods for ID resolution

    def _get_work_type_category(self, work_type_id: int) -> str:
        """Get work type category from ID."""
        if not work_type_id:
            return ""

        try:
            from project.models import WorkType
            work_type = WorkType.objects.get(id=work_type_id)
            return work_type.category
        except:
            return ""

    def _resolve_work_type_id(self, work_type_name: str) -> int:
        """Resolve work type name to ID."""
        try:
            from project.models import WorkType

            work_type = WorkType.objects.filter(
                name__iexact=work_type_name, is_active=True
            ).first()

            if not work_type:
                work_type = WorkType.objects.filter(
                    name__icontains=work_type_name, is_active=True
                ).first()

            return work_type.id if work_type else None
        except:
            return None

    def _resolve_priority(self, priority_text: str) -> int:
        """Convert priority text to number."""
        priority_lower = priority_text.lower()

        if any(word in priority_lower for word in ["urgent", "asap", "rush", "emergency"]):
            return 1
        elif any(word in priority_lower for word in ["high", "important", "soon"]):
            return 2
        elif any(word in priority_lower for word in ["low", "whenever", "no rush"]):
            return 4
        else:
            return 3

    def _resolve_delivery_method_id(self, delivery_method_name: str) -> int:
        """Resolve delivery method name to ID."""
        try:
            from project.models import DeliveryMethod

            delivery_method = DeliveryMethod.objects.filter(
                name__iexact=delivery_method_name, is_active=True
            ).first()

            if not delivery_method:
                delivery_method = DeliveryMethod.objects.filter(
                    name__icontains=delivery_method_name, is_active=True
                ).first()

            return delivery_method.id if delivery_method else None
        except:
            return None

    def _resolve_merch_item_id(self, merch_item_name: str) -> int:
        """Resolve merchandise item name to ID."""
        try:
            from project.models import MerchItem

            merch_item = MerchItem.objects.filter(
                name__iexact=merch_item_name, is_active=True
            ).first()

            if not merch_item:
                merch_item = MerchItem.objects.filter(
                    name__icontains=merch_item_name, is_active=True
                ).first()

            return merch_item.id if merch_item else None
        except:
            return None

    def _resolve_decoration_method_id(self, decoration_method_name: str) -> int:
        """Resolve decoration method name to ID."""
        try:
            from project.models import DecorationMethod

            decoration_method = DecorationMethod.objects.filter(
                name__iexact=decoration_method_name, is_active=True
            ).first()

            if not decoration_method:
                decoration_method = DecorationMethod.objects.filter(
                    name__icontains=decoration_method_name, is_active=True
                ).first()

            return decoration_method.id if decoration_method else None
        except:
            return None

    # Public API

    def process_message(self, user_message: str, current_state: dict) -> dict:
        """
        Process a user message (main entry point).

        Args:
            user_message: Message from user
            current_state: Current conversation state

        Returns:
            Updated state dict
        """
        # Add user message
        messages = list(current_state.get("messages", []))
        messages.append(HumanMessage(content=user_message))
        current_state["messages"] = messages

        # Run graph with higher recursion limit
        result = self.graph.invoke(
            current_state,
            config={"recursion_limit": 50}
        )

        return result

    def generate_initial_greeting(self) -> str:
        """Generate initial greeting message."""
        return (
            "Welcome! I'm here to help you create a project request. "
            "What kind of project are you looking to work on today?"
        )

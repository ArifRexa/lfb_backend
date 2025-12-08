"""
Project Request Chat Agent

This agent manages multi-turn conversations with clients to gather project requirements
and create comprehensive project requests with detailed briefs.

Uses LangGraph for state management and conversation flow control.
"""

from typing import List, Literal
from langchain_core.tools import BaseTool
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import StateGraph, END
from langgraph.prebuilt import ToolNode

from ai_agents.agents.base import BaseAgent
from ai_agents.state import ConversationState
from ai_agents.tools import (
    GetWorkTypesTool,
    GetMerchItemsTool,
    GetDecorationMethodsTool,
    GetDeliveryMethodsTool,
)
from ai_agents.prompts.project_request_chat_prompt import (
    get_system_prompt,
    get_question_generation_prompt,
    get_brief_generation_prompt,
)
from ai_agents.schemas.extraction import ProjectInfoExtraction


class ProjectRequestChatAgent(BaseAgent):
    """
    AI agent for conversational project request creation.

    This agent:
    - Has natural conversations with clients
    - Gathers all required project information
    - Generates comprehensive project briefs
    - Maintains conversation state across multiple turns
    - Uses LangGraph for state machine management
    """

    agent_name = "project_request_chat_agent"
    default_model = "gpt-4o"
    default_temperature = 0.7  # Higher temperature for more natural conversation
    default_max_tokens = 4000

    def __init__(self, *args, **kwargs):
        """Initialize the agent and build the LangGraph workflow."""
        super().__init__(*args, **kwargs)
        self.graph = self._build_graph()

    def get_system_prompt(self) -> str:
        """Return the main system prompt defining the chatbot's personality."""
        return get_system_prompt()

    def get_tools(self) -> List[BaseTool]:
        """
        Return the tools available to this agent.

        These tools allow the agent to query catalog data to show clients
        available options.
        """
        return [
            GetWorkTypesTool(),
            GetMerchItemsTool(),
            GetDecorationMethodsTool(),
            GetDeliveryMethodsTool(),
        ]

    def _build_graph(self) -> StateGraph:
        """
        Build the LangGraph state machine for conversation flow.

        The graph has these nodes:
        1. chat - Main conversation node with LLM
        2. tools - Tool execution node
        3. extract_info - Extract structured info from conversation
        4. check_completeness - Check if we have all required info
        5. generate_brief - Generate comprehensive project brief

        Returns:
            Compiled StateGraph
        """
        # Create the graph
        workflow = StateGraph(ConversationState)

        # Add nodes
        workflow.add_node("chat", self._chat_node)
        workflow.add_node("tools", ToolNode(self.get_tools()))
        workflow.add_node("extract_info", self._extract_info_node)
        workflow.add_node("check_completeness", self._check_completeness_node)
        workflow.add_node("generate_brief", self._generate_brief_node)

        # Define edges
        workflow.set_entry_point("chat")

        # After chat, check if agent wants to use tools or continue
        workflow.add_conditional_edges(
            "chat",
            self._should_use_tools,
            {
                "tools": "tools",
                "continue": "extract_info",
            },
        )

        # After tools, go back to chat
        workflow.add_edge("tools", "chat")

        # After extracting info, check if complete
        workflow.add_edge("extract_info", "check_completeness")

        # After checking completeness, decide next step
        workflow.add_conditional_edges(
            "check_completeness",
            self._route_after_completeness_check,
            {
                "ask_more": "chat",
                "generate_brief": "generate_brief",
                "end": END,
            },
        )

        # After generating brief, end
        workflow.add_edge("generate_brief", END)

        # Compile and return
        return workflow.compile()

    def _chat_node(self, state: ConversationState) -> ConversationState:
        """
        Main chat node - generates AI response to user message.

        Args:
            state: Current conversation state

        Returns:
            Updated state with AI response
        """
        # Get messages from state
        messages = state.get("messages", [])

        # If no messages yet, this is the initial greeting
        if not messages:
            return state

        # Ensure system prompt is at the beginning
        has_system = any(
            (isinstance(m, dict) and m.get("role") == "system") or
            (hasattr(m, "type") and m.type == "system")
            for m in messages
        )

        if not has_system:
            messages.insert(0, SystemMessage(content=self.get_system_prompt()))

        # Create LLM with tools
        llm = self.llm.bind_tools(self.get_tools())

        # Invoke LLM with current messages
        response = llm.invoke(messages)

        # Add AI response to messages
        messages.append(response)

        return {**state, "messages": messages}

    def _should_use_tools(
        self, state: ConversationState
    ) -> Literal["tools", "continue"]:
        """
        Determine if the agent wants to use tools.

        Args:
            state: Current conversation state

        Returns:
            "tools" if agent called tools, "continue" otherwise
        """
        messages = state.get("messages", [])
        if not messages:
            return "continue"

        last_message = messages[-1]

        # Check if last message has tool calls
        if hasattr(last_message, "tool_calls") and last_message.tool_calls:
            return "tools"

        return "continue"

    def _extract_info_node(self, state: ConversationState) -> ConversationState:
        """
        Extract structured information from the conversation.

        Uses LLM with structured output to analyze conversation and populate state fields.

        Args:
            state: Current conversation state

        Returns:
            Updated state with extracted information
        """
        messages = state.get("messages", [])

        # Skip if no conversation yet
        if not messages:
            return state

        # Create extraction prompt
        extraction_prompt = """
        Analyze the conversation and extract all project information mentioned so far.

        Extract:
        - Project name or title if mentioned
        - Type of work (design, merchandise, digital)
        - What they want created
        - Priority and timeline
        - Delivery preferences
        - Merchandise items with details (if applicable)
        - Style preferences, target audience, special requirements

        Only extract information that was actually mentioned. Leave fields empty if not discussed.
        Mark your confidence level and note any critical missing information.
        """

        # Use structured output with Pydantic model
        llm_with_structure = self.llm.with_structured_output(ProjectInfoExtraction)

        # Create extraction messages
        extraction_messages = [
            SystemMessage(content=extraction_prompt),
            HumanMessage(content=f"Conversation to analyze:\n\n{self._format_messages_for_extraction(messages)}")
        ]

        try:
            # Extract structured information
            extracted: ProjectInfoExtraction = llm_with_structure.invoke(extraction_messages)

            # Update state with extracted information
            updates = {}

            if extracted.project_name:
                updates["project_name"] = extracted.project_name

            if extracted.work_type_name:
                updates["work_type_name"] = extracted.work_type_name
                # Try to resolve work_type_id
                work_type_id = self._resolve_work_type_id(extracted.work_type_name)
                if work_type_id:
                    updates["work_type_id"] = work_type_id

            if extracted.project_description:
                updates["project_description"] = extracted.project_description

            if extracted.desired_due_date:
                updates["desired_due_date"] = extracted.desired_due_date

            if extracted.priority_mentioned:
                # Convert priority mention to number
                priority = self._resolve_priority(extracted.priority_mentioned)
                if priority:
                    updates["priority"] = priority

            if extracted.delivery_method_name:
                updates["delivery_method_name"] = extracted.delivery_method_name
                # Try to resolve delivery_method_id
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
                        # Try to resolve merch_item_id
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
                        # Try to resolve decoration_method_id
                        decoration_id = self._resolve_decoration_method_id(item.decoration_method_name)
                        if decoration_id:
                            merch_item_dict["decoration_method_id"] = decoration_id

                    if merch_item_dict:
                        merch_items_list.append(merch_item_dict)

                if merch_items_list:
                    updates["merch_items"] = merch_items_list

            # Update missing fields list
            if extracted.missing_critical_info:
                updates["missing_fields"] = extracted.missing_critical_info

            return {**state, **updates}

        except Exception as e:
            # If extraction fails, continue without updates
            print(f"Extraction error: {e}")
            return state

    def _check_completeness_node(self, state: ConversationState) -> ConversationState:
        """
        Check if we have all required information.

        Args:
            state: Current conversation state

        Returns:
            Updated state with missing_fields list
        """
        missing = []
        missing_descriptions = []

        # Check required fields
        if not state.get("project_name"):
            missing.append("project_name")
            missing_descriptions.append("project name/title")
        if not state.get("work_type_id"):
            missing.append("work_type")
            missing_descriptions.append("type of work (design, merchandise, digital, etc.)")
        if not state.get("project_description"):
            missing.append("description")
            missing_descriptions.append("what they want created")
        if not state.get("desired_due_date"):
            missing.append("due_date")
            missing_descriptions.append("when they need it by")

        # Check merchandise-specific fields if applicable
        work_type_category = self._get_work_type_category(state.get("work_type_id"))
        if work_type_category == "merchandise":
            if not state.get("merch_items"):
                missing.append("merchandise_items")
                missing_descriptions.append("what merchandise items they want (t-shirts, mugs, etc.)")
            if not state.get("delivery_method_id"):
                missing.append("delivery_method")
                missing_descriptions.append("how they want delivery")

        # If there are missing fields, add a system message to guide the next question
        if missing:
            messages = state.get("messages", [])
            guidance = SystemMessage(content=f"""
You are missing the following information: {', '.join(missing_descriptions)}.

Ask the user about the FIRST missing item in a natural, conversational way.
Only ask about ONE thing at a time to keep the conversation flowing naturally.
            """.strip())
            messages.append(guidance)
            state = {**state, "messages": messages}

        return {**state, "missing_fields": missing}

    def _route_after_completeness_check(
        self, state: ConversationState
    ) -> Literal["ask_more", "generate_brief", "end"]:
        """
        Determine next step after checking completeness.

        Args:
            state: Current conversation state

        Returns:
            "ask_more" if we need more info
            "generate_brief" if we have everything and should generate brief
            "end" if brief already generated and project created
        """
        # If project already created, we're done
        if state.get("project_created"):
            return "end"

        # If brief already generated but not created, end (waiting for user confirmation)
        if state.get("comprehensive_brief") and not state.get("ready_to_create"):
            return "end"

        # If we have missing fields, ask for more
        if state.get("missing_fields"):
            return "ask_more"

        # If we have everything but no brief yet, generate it
        if not state.get("comprehensive_brief"):
            return "generate_brief"

        return "end"

    def _generate_brief_node(self, state: ConversationState) -> ConversationState:
        """
        Generate comprehensive project brief from gathered information.

        This is the MOST IMPORTANT node - creates the detailed brief that
        allows the team to understand the full project.

        Args:
            state: Current conversation state with all gathered info

        Returns:
            Updated state with comprehensive_brief
        """
        # Get brief generation prompt
        brief_prompt = get_brief_generation_prompt(state)

        # Use LLM to generate brief
        response = self.llm.invoke([{"role": "user", "content": brief_prompt}])

        # Extract brief from response
        brief = response.content if hasattr(response, "content") else str(response)

        # Update state
        return {
            **state,
            "comprehensive_brief": brief,
            "ready_to_create": True,
        }

    def _get_work_type_category(self, work_type_id: int) -> str:
        """
        Get work type category from ID.

        Args:
            work_type_id: Work type ID

        Returns:
            Category string ('design', 'merchandise', 'digital') or empty string
        """
        if not work_type_id:
            return ""

        try:
            from project.models import WorkType

            work_type = WorkType.objects.get(id=work_type_id)
            return work_type.category
        except:
            return ""

    # Helper methods for information extraction and resolution

    def _format_messages_for_extraction(self, messages: list) -> str:
        """
        Format messages for extraction analysis.

        Args:
            messages: List of conversation messages

        Returns:
            Formatted string for LLM analysis
        """
        formatted = []
        for msg in messages:
            if isinstance(msg, dict):
                role = msg.get("role", "unknown")
                content = msg.get("content", "")
            elif hasattr(msg, "type"):
                role = msg.type
                content = msg.content if hasattr(msg, "content") else str(msg)
            else:
                continue

            # Skip system messages
            if role in ["system", "SystemMessage"]:
                continue

            # Format user and assistant messages
            if role in ["user", "human", "HumanMessage"]:
                formatted.append(f"User: {content}")
            elif role in ["assistant", "ai", "AIMessage"]:
                formatted.append(f"Assistant: {content}")

        return "\n\n".join(formatted)

    def _resolve_work_type_id(self, work_type_name: str) -> int:
        """
        Resolve work type name to ID.

        Args:
            work_type_name: Work type name mentioned by user

        Returns:
            Work type ID or None
        """
        try:
            from project.models import WorkType

            # Try exact match first
            work_type = WorkType.objects.filter(
                name__iexact=work_type_name, is_active=True
            ).first()

            # Try contains match
            if not work_type:
                work_type = WorkType.objects.filter(
                    name__icontains=work_type_name, is_active=True
                ).first()

            return work_type.id if work_type else None
        except:
            return None

    def _resolve_priority(self, priority_text: str) -> int:
        """
        Convert priority mention to priority number.

        Args:
            priority_text: Priority mentioned (urgent, ASAP, high, etc.)

        Returns:
            Priority number 1-4
        """
        priority_lower = priority_text.lower()

        if any(
            word in priority_lower for word in ["urgent", "asap", "rush", "emergency"]
        ):
            return 1
        elif any(word in priority_lower for word in ["high", "important", "soon"]):
            return 2
        elif any(word in priority_lower for word in ["low", "whenever", "no rush"]):
            return 4
        else:
            return 3  # Medium is default

    def _resolve_delivery_method_id(self, delivery_method_name: str) -> int:
        """
        Resolve delivery method name to ID.

        Args:
            delivery_method_name: Delivery method name mentioned

        Returns:
            Delivery method ID or None
        """
        try:
            from project.models import DeliveryMethod

            # Try exact match
            delivery_method = DeliveryMethod.objects.filter(
                name__iexact=delivery_method_name, is_active=True
            ).first()

            # Try contains match
            if not delivery_method:
                delivery_method = DeliveryMethod.objects.filter(
                    name__icontains=delivery_method_name, is_active=True
                ).first()

            return delivery_method.id if delivery_method else None
        except:
            return None

    def _resolve_merch_item_id(self, merch_item_name: str) -> int:
        """
        Resolve merchandise item name to ID.

        Args:
            merch_item_name: Merch item name mentioned

        Returns:
            Merch item ID or None
        """
        try:
            from project.models import MerchItem

            # Try exact match
            merch_item = MerchItem.objects.filter(
                name__iexact=merch_item_name, is_active=True
            ).first()

            # Try contains match
            if not merch_item:
                merch_item = MerchItem.objects.filter(
                    name__icontains=merch_item_name, is_active=True
                ).first()

            return merch_item.id if merch_item else None
        except:
            return None

    def _resolve_decoration_method_id(self, decoration_method_name: str) -> int:
        """
        Resolve decoration method name to ID.

        Args:
            decoration_method_name: Decoration method name mentioned

        Returns:
            Decoration method ID or None
        """
        try:
            from project.models import DecorationMethod

            # Try exact match
            decoration_method = DecorationMethod.objects.filter(
                name__iexact=decoration_method_name, is_active=True
            ).first()

            # Try contains match
            if not decoration_method:
                decoration_method = DecorationMethod.objects.filter(
                    name__icontains=decoration_method_name, is_active=True
                ).first()

            return decoration_method.id if decoration_method else None
        except:
            return None

    # Public methods for external use

    def process_message(
        self, user_message: str, current_state: ConversationState
    ) -> ConversationState:
        """
        Process a user message and update conversation state.

        This is the main entry point for processing messages from the WebSocket consumer.

        Args:
            user_message: The message from the user
            current_state: Current conversation state

        Returns:
            Updated conversation state
        """
        # Add user message to state
        messages = current_state.get("messages", [])
        messages.append({"role": "user", "content": user_message})
        current_state["messages"] = messages

        # Run the graph with higher recursion limit
        # Default is 25, we allow up to 50 for longer conversations
        result = self.graph.invoke(
            current_state,
            config={"recursion_limit": 50}
        )

        return result

    def generate_initial_greeting(self) -> str:
        """
        Generate the initial greeting message.

        Returns:
            Welcome message string
        """
        return (
            "Hello! I'm here to help you create a project request. "
            "I'll guide you through the process with a few questions to make sure "
            "we capture all the details your project needs. "
            "What kind of project are you looking to work on today?"
        )


# Standalone function for easy access
def create_project_request_chat(
    user_message: str, state: ConversationState
) -> ConversationState:
    """
    Standalone function to process a chat message.

    Args:
        user_message: Message from user
        state: Current conversation state

    Returns:
        Updated state
    """
    agent = ProjectRequestChatAgent()
    return agent.process_message(user_message, state)

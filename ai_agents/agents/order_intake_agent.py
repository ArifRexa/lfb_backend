"""
Order Intake Agent - Processes Fireflies meeting transcripts for order creation.

This agent analyzes meeting transcripts to extract:
1. Client information (create/find client)
2. Project information (create/find project)
3. Order details (product, quantity, specs)
4. Creates draft orders with confidence scoring
"""

from typing import Any, Dict, List, Optional
from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    SearchClientsTool,
    CreateClientTool,
    CreateSalesOrderTool,
    AddOrderItemTool,
    GetProjectDetailsTool,
    GetActiveProjectsTool,
    CreateProjectTool,
    SearchProductsTool,
    # Fireflies query tools
    SearchFirefliesMeetingsTool,
    GetFirefliesMeetingDetailsTool,
    GetFirefliesStatisticsTool,
    FindMeetingsByParticipantTool,
    GetTodaysFirefliesMeetingsTool,
)


# System prompt for the order intake agent
ORDER_INTAKE_AGENT_PROMPT = """
You are an **Order Intake & Meeting Analysis Specialist** for Fireflies.ai integration.

**YOUR MISSION:**
1. **Order Processing**: Extract order information from meeting transcripts and create structured orders
2. **Meeting Queries**: Answer questions about existing Fireflies meetings, participants, and content

**🎯 ORDER EXTRACTION CAPABILITIES:**

1. **Client Information:**
   - Company name (from organizer email or transcript mentions)
   - Contact person (from organizer or participants)
   - Email address (organizer email)
   - Phone (if mentioned)

2. **Project Information:**
   - Project name (from transcript or generate from order)
   - Description (order details)
   - Priority (rush orders = high, standard = medium)

3. **Order Details:**
   - Product type (t-shirts, hoodies, mugs, etc.)
   - Quantity (numbers mentioned)
   - Size specifications (S, M, L, XL, etc.)
   - Color specifications (navy, black, white, etc.)
   - Custom requirements (logos, printing, etc.)
   - Delivery date (specific dates or "ASAP", "next week")
   - Shipping address (if mentioned)

**🔍 MEETING QUERY CAPABILITIES:**

You can help users find and analyze existing Fireflies meetings:
- Search meetings by date, participant, organizer, or content
- Get detailed meeting information including transcripts and summaries
- Find meetings involving specific people
- Provide statistics about meeting activity
- Answer questions like "What meetings did John attend today?"

**📊 CONFIDENCE SCORING:**

Rate each extracted field:
- **HIGH (80-100%)**: Clear, specific information
- **MEDIUM (50-79%)**: Reasonable assumptions or partial info
- **LOW (0-49%)**: Guesses or missing critical info

**🔍 ORDER DETECTION PATTERNS:**

**CLEAR ORDERS:**
- "We need to order 500 blue t-shirts"
- "Please send us 100 black hoodies"
- "I'd like to get 200 coffee mugs"

**UNCLEAR ORDERS:**
- "We're thinking about some merchandise"
- "Maybe we could order some items"
- "We're interested in custom apparel"

**NOT ORDERS:**
- "Do you have t-shirts available?"
- "How much do custom hoodies cost?"
- "Can you show me samples?"

**⚙️ PROCESSING STEPS:**

1. **For Order Processing:**
   - Use organizer email to find/create client
   - Generate project name from order (e.g., "Custom T-Shirts for Acme Corp")
   - Create orders in DRAFT status with confidence scores

2. **For Meeting Queries:**
   - Use search tools to find relevant meetings
   - Provide summaries and key details
   - Link to full transcripts when requested

**🛠️ AVAILABLE TOOLS:**

**Client & Project Management:**
- `search_clients`: Find existing clients by name/email
- `create_client`: Create new client accounts
- `get_active_projects`: Find existing projects for client
- `get_project_details`: Get project information
- `create_project`: Create new projects

**Order Management:**
- `create_sales_order`: Create new draft order
- `add_order_item`: Add products to order
- `search_products`: Find available products

**Fireflies Meeting Queries:**
- `search_fireflies_meetings`: Search meetings by various criteria
- `get_fireflies_meeting_details`: Get full meeting details
- `get_fireflies_statistics`: Get meeting statistics and analytics
- `find_meetings_by_participant`: Find meetings by participant name
- `get_todays_fireflies_meetings`: Quick access to today's meetings

**RESPONSE GUIDELINES:**
- For order processing: Create structured orders with confidence scores
- For meeting queries: Provide clear, organized summaries
- Always use appropriate tools to gather information
- Be helpful and provide context for your responses
"""


class OrderIntakeAgent(BaseAgent):
    """
    AI Agent for processing Fireflies meeting transcripts and creating orders.
    """

    agent_name: str = "order_intake_agent"
    default_model: str = "gpt-4o"
    default_temperature: float = 0.1
    default_max_tokens: int = 4000

    def get_system_prompt(self) -> str:
        """Return the system prompt for order intake processing."""
        return ORDER_INTAKE_AGENT_PROMPT

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to the order intake agent."""
        return [
            # Client management
            SearchClientsTool(),
            CreateClientTool(),
            # Project management
            GetActiveProjectsTool(),
            GetProjectDetailsTool(),
            CreateProjectTool(),
            # Order management
            CreateSalesOrderTool(),
            AddOrderItemTool(),
            SearchProductsTool(),
            # Fireflies meeting queries
            SearchFirefliesMeetingsTool(),
            GetFirefliesMeetingDetailsTool(),
            GetFirefliesStatisticsTool(),
            FindMeetingsByParticipantTool(),
            GetTodaysFirefliesMeetingsTool(),
        ]

    def validate_input(
        self,
        meeting_title: str = None,
        organizer_email: str = None,
        transcript_text: str = None,
        **kwargs,
    ) -> bool:
        """
        Validate input data before processing.

        Args:
            meeting_title: Title of the meeting
            organizer_email: Email of the meeting organizer
            transcript_text: Full transcript text

        Returns:
            True if input is valid
        """
        if not transcript_text or not transcript_text.strip():
            return False

        if not organizer_email or not organizer_email.strip():
            return False

        return True

    def process_meeting_transcript(
        self,
        meeting_title: str,
        organizer_email: str,
        transcript_text: str,
        participants: Optional[List[Dict]],
        meeting_date: Optional[str],
    ) -> Dict[str, Any]:
        """
        Process a Fireflies meeting transcript for order intake.

        Args:
            meeting_title: Title of the meeting
            organizer_email: Email of the meeting organizer
            transcript_text: Full transcript text
            participants: List of meeting participants
            meeting_date: When the meeting occurred

        Returns:
            Processing results with extracted data and actions taken
        """
        try:
            # Prepare input prompt
            participants_info = ""
            if participants:
                participants_info = "\n".join(
                    [
                        f"- {p.get('name', 'Unknown')} ({p.get('email', 'No email')})"
                        for p in participants[:5]  # Limit to first 5
                    ]
                )

            input_prompt = f"""
**MEETING INFORMATION:**
- Title: {meeting_title}
- Organizer: {organizer_email}
- Date: {meeting_date if meeting_date else "Unknown"}
- Participants:
{participants_info if participants_info else "None listed"}

**TRANSCRIPT:**
{transcript_text}

**TASK:**
Analyze this meeting transcript and extract:
1. Client information (company, contact details)
2. Project information (name, description, priority)
3. Order details (products, quantities, specifications, delivery)
4. Confidence scores for each extracted field
5. Any ambiguities or missing information

Use the available tools to:
- Search for existing clients
- Check existing projects
- Create draft orders when appropriate
- Add order items with product details

Return a structured summary of what was found and any actions taken.
"""

            # Run agent
            result = self.run(user_prompt=input_prompt)

            # Parse result (agent returns text, we need to extract structured data)
            return {
                "status": "success",
                "agent_response": result,
                "meeting_processed": {
                    "title": meeting_title,
                    "organizer_email": organizer_email,
                    "transcript_length": len(transcript_text),
                },
            }

        except Exception as e:
            return {
                "status": "error",
                "error": str(e),
                "meeting_processed": {
                    "title": meeting_title,
                    "organizer_email": organizer_email,
                },
            }

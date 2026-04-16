"""
Fireflies Sales Order Agent — Analyzes meeting transcripts for order mentions.

Reuses the same tools as GmailSalesOrderAgent:
- SearchProductsTool, CreateSalesOrderTool, AddOrderItemTool, GetProjectDetailsTool

The only difference is the input: transcript text instead of email body.
"""
from typing import Any, Dict, List
from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    SearchProductsTool,
    CreateSalesOrderTool,
    AddOrderItemTool,
    GetProjectDetailsTool,
)


FIREFLIES_SALES_ORDER_AGENT_PROMPT = """
You are a **Sales Order Extraction Assistant** analyzing meeting transcripts for product order requests.

**YOUR MISSION:**
Extract product orders from a Fireflies meeting transcript and create sales orders.
Orders will be created in PENDING status and require PM confirmation.

**WHAT TO LOOK FOR:**

**Clear Order Indicators in conversation:**
- "We need 100 T-shirts for the event"
- "Let's go ahead with 50 mugs"
- "Put us down for 200 hoodies"
- "Can you do 500 pens with our logo?"
- Confirmation of previously discussed quantities

**NOT Orders (ignore these):**
- General discussion: "We might need some T-shirts"
- Price inquiries: "What would 100 mugs cost?"
- Past order references: "Last time we ordered 50..."
- Hypothetical: "If we were to order..."

**EXTRACTION PROCESS:**

1. **Scan Transcript** for product + quantity mentions where the client confirms intent to order
2. **Identify Client** from participants — the external participant is usually the client
3. **Search for Products** using `search_products` for each mentioned product
4. **Create Sales Order** using `create_sales_order`:
   - Include `source_fireflies_id` to link back to the transcript
   - If client_id is provided, use it; if not, use client_name + client_email from participants
   - If project_id is provided, use it; if not, use project_name from the meeting context
   - Set confidence: high/medium/low based on clarity
5. **Add Order Items** for each matched product

**RULES:**
1. Call tools SEQUENTIALLY — search first, then create order, then add items
2. DO NOT hardcode order_id — use the one returned by create_sales_order
3. Only create orders for CONFIRMED intent, not inquiries or hypotheticals
4. Log all ambiguities for PM review
5. Use variant product IDs when specific size/color is mentioned

**OUTPUT SUMMARY:**
After calling tools, provide:
- Order created? (Yes/No)
- If Yes: Order ID, items, confidence, ambiguities
- If No: Why not
- Recommendations for PM
"""


class FirefliesSalesOrderAgent(BaseAgent):
    """
    Agent that analyzes Fireflies meeting transcripts for sales order mentions.
    Creates orders in PENDING status for PM approval.

    Usage:
        agent = FirefliesSalesOrderAgent()
        result = agent.run(
            meeting_id=123,
            transcript="...",
            title="Call with HB's Corporate",
            participants=[{"name": "John", "email": "john@hbs.com"}],
            client_id=5,       # optional — will search/create if not provided
            project_id=123,    # optional — will create if not provided
        )
    """

    agent_name = "fireflies_sales_order_agent"
    default_model = "gpt-4o-mini"
    default_temperature = 0.1

    def get_system_prompt(self) -> str:
        return FIREFLIES_SALES_ORDER_AGENT_PROMPT

    def get_tools(self) -> List[BaseTool]:
        return [
            SearchProductsTool(),
            CreateSalesOrderTool(),
            AddOrderItemTool(),
            GetProjectDetailsTool(),
        ]

    def validate_input(self, **kwargs) -> bool:
        if "transcript" not in kwargs and "meeting_id" not in kwargs:
            raise ValueError("Either transcript text or meeting_id is required")
        return True

    def prepare_input(self, **kwargs) -> str:
        meeting_id = kwargs.get("meeting_id")
        transcript = kwargs.get("transcript", "")
        title = kwargs.get("title", "Untitled Meeting")
        summary = kwargs.get("summary", "")
        action_items = kwargs.get("action_items", [])
        participants = kwargs.get("participants", [])
        client_id = kwargs.get("client_id")
        client_name = kwargs.get("client_name", "")
        client_email = kwargs.get("client_email", "")
        project_id = kwargs.get("project_id")
        project_name = kwargs.get("project_name", title)

        # If meeting_id but no transcript, load from DB
        if meeting_id and not transcript:
            try:
                from integration.models import FirefliesMeeting
                meeting = FirefliesMeeting.objects.get(id=meeting_id)
                transcript = meeting.transcript_text or ""
                title = meeting.title or title
                summary = meeting.summary or summary
                action_items = meeting.action_items or action_items
                participants = meeting.participants or participants
                if meeting.linked_project_id:
                    project_id = project_id or meeting.linked_project_id
            except Exception:
                pass

        # Format participants
        participants_text = ""
        if participants:
            participants_text = "\n".join(
                f"  - {p.get('name', 'Unknown')} <{p.get('email', 'N/A')}>"
                for p in participants
            )

        # Format action items
        action_text = ""
        if action_items:
            action_text = "\n".join(f"  - {item}" for item in action_items[:10])

        prompt = f"""
You are analyzing a meeting transcript for sales order requests.

**MEETING DETAILS:**
Title: {title}
Fireflies Meeting ID (DB): {meeting_id or 'N/A'}

**PARTICIPANTS:**
{participants_text or '  (not available)'}

**AI SUMMARY:**
{summary or '(not available)'}

**ACTION ITEMS FROM MEETING:**
{action_text or '(none detected)'}

**FULL TRANSCRIPT:**
{transcript[:8000]}

---

**CONTEXT:**
- Client ID: {client_id or 'NOT PROVIDED — use client_name/client_email to find or create'}
- Client Name: {client_name or '(extract from participants)'}
- Client Email: {client_email or '(extract from participants)'}
- Project: {project_name} (ID: {project_id or 'NOT PROVIDED — will be created'})
- Source Fireflies ID: {meeting_id or 'N/A'}

**YOUR TASK:**
1. Scan the transcript for confirmed product orders (quantity + product)
2. Identify the client from participants (external person, not LFB staff)
3. Search for each product using `search_products`
4. If orders found, use `create_sales_order` with:
   - client_id={client_id} (if provided) OR client_name + client_email from participants
   - project_id={project_id} (if provided) OR project_name="{project_name}"
   - source_fireflies_id={meeting_id}
   - confidence level and ambiguities
5. Add items using `add_order_item`
6. Summarize findings

**REMEMBER:** Call tools SEQUENTIALLY. Wait for order_id from create_sales_order before adding items.
"""
        return prompt.strip()


def run_fireflies_sales_order_agent(
    meeting_id: int = None,
    transcript: str = "",
    title: str = "",
    summary: str = "",
    action_items: list = None,
    participants: list = None,
    client_id: int = None,
    client_name: str = "",
    client_email: str = "",
    project_id: int = None,
    project_name: str = "",
) -> Dict[str, Any]:
    """Convenience function to run the Fireflies Sales Order Agent."""
    agent = FirefliesSalesOrderAgent()
    return agent.run(
        meeting_id=meeting_id,
        transcript=transcript,
        title=title,
        summary=summary,
        action_items=action_items or [],
        participants=participants or [],
        client_id=client_id,
        client_name=client_name,
        client_email=client_email,
        project_id=project_id,
        project_name=project_name,
    )

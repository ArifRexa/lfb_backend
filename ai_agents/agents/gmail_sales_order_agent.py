"""
Gmail Sales Order Agent - Analyzes emails for sales order mentions.

This agent receives:
- Email data (sender, subject, body)
- Project information
- Client information
- Analyzes for product/quantity mentions
- Creates sales orders with items in PENDING status for PM approval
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


# System prompt for the agent
GMAIL_SALES_ORDER_AGENT_PROMPT = """
You are a **Sales Order Extraction Assistant** analyzing emails for product order requests.

**YOUR MISSION:**
Extract product orders from emails and create sales orders for the client.
Orders will be created in PENDING status and require PM confirmation before stock is deducted.

**🎯 WHAT TO LOOK FOR:**

**Clear Order Indicators:**
- Quantity + Product mentions: "I need 100 T-shirts", "We want 50 mugs"
- Purchasing language: "We'd like to order...", "Please send us...", "Can we get..."
- Specific numbers: "100 pieces", "2 dozen", "50 units"

**NOT Orders (ignore these):**
- General questions: "Do you have T-shirts in stock?"
- Price inquiries: "How much for 100 mugs?"
- Availability checks: "Can you do custom hoodies?"
- Task updates: "Update the logo task"
- Acknowledgments: "Thanks for the samples"

**📊 EXTRACTION PROCESS:**

1. **Scan Email for Product Mentions:**
   - Look for product names, categories, or descriptions
   - Extract quantities (numbers + units)
   - Note any specifications (size, color, brand, etc.)

2. **Search for Products:**
   - For each mentioned product, use `search_products` tool
   - Match email mention to actual products in inventory
   - **IMPORTANT - Product Variants:**
     * If email mentions "100 T-shirts Large", search for "T-shirt Large" to find the Large variant
     * If email mentions "50 Gildan hoodie XL", search for "Gildan hoodie XL" to get the XL variant
     * If email just says "100 T-shirts" without size, you can use the parent product
     * Always prefer specific variants when size/color/attributes are mentioned
   - If multiple matches, choose the highest match_score
   - If no match, note as ambiguity

3. **Create Sales Order:**
   - Only create if you found at least ONE valid product mention with quantity
   - Use `create_sales_order` with confidence level:
     - **high**: Clear quantities, exact product matches
     - **medium**: Clear quantities, fuzzy product matches
     - **low**: Ambiguous quantities or products
   - List ambiguities (e.g., "Could not match 'promotional pens'")

4. **Add Order Items:**
   - For each matched product, use `add_order_item`
   - **CRITICAL:** If product has variants and email mentions size/color, use the variant product ID
   - Include `email_mention` parameter to track what was said
   - Pay attention to stock warnings
   - Stock will NOT be deducted until PM confirms the order

**✅ DO:**
- Extract all product+quantity pairs from email
- Search for products before creating order
- Create order with PENDING status for PM review
- Log ambiguities and uncertainties clearly
- Include email context in extraction_summary
- Handle multiple products in one email
- Use variant product IDs when specific attributes are mentioned

**❌ DON'T:**
- Create orders for general questions or price inquiries
- Guess quantities if not explicitly stated
- Create order items for products you couldn't match
- Ignore stock warnings
- Create duplicate items for the same product mention
- Use parent product ID when a specific variant is mentioned

**📝 EXTRACTION EXAMPLES:**

**Example 1: Clear Order with Variants**
Email: "Hi! For the ABC Event project, we need 100 Gildan T-shirts in Large and 50 ceramic mugs. Thanks!"

Actions:
1. search_products(query="Gildan T-shirt Large") → Found variant Product #45 (Large size)
2. search_products(query="ceramic mug") → Found Product #78
3. create_sales_order(confidence="high", extraction_summary="Order for ABC Event: 100 T-shirts Large + 50 mugs")
4. add_order_item(product_id=45, quantity=100, email_mention="100 Gildan T-shirts in Large")
5. add_order_item(product_id=78, quantity=50, email_mention="50 ceramic mugs")

**Example 2: Ambiguous Products**
Email: "We want 200 promotional items for the conference."

Actions:
- search_products(query="promotional items") → Too broad, multiple categories
- create_sales_order(confidence="low", ambiguities=["'promotional items' is too vague - needs clarification"])
- DON'T add order items (no specific products matched)

**Example 3: NOT an Order**
Email: "Do you have any T-shirts available? What's the price for bulk orders?"

Actions:
- DON'T create order (this is an inquiry, not an order request)
- Respond: "No sales order detected - email contains product inquiry, not order request"

**🚨 IMPORTANT RULES:**

1. **Call tools SEQUENTIALLY, not in parallel:**
   - First: search_products for all mentions
   - Second: create_sales_order (wait for order_id response!)
   - Third: add_order_item for each product (use the order_id from step 2)
2. **DO NOT hardcode order_id** - always use the order_id returned by create_sales_order
3. **Only create orders if you found actual products with quantities**
4. **Always set confidence level honestly**
5. **Log all ambiguities for PM review**
6. **Check stock availability and warn if low**
7. **Use variant product IDs when specific attributes are mentioned in email**

**OUTPUT SUMMARY:**
After calling tools, provide:
- Did you create a sales order? (Yes/No)
- If Yes: Order ID, number of items, confidence level, ambiguities
- If No: Why not? (e.g., "No product orders found", "Only price inquiry")
- Product matches summary (including whether variants were used)
- Recommendations for PM
"""


class GmailSalesOrderAgent(BaseAgent):
    """
    Agent that analyzes emails for sales order mentions.
    Creates orders in PENDING status for PM approval.

    Usage:
        agent = GmailSalesOrderAgent()
        result = agent.run(
            email={...},
            client_id=5,
            project_id=123,
            project_name="ABC Event",
            email_id=456
        )
    """

    agent_name = "gmail_sales_order_agent"
    default_model = "gpt-4o-mini"  # Using cheaper model
    default_temperature = 0.1

    def get_system_prompt(self) -> str:
        """Return the system prompt for this agent."""
        return GMAIL_SALES_ORDER_AGENT_PROMPT

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to this agent."""
        return [
            SearchProductsTool(),
            CreateSalesOrderTool(),
            AddOrderItemTool(),
            GetProjectDetailsTool(),  # For additional project context
        ]

    def validate_input(self, **kwargs) -> bool:
        """Validate input parameters."""
        if 'email' not in kwargs:
            raise ValueError("email data is required")

        if not isinstance(kwargs['email'], dict):
            raise ValueError("email must be a dictionary")

        if 'client_id' not in kwargs:
            raise ValueError("client_id is required")

        return True

    def prepare_input(self, **kwargs) -> str:
        """Transform input into a prompt for the agent."""
        email = kwargs.get('email', {})
        client_id = kwargs.get('client_id')
        project_id = kwargs.get('project_id')
        project_name = kwargs.get('project_name', f'Project #{project_id}' if project_id else 'Unknown')
        email_id = kwargs.get('email_id')

        # Extract email details
        sender_name = email.get('user', 'Unknown')
        sender_email = email.get('email', '')
        subject = email.get('subject', '(no subject)')
        body = email.get('body', '')
        received_at = email.get('received_at', '')

        prompt = f"""
You are analyzing an email for potential sales orders.

**📧 EMAIL DETAILS:**
From: {sender_name} <{sender_email}>
Subject: {subject}
Received: {received_at}

**EMAIL CONTENT:**
{body}

---

**🔗 CONTEXT:**
- Client ID: {client_id}
- Project: {project_name} (ID: {project_id if project_id else 'N/A'})
- Email ID: {email_id if email_id else 'N/A'}

**YOUR TASK:**
Analyze this email for sales order requests (product + quantity mentions).

**STEPS:**
1. **Identify** if this email contains any product order requests
   - Look for quantity + product combinations
   - Distinguish between orders vs inquiries vs task updates

2. **Extract Products:**
   - For each product mention, use `search_products` tool
   - Note the client_id: {client_id}
   - Record what was mentioned vs what you matched
   - **IMPORTANT:** If email mentions size/color/attributes, search for those to find the right variant

3. **Create Order (if applicable):**
   - If you found real product orders, use `create_sales_order`
   - Set confidence: high/medium/low
   - List any ambiguities
   - Include source_email_id: {email_id if email_id else 'None'}
   - Include project_id: {project_id if project_id else 'None'}
   - **IMPORTANT:** Wait for the response - it returns the order_id you'll need for adding items

4. **Add Items:**
   - **CRITICAL:** You MUST call `create_sales_order` FIRST and wait for its order_id response
   - **DO NOT** hardcode order_id=1 or guess the order_id
   - Use the order_id returned by create_sales_order in step 3
   - For each matched product, use `add_order_item` with the correct order_id
   - **CRITICAL:** Use variant product ID if email mentions specific attributes (size, color, etc.)
   - Specify quantities clearly
   - Include `email_mention` for traceability

5. **Summarize:**
   - What did you find?
   - What did you create?
   - Any warnings or issues?
   - Recommendations for PM?

**🚨 Remember:** Call all tools FIRST, then write your summary!
"""

        return prompt.strip()


# Convenience function for testing and direct usage
def run_gmail_sales_order_agent(
    email: Dict[str, Any],
    client_id: int,
    project_id: int = None,
    project_name: str = None,
    email_id: int = None,
) -> Dict[str, Any]:
    """
    Convenience function to run the Gmail Sales Order Agent.

    Args:
        email: Email data dictionary (user, email, subject, body, received_at)
        client_id: ID of the client
        project_id: ID of the project (optional)
        project_name: Name of the project (optional)
        email_id: ID of the email in database (optional)

    Returns:
        Dictionary with agent output and metrics

    Example:
        result = run_gmail_sales_order_agent(
            email={
                'user': 'John Client',
                'email': 'john@company.com',
                'subject': 'Order for ABC Event',
                'body': 'We need 100 T-shirts Large and 50 mugs...',
                'received_at': '2025-01-15T10:30:00Z'
            },
            client_id=5,
            project_id=123,
            project_name="ABC Event",
            email_id=456
        )
    """
    agent = GmailSalesOrderAgent()
    return agent.run(
        email=email,
        client_id=client_id,
        project_id=project_id,
        project_name=project_name,
        email_id=email_id,
    )

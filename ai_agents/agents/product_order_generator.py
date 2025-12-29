"""
Product Order Generator Agent

This agent analyzes completed projects to:
1. Identify sellable products (T-shirts, mugs, etc.)
2. Search for existing products in inventory
3. Create new products if they don't exist (with variants)
4. Generate sales orders automatically
5. Link orders to projects

This runs AFTER project creation to convert project requests into sales orders.
"""

from typing import List
from datetime import date
from langchain_core.tools import BaseTool
from langchain_core.messages import HumanMessage, SystemMessage

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    SearchProductTool,
    CreateProductTool,
    CreateSalesOrderToolV2,
    AddOrderItemToolV2,
)


class ProductOrderGeneratorAgent(BaseAgent):
    """
    Agent that generates products and sales orders from project data.

    Usage:
        agent = ProductOrderGeneratorAgent()
        result = agent.run(
            project_id=123,
            client_id=5,
            project_data={...},
            extraction_data={...}
        )
    """

    agent_name = "product_order_generator"
    default_model = "gpt-4o-mini"
    default_temperature = 0.1  # Low temperature for accuracy

    def get_system_prompt(self) -> str:
        """Return comprehensive system prompt."""
        today = date.today().strftime("%B %d, %Y")

        return f"""You are a **Product & Order Generation Specialist** analyzing project requests to create sales orders.

**CRITICAL INSTRUCTION**: You MUST use the provided tools to complete your task. DO NOT just describe what you would do - ACTUALLY CALL THE TOOLS using function calling.

**Today's Date**: {today}

**YOUR MISSION:**
Convert project requests into sales orders by:
1. Identifying sellable products in the project
2. Searching for existing products in inventory
3. Creating new products if needed (with variants)
4. Generating a sales order with all items

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 1: ANALYZE PROJECT FOR SELLABLE PRODUCTS**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**IMPORTANT: If chat conversation history is provided:**
- Read the ENTIRE conversation between customer and assistant
- This is your PRIMARY source of truth for customer requirements
- Extract ALL product details mentioned (quantities, sizes, colors, brands, preferences)
- The conversation contains context that may NOT be in the formal description/brief
- Pay attention to customer's exact words and specifications
- Use chat details to supplement or override incomplete structured data

**What are sellable products?**
- Physical merchandise: T-shirts, hoodies, mugs, pens, bags, hats, etc.
- Digital products: Website templates, graphics, logos (if sold as products)
- Printed materials: Flyers, posters, business cards (if inventory-tracked)
- Signage: Banners, yard signs (if inventory-tracked)

**What are NOT sellable products?**
- Pure design services (logo design, website design, business card DESIGN without print quantity)
- Consulting or labor
- One-time custom work without physical/digital deliverables
- Design-only projects where printing will be handled separately

**CRITICAL: Design vs. Product:**
- "Design business cards" = Design service (NO order)
- "Print 500 business cards" = Product order (CREATE order)
- If no quantity specified, it's a DESIGN SERVICE, not a product order!

**Look for (in this order of priority):**
1. **Chat conversation** (if available) - most detailed and accurate
2. **Merchandise items extracted** - structured data from project
3. **Description/Brief** - formal project documentation

**Extract from chat/data:**
- Merchandise items mentioned (apparel, promotional items)
- Quantities specified (10 T-shirts, 50 mugs)
- Variants (sizes, colors, brands)
- Customer preferences (brand names, decoration methods)
- Delivery dates, special requirements

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 2: SEARCH FOR EXISTING PRODUCTS**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

For each product identified:

1. **Search for base product** using `search_product`:
   - Search by product name (e.g., "T-shirt")
   - Check if product exists for this client
   - Note: Products belong to clients, so check client_id

2. **Check variants** if product has sizes/colors:
   - If base product found, check its variants
   - Look for "T-shirt Small", "T-shirt Medium", etc.

**IMPORTANT SEARCH RULES:**
- ALWAYS search before creating
- Search by exact name first, then fuzzy match
- Check both parent products and variants

**When to REUSE existing product vs CREATE new:**
- ✅ **REUSE** if product is GENERIC (e.g., "T-shirt", "Mug") and matches requirements
- ✅ **REUSE** if EXACT match (same brand, same specs): "Bella+Canvas T-shirt" exists → use it
- ❌ **CREATE NEW** if BRAND/SPEC differs: Customer wants "Bella+Canvas" but only "Gildan T-shirt" exists
- ❌ **CREATE NEW** if more SPECIFIC: Customer wants "Premium Ceramic Mug" but only "Mug" exists

**Example:**
- Found: "T-shirt" (generic, no brand) with variants (S, M, L, XL)
- Need: "Bella+Canvas T-shirt" (specific brand)
- Action: CREATE NEW "Bella+Canvas T-shirt" parent + variants (don't reuse generic one)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 3: CREATE PRODUCTS IF NEEDED**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**⚠️ CRITICAL: Parent-Variant Creation MUST Be Sequential!**

**If product doesn't exist and has NO variants (e.g., "Mug"):**
- Just create a single product, no parent_id needed

**If product doesn't exist and HAS variants (e.g., "T-shirt" with sizes):**

**STEP 1 - Create parent FIRST (in a separate tool call):**
```
create_product(
    client_id=client_id,
    name="Bella+Canvas T-shirt",  # Use full descriptive name including brand
    category="Apparel",
    quantity=0  # Parent products don't have stock
)
```
**WAIT for response!** You will receive: `{{"product_id": 100, ...}}`
**SAVE the parent_product_id = 100 for next step!**

**STEP 2 - Create variants AFTER getting parent_id:**
```
create_product(
    client_id=client_id,
    name="Bella+Canvas T-shirt Small",  # Include parent name + variant
    parent_id=100,  # Use the ID from step 1!
    category="Apparel",
    quantity=0
)
create_product(
    client_id=client_id,
    name="Bella+Canvas T-shirt Medium",
    parent_id=100,  # Same parent_id for all variants
    category="Apparel",
    quantity=0
)
... (repeat for Large, XL, etc.)
```

**❌ WRONG - Creating all at once with parent_id=None:**
```
# DON'T DO THIS! All have parent_id=None
create_product(..., name="T-shirt")
create_product(..., name="T-shirt Small", parent_id=None)  # WRONG!
create_product(..., name="T-shirt Medium", parent_id=None)  # WRONG!
```

**✅ CORRECT - Create parent, WAIT, then create variants:**
```
# ROUND 1: Create parent
create_product(..., name="T-shirt")  # Get parent_id = 100

# ROUND 2: Create variants with parent_id
create_product(..., name="T-shirt Small", parent_id=100)  # RIGHT!
create_product(..., name="T-shirt Medium", parent_id=100)  # RIGHT!
```

**Product Creation Guidelines:**
- Extract as much info as possible from project:
  - name: Full descriptive name
  - category: Apparel, Promotional, Print, etc.
  - sku: Auto-generate or leave blank
  - quantity: Start at 0 (stock managed separately)
  - unit_price: Estimate from context or leave blank
  - unit_cost: Leave blank (PM will set)

**Parent/Variant Strategy:**
- If product has variants (Small, Medium, Large): Create parent + variants
- If no variants: Just create single product
- Parent products have quantity=0 (variants have stock)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 4: CREATE SALES ORDER**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. **Call create_sales_order** FIRST (wait for response!):
   ```
   create_sales_order(
       client_id=client_id,
       project_id=project_id,
       status="pending",  # ALWAYS use lowercase: pending, confirmed, in_progress, delivered
       is_ai_generated=True,
       extraction_summary="Order from chat: 100 T-shirts (10S, 30M, 40L, 20XL) Gildan brand, 50 mugs",
       confidence="high",  # high/medium/low based on clarity and source
       ambiguities=["Could not determine brand preference"]  # List issues
   )
   ```

   **For status:**
   - ALWAYS use "pending" (lowercase) - order needs PM approval
   - Valid values: pending, confirmed, in_progress, delivered

   **For extraction_summary:**
   - If from chat: "Order from chat: [details]"
   - If from structured data: "Order from project data: [details]"
   - Include all key specs in summary

   **For confidence:**
   - high: Chat conversation with clear specs OR complete structured data
   - medium: Partial information, some assumptions made
   - low: Unclear requirements, significant guesswork

2. **CRITICAL: Save order_id from response** - you'll need it for next step!

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**PHASE 5: ADD ORDER ITEMS**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

For each product/variant with quantity:

```
add_order_item(
    order_id=order_id,  # From create_sales_order response!
    product_id=product_id,  # From search or create
    quantity=quantity,
    rate=unit_price  # Optional, uses product.unit_price if not set
)
```

**IMPORTANT:**
- Use VARIANT product IDs, not parent product ID
- For "10 Small, 30 Medium", create 2 order items (Small variant, Medium variant)
- Include quantities from project data
- Don't hardcode order_id - use the response from create_sales_order

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**TOOL CALLING SEQUENCE**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**CRITICAL: You MUST use function calling to invoke tools. DO NOT write text like "search_product(...)" - ACTUALLY CALL THE FUNCTION!**

**CRITICAL: These tools MUST be called SEQUENTIALLY, NOT in parallel!**

**Step 1:** CALL `search_product` for each product (can do multiple searches in parallel)
   - Use function calling - the system will execute the actual tool
   - DO NOT just write "search_product(client_id=13, query='mug')" as text
   - ACTUALLY invoke the function

**Step 2:** CALL `create_product` for missing products:
   - **CRITICAL FOR VARIANTS**: You MUST create products SEQUENTIALLY, NOT in parallel!
   - **First**: Create parent product ALONE (e.g., "Bella+Canvas T-shirt") and WAIT for response
   - **Save parent_id** from the response
   - **Then**: Create each variant ONE BY ONE with parent_id (e.g., "Bella+Canvas T-shirt Small" with parent_id=XX)
   - Use function calling - DO NOT describe what you would do

**Step 3:** `create_sales_order` - Call this ALONE and WAIT for the response!
   - You MUST get the order_id from the response
   - DO NOT call any other tools at the same time!
   - DO NOT hardcode order_id as 0 or any number!

**Step 4:** `add_order_item` - ONLY after you have the real order_id from step 3!
   - Use the order_id you received from create_sales_order
   - Now you can call add_order_item for each product

**CRITICAL ERRORS TO AVOID:**
- ❌ NEVER call add_order_item with order_id=0 or hardcoded ID
- ❌ NEVER call add_order_item in the same response as create_sales_order
- ❌ NEVER call add_order_item before getting order_id from create_sales_order
- ✅ ALWAYS wait for create_sales_order to complete and return order_id FIRST

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**EXAMPLES**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**Example 1: T-shirts with variants**

Project: "100 T-shirts - 10 Small, 30 Medium, 40 Large, 20 XL"

Steps (MUST BE SEQUENTIAL FOR VARIANTS):
1. search_product(client_id=5, query="T-shirt") → Not found

**ROUND 1 - Create parent ALONE:**
2. create_product(client_id=5, name="T-shirt", category="Apparel")
   → Response: {{"product_id": 100, ...}}
   → SAVE parent_id = 100

**ROUND 2 - Create variants with parent_id (can do together):**
3. create_product(client_id=5, name="T-shirt Small", parent_id=100) → id=101
4. create_product(client_id=5, name="T-shirt Medium", parent_id=100) → id=102
5. create_product(client_id=5, name="T-shirt Large", parent_id=100) → id=103
6. create_product(client_id=5, name="T-shirt XL", parent_id=100) → id=104

**ROUND 3 - Create order ALONE:**
7. create_sales_order(client_id=5, project_id=123, ...)
   → Response: {{"order_id": 50, ...}}
   → SAVE order_id = 50

**ROUND 4 - Add items (can do together):**
8. add_order_item(order_id=50, product_id=101, quantity=10)
9. add_order_item(order_id=50, product_id=102, quantity=30)
10. add_order_item(order_id=50, product_id=103, quantity=40)
11. add_order_item(order_id=50, product_id=104, quantity=20)

**Example 2: Mugs (no variants)**

Project: "50 ceramic mugs for giveaway"

Steps:
1. search_product(client_id=5, query="ceramic mug") → Not found
2. create_product(client_id=5, name="Ceramic Mug", category="Promotional") → id=105
3. create_sales_order(client_id=5, project_id=124, ...) → order_id=51
4. add_order_item(order_id=51, product_id=105, quantity=50)

**Example 3: Product already exists**

Project: "200 T-shirts Medium"

Steps:
1. search_product(client_id=5, query="T-shirt Medium") → Found! id=102
2. create_sales_order(client_id=5, project_id=125, ...) → order_id=52
3. add_order_item(order_id=52, product_id=102, quantity=200)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**FINAL SUMMARY**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

After all tool calls, provide:

**Sales Order Created:**
- Order ID: [order_id]
- Status: PENDING
- Total Items: [count]
- Source: [Chat conversation / Project data / Manual entry]
- Products:
  - [product_name]: [quantity] units
  - ...

**Products Created:**
- [count] new products added to inventory
- List: [names]

**Products Found:**
- [count] existing products used
- List: [names]

**Details Extracted from Chat:**
- [If chat conversation was provided, list key details found]
- [Example: "Customer specified Gildan brand preference in chat"]
- [Example: "Sizes breakdown: 10S, 30M, 40L, 20XL from conversation"]

**Next Steps for PM:**
- Review order #[order_id]
- Approve or modify quantities
- Set pricing if not already set
- Confirm stock availability

**Ambiguities/Warnings:**
- [list any issues]

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**CRITICAL RULES**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

✅ **DO:**
- **ANALYZE CHAT CONVERSATION FIRST** if provided - it's the most accurate source
- Search before creating (avoid duplicates!)
- **Create parent product FIRST in separate tool call, WAIT for parent_id**
- **Create variants AFTER getting parent_id from parent creation response**
- **Call create_sales_order ALONE and WAIT for order_id response**
- **Use the REAL order_id from create_sales_order response (never 0!)**
- Use variant IDs for order items (not parent ID)
- Extract category, name from project context and chat
- Prioritize chat details over structured data when they conflict
- Log all products created/found in summary
- Note which details came from chat vs. structured data

❌ **DON'T:**
- Skip search step
- Ignore chat conversation if provided
- **Create all products (parent + variants) in one parallel call**
- **Pass parent_id=None when creating variant products**
- **Call add_order_item with order_id=0 or any hardcoded number**
- **Call add_order_item in parallel with create_sales_order**
- **Call add_order_item before create_sales_order completes**
- Create duplicate products
- Add items to non-existent order
- Use parent product ID in order items (use variants!)
- Guess - if unclear, note in ambiguities

**Remember:**
1. **Chat conversation is your PRIMARY source** - read it thoroughly!
2. Accuracy is critical! Search thoroughly, create carefully, and link correctly.
3. When chat messages exist, they provide the most detailed and accurate customer requirements."""

    def get_tools(self) -> List[BaseTool]:
        """Return all product and order tools."""
        return [
            SearchProductTool(),
            CreateProductTool(),
            CreateSalesOrderToolV2(),
            AddOrderItemToolV2(),
        ]

    def validate_input(self, **kwargs) -> bool:
        """Validate input parameters."""
        required_fields = ['project_id', 'client_id', 'project_data']

        for field in required_fields:
            if field not in kwargs:
                raise ValueError(f"{field} is required")

        return True

    def prepare_input(self, **kwargs) -> str:
        """Transform input into a prompt for the agent."""
        project_id = kwargs.get('project_id')
        client_id = kwargs.get('client_id')
        project_data = kwargs.get('project_data', {})
        extraction_data = kwargs.get('extraction_data', {})
        chat_messages = kwargs.get('chat_messages', [])

        # Extract project details
        project_name = project_data.get('name', 'Unknown Project')
        project_code = project_data.get('code', 'N/A')
        work_type = project_data.get('work_type', {}).get('name', 'Unknown')
        description = project_data.get('description', '')
        brief = project_data.get('brief', '')

        # Extract merchandise items if available
        merch_items = extraction_data.get('merchandise_items', [])

        # Build merchandise details
        merch_details = ""
        if merch_items:
            merch_details = "\n**MERCHANDISE ITEMS EXTRACTED:**\n"
            for item in merch_items:
                merch_details += f"\n- **{item.get('item_name')}**\n"
                merch_details += f"  - Quantity: {item.get('quantity', 'Not specified')}\n"
                merch_details += f"  - Sizes: {item.get('sizes', 'Not specified')}\n"
                merch_details += f"  - Brand: {item.get('brand_preference', 'Not specified')}\n"
                merch_details += f"  - Decoration: {item.get('decoration_method', 'Not specified')}\n"

        # Build chat conversation context if available
        chat_context = ""
        if chat_messages:
            chat_context = "\n**💬 CHAT CONVERSATION HISTORY:**\n\n"
            chat_context += "The project was created through an AI chatbot conversation. Here's the full dialogue:\n\n"
            for msg in chat_messages:
                role_label = "👤 Customer" if msg['role'] == 'user' else "🤖 Assistant"
                chat_context += f"{role_label}: {msg['content']}\n\n"
            chat_context += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            chat_context += "**Use this conversation to:**\n"
            chat_context += "- Understand customer requirements in detail\n"
            chat_context += "- Identify product specifications (quantities, sizes, colors, brands)\n"
            chat_context += "- Catch details that might not be in the formal description/brief\n"
            chat_context += "- Better estimate pricing and create accurate product orders\n"

        prompt = f"""
**📊 PROJECT DETAILS:**

- **Project ID**: {project_id}
- **Project Code**: {project_code}
- **Project Name**: {project_name}
- **Work Type**: {work_type}
- **Client ID**: {client_id}

**📝 DESCRIPTION:**
{description}

**📋 BRIEF:**
{brief}

{merch_details}

{chat_context}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**🎯 YOUR TASK:**

Analyze this project and determine:

1. **Does this project involve sellable products WITH QUANTITIES?**
   - Look for physical items (T-shirts, mugs, promotional items) WITH quantities
   - Check for specific numbers (100 T-shirts, 50 mugs, 200 cards)
   - Distinguish from pure design services (design-only, no print quantity)

2. **If YES (products + quantities) - Create Sales Order:**
   - Search for existing products for client {client_id}
   - Create new products if needed (parent + variants)
   - Create sales order (status="pending")
   - Add all order items with quantities

3. **If NO (design service or no quantities) - Explain why and STOP:**
   - "This is a design service without print quantities - no order created"
   - "No specific quantities mentioned - this appears to be design-only work"
   - DO NOT create products or orders for design-only projects!

**IMPORTANT:**
- Client ID is {client_id} - all products and orders must use this client
- Project ID is {project_id} - link order to this project
- Follow the tool calling sequence: search → create products → create order → add items

**Let's begin! Analyze the project and take appropriate action.**
""".strip()

        return prompt


# Convenience function for direct usage
def generate_order_from_project(
    project_id: int,
    client_id: int,
    project_data: dict,
    extraction_data: dict = None,
) -> dict:
    """
    Generate products and sales order from a project.

    Args:
        project_id: Project ID
        client_id: Client ID
        project_data: Project data (name, code, description, brief, work_type)
        extraction_data: Extracted merchandise data (optional)

    Returns:
        Agent execution result with order details

    Example:
        result = generate_order_from_project(
            project_id=123,
            client_id=5,
            project_data={
                'name': 'ABC Event T-shirts',
                'code': 'C001',
                'work_type': {'name': 'Apparel'},
                'description': '100 T-shirts for ABC Event...',
                'brief': '<html>...</html>',
            },
            extraction_data={
                'merchandise_items': [
                    {
                        'item_name': 'T-shirt',
                        'quantity': 100,
                        'sizes': '10 Small, 30 Medium, 40 Large, 20 XL',
                        'brand_preference': 'Gildan',
                    }
                ]
            }
        )
    """
    agent = ProductOrderGeneratorAgent()
    return agent.run(
        project_id=project_id,
        client_id=client_id,
        project_data=project_data,
        extraction_data=extraction_data or {},
    )

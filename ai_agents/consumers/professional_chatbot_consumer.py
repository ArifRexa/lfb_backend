"""
Professional Chatbot Consumer

WebSocket consumer for comprehensive project request chatbot.
Handles ALL project types with complete information extraction and HTML brief generation.
"""

import json
import traceback
from datetime import date, datetime, timedelta
from typing import Any
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage, BaseMessage, ToolMessage

# from ai_agents.session import ChatbotSessionManager
# from ai_agents.session.manager import serialize_messages
from ai_agents.session.database_manager import DatabaseSessionManager


class ProfessionalChatbotConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for professional AI project manager chatbot.

    Features:
    - Handles all project types
    - Extracts complete information
    - Generates HTML briefs
    - Creates merchandise items
    - Proper date handling
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session_id = None
        self.session_manager = None
        self.agent = None
        self.user = None

    async def connect(self):
        """Handle WebSocket connection."""
        # Get session ID from URL
        self.session_id = self.scope["url_route"]["kwargs"]["session_id"]

        # Extract user from JWT
        self.user = self.scope.get("user")

        if not self.user or not self.user.is_authenticated:
            await self.close(code=4001)  # Unauthorized
            return

        # Initialize session manager (using database instead of Redis)
        self.session_manager = DatabaseSessionManager(self.session_id)

        # Accept connection
        await self.accept()

        # Check if session is already completed
        current_state = await self._load_state()
        if current_state.get("project_created"):
            project_code = current_state.get("project_code", "Unknown")
            project_id = current_state.get("project_id")

            print(f"⚠️  User reconnected to completed session. Project: {project_code}")

            # Notify frontend that this session is completed
            await self.send(text_data=json.dumps({
                "type": "session_already_completed",
                "message": f"This conversation already created project {project_code}. Please start a new chat.",
                "project_id": project_id,
                "project_code": project_code,
            }))
            return

        # Initialize agent
        await self._initialize_agent()

        # Check if this is a reconnection (existing messages)
        messages = current_state.get("messages", [])
        if messages:
            # This is a reconnection - send message history
            print(f"🔄 User reconnected to active session. Restoring {len(messages)} messages.")
            await self.send_message_history(messages)
        else:
            # New session - send welcome message
            await self.send_greeting()

    async def disconnect(self, close_code):
        """Handle disconnection."""
        # Session persisted in database - log disconnection event
        if self.session_manager:
            await sync_to_async(self.session_manager.log_event)(
                event_type="user_disconnected",
                description=f"User disconnected with code {close_code}"
            )

    async def receive(self, text_data):
        """Handle incoming messages."""
        try:
            data = json.loads(text_data)
            message_type = data.get("type")

            if message_type == "message":
                # Plain text message
                user_message = data.get("content", "").strip()
                if user_message:
                    await self.handle_user_message(user_message)

            elif message_type == "choice":
                # User selected an option from a choice message
                selected_value = data.get("value", "").strip()
                if selected_value:
                    # Format as text message for conversation history
                    display_text = data.get("label", selected_value)
                    await self.handle_user_message(
                        user_message=display_text,
                        choice_data={"type": "choice", "value": selected_value}
                    )

            elif message_type == "multi_select":
                # User selected multiple options
                selected_values = data.get("values", [])
                if selected_values:
                    # Format selected items as text
                    labels = [item.get("label", item.get("value")) for item in selected_values]
                    display_text = ", ".join(labels)
                    await self.handle_user_message(
                        user_message=display_text,
                        choice_data={"type": "multi_select", "values": selected_values}
                    )

            elif message_type == "form":
                # User submitted a form
                form_data = data.get("data", {})
                if form_data:
                    # Format form data as text for display
                    formatted = "\n".join([f"{k}: {v}" for k, v in form_data.items()])
                    await self.handle_user_message(
                        user_message=formatted,
                        choice_data={"type": "form", "data": form_data}
                    )

            elif message_type == "confirmation":
                # User clicked Yes/No
                confirmed = data.get("confirmed", False)
                display_text = "Yes" if confirmed else "No"
                await self.handle_user_message(
                    user_message=display_text,
                    choice_data={"type": "confirmation", "confirmed": confirmed}
                )

            elif message_type == "reset":
                # Clear session and start fresh
                await sync_to_async(self.session_manager.clear_state)()
                print("🔄 Session manually reset by user")
                await self.send_greeting()
                await self.send(text_data=json.dumps({
                    "type": "reset_complete",
                    "content": "Conversation reset. Ready to start a new project!"
                }))

            elif message_type == "ping":
                await self.send(text_data=json.dumps({"type": "pong"}))

        except json.JSONDecodeError:
            await self.send_error("Invalid JSON format")
        except Exception as e:
            print(f"Error in receive: {e}")
            traceback.print_exc()
            await self.send_error(f"Error processing message: {str(e)}")

    async def _initialize_agent(self):
        """Initialize AI agent."""
        from ai_agents.agents.professional_project_manager import ProfessionalProjectManagerAgent

        self.agent = await sync_to_async(ProfessionalProjectManagerAgent)()

    async def send_greeting(self):
        """Send initial greeting."""
        greeting = await sync_to_async(self.agent.generate_initial_greeting)()

        await self.send(
            text_data=json.dumps(
                {
                    "type": "message",
                    "content": greeting,
                    "role": "assistant",
                }
            )
        )

    async def send_message_history(self, messages: list):
        """Send existing message history when user reconnects."""
        # Convert LangChain messages to frontend format
        history_messages = []

        for msg in messages:
            # Skip system messages and tool messages
            if isinstance(msg, SystemMessage) or isinstance(msg, ToolMessage):
                continue

            role = "user" if isinstance(msg, HumanMessage) else "assistant"
            content = msg.content if hasattr(msg, "content") else ""

            # Skip empty messages
            if not content or not isinstance(content, str):
                continue

            # Remove any system markers
            content = content.replace("READY_TO_CREATE_PROJECT", "").strip()

            if content:
                history_messages.append({
                    "role": role,
                    "content": content,
                })

        # Send message history to frontend
        await self.send(
            text_data=json.dumps(
                {
                    "type": "message_history",
                    "messages": history_messages,
                }
            )
        )

    async def handle_user_message(self, user_message: str, choice_data: dict = None):
        """
        Process user message and stream AI response.

        Args:
            user_message: Text message from user
            choice_data: Selected choice/form data (if user clicked button/submitted form)
        """
        try:
            # Send typing indicator
            await self.send(text_data=json.dumps({"type": "typing", "isTyping": True}))

            # Load current state
            current_state = await self._load_state()

            # Check if session is already completed (project created)
            if current_state.get("project_created"):
                print("⚠️  Session already completed with a project. Cannot continue conversation.")
                await self.send(text_data=json.dumps({"type": "typing", "isTyping": False}))
                await self.send_error(
                    "This conversation has already been completed and a project was created. "
                    "Please start a new conversation to create another project."
                )
                await self.send(text_data=json.dumps({
                    "type": "session_completed",
                    "message": "This session has been completed. Please start a new chat."
                }))
                return

            # Check if too many messages (>50) - session might be stuck
            message_count = len(current_state.get("messages", []))
            if message_count > 50:
                print(f"⚠️  Too many messages ({message_count}). Session limit reached.")
                await self.send(text_data=json.dumps({"type": "typing", "isTyping": False}))
                await self.send_error(
                    "This conversation has become too long. Please start a new conversation."
                )
                return

            # Add user info if not set
            if not current_state.get("user_id"):
                current_state["user_id"] = self.user.id
                current_state["user_name"] = self.user.name if hasattr(self.user, 'name') else self.user.username

            # Add user message
            messages = list(current_state.get("messages", []))
            messages.append(HumanMessage(content=user_message))
            current_state["messages"] = messages

            # Stream response
            await self._stream_agent_response(current_state)

            # Stop typing
            await self.send(text_data=json.dumps({"type": "typing", "isTyping": False}))

        except Exception as e:
            print(f"Error handling message: {e}")
            traceback.print_exc()
            await self.send_error(f"Agent error: {str(e)}")
            await self.send(text_data=json.dumps({"type": "typing", "isTyping": False}))

    def _parse_interactive_message(self, content: str) -> tuple[str, dict | None]:
        """
        Parse agent response for interactive UI structures.

        Returns:
            (cleaned_text, interactive_message_dict or None)

        The agent can include JSON blocks like:
        ```json
        {
          "type": "choice",
          "message": "Which decoration method?",
          "options": [...]
        }
        ```
        """
        import re

        # Look for JSON code blocks in the content
        # More flexible pattern to handle various newline/whitespace combinations
        json_block_pattern = r'```json\s*\n(.*?)\n\s*```'
        matches = re.findall(json_block_pattern, content, re.DOTALL)

        if matches:
            try:
                # Try to parse the first JSON block
                import json as builtin_json
                interactive_data = builtin_json.loads(matches[0])

                # Validate it's an interactive message type
                if interactive_data.get("type") in ["choice", "multi_select", "form", "confirmation"]:
                    # Remove the ENTIRE JSON block including backticks from content
                    # Also remove any trailing "Please select" type messages
                    cleaned_content = re.sub(json_block_pattern, '', content, count=1, flags=re.DOTALL)

                    # Remove common trailing prompts that come after JSON blocks
                    cleaned_content = re.sub(
                        r'\n*\s*(Please select.*?[!.]|Which.*?would you like.*?[!.])\s*$',
                        '',
                        cleaned_content,
                        flags=re.IGNORECASE
                    )

                    cleaned_content = cleaned_content.strip()

                    print(f"✂️ Removed JSON block from message (cleaned length: {len(cleaned_content)} chars)")
                    return cleaned_content, interactive_data

            except Exception as e:
                print(f"⚠️ Failed to parse interactive message JSON: {e}")
                import traceback
                traceback.print_exc()

        return content, None

    async def _stream_agent_response(self, state: dict):
        """Stream agent response with project creation."""
        message_buffer = ""
        final_state = state
        creation_marker_found = False
        interactive_message = None
        in_json_block = False  # Track if we're inside a JSON code block
        json_block_started = False  # Track if we've started a JSON block

        # Debug: Log state going into agent
        msg_count = len(state.get("messages", []))
        print(f"🔄 Agent receiving {msg_count} messages")
        if msg_count > 0:
            last_msg = state["messages"][-1]
            print(f"   Last message type: {type(last_msg).__name__}")

        # Multi-mode streaming
        async for event in self.agent.graph.astream(
            state,
            config={"recursion_limit": 50},
            stream_mode=["messages", "values"],
        ):
            stream_mode, data = event

            if stream_mode == "messages":
                # Token streaming
                message_chunk, metadata = data

                # Skip ToolMessage - don't show raw tool results to user
                if isinstance(message_chunk, ToolMessage):
                    continue

                # Extract content
                content = ""
                if hasattr(message_chunk, "content"):
                    if isinstance(message_chunk.content, str):
                        content = message_chunk.content
                    elif isinstance(message_chunk.content, list):
                        for block in message_chunk.content:
                            if hasattr(block, "text"):
                                content += block.text
                            elif isinstance(block, dict) and "text" in block:
                                content += block["text"]

                if content:
                    # Add to buffer first (always buffer everything)
                    message_buffer += content

                    # Check if we're entering or inside a JSON block
                    # Detect ```json opening
                    if "```json" in message_buffer and not json_block_started:
                        json_block_started = True
                        in_json_block = True
                        print("🎨 Interactive UI detected - stopping visible streaming")

                        # Send only the text BEFORE the ```json marker
                        text_before_json = message_buffer.split("```json")[0].strip()

                        # If there's text before the JSON, send it
                        if text_before_json:
                            # We may have already streamed some of this, but that's ok
                            # The frontend will handle duplicate content gracefully
                            pass

                    # Check if we're exiting JSON block
                    if in_json_block and "```" in content and content.strip().endswith("```"):
                        in_json_block = False
                        print("🎨 Interactive UI complete - will send at end")

                    # Check if this chunk contains the creation marker
                    if "READY_TO_CREATE_PROJECT" in content:
                        creation_marker_found = True
                        # Send special signal to frontend that project creation is starting
                        await self.send(
                            text_data=json.dumps(
                                {
                                    "type": "project_creation_starting",
                                }
                            )
                        )
                        print("🚀 Project creation marker detected - signal sent to frontend")

                    # Only stream tokens if:
                    # 1. We're NOT inside a JSON block
                    # 2. Content doesn't contain the creation marker
                    # 3. There's actual content
                    should_stream = (
                        not in_json_block and
                        not json_block_started and
                        "READY_TO_CREATE_PROJECT" not in content and
                        content.strip()
                    )

                    if should_stream:
                        await self.send(
                            text_data=json.dumps(
                                {
                                    "type": "token",
                                    "content": content,
                                }
                            )
                        )

            elif stream_mode == "values":
                # Capture final state
                final_state = data

        # Clean up message buffer (remove marker if somehow still present)
        message_buffer = message_buffer.replace("READY_TO_CREATE_PROJECT", "").strip()

        # Check if message contains interactive UI structure
        cleaned_text, interactive_message = self._parse_interactive_message(message_buffer)

        if interactive_message:
            # If we were streaming text before hitting the JSON block,
            # send a message_complete to finalize the markdown rendering
            if json_block_started:
                # We streamed text, then stopped at ```json
                # Send message_complete to finalize the streamed content with proper markdown
                await self.send(
                    text_data=json.dumps({
                        "type": "message_complete",
                        "content": cleaned_text,
                    })
                )
                print(f"✅ Sent message_complete for markdown rendering ({len(cleaned_text)} chars)")

                # Don't include text_before in interactive message (already sent above)
                interactive_message['text_before'] = ""

                # Stop typing cursor before showing interactive UI
                await self.send(
                    text_data=json.dumps({"type": "typing", "isTyping": False})
                )
            else:
                # No streaming happened, include all text in interactive message
                if cleaned_text:
                    interactive_message['text_before'] = cleaned_text

            # Send the interactive message
            await self.send(
                text_data=json.dumps(
                    {
                        "type": "interactive",
                        "data": interactive_message,
                    }
                )
            )
            print(f"📊 Sent interactive message: {interactive_message.get('type')}")
            if json_block_started:
                print(f"   ✨ Streamed text finalized, then interactive UI sent")
            elif cleaned_text:
                print(f"   With prefix text: {len(cleaned_text)} chars")

        else:
            # Send normal message complete (only if we haven't already sent it)
            if not json_block_started:
                await self.send(
                    text_data=json.dumps(
                        {
                            "type": "message_complete",
                            "content": message_buffer,
                        }
                    )
                )
            else:
                # We stopped streaming but there's no interactive message
                # This shouldn't happen, but send whatever we have
                await self.send(
                    text_data=json.dumps(
                        {
                            "type": "message_complete",
                            "content": message_buffer,
                        }
                    )
                )
                print("⚠️ JSON block detected but no interactive message parsed")

        # Debug: Log response summary
        print(f"✅ Agent response length: {len(message_buffer)} chars")
        print(f"   Creation marker found: {creation_marker_found}")

        # Check conversation_complete flag from state as backup
        conversation_complete = final_state.get("conversation_complete", False)
        print(f"   Conversation complete flag: {conversation_complete}")

        # Create project if marker was detected OR conversation_complete flag is set
        if creation_marker_found or conversation_complete:
            print(f"🚀 Triggering project creation (marker={creation_marker_found}, complete_flag={conversation_complete})")

            # If marker wasn't found during streaming but flag is set, send signal now
            if not creation_marker_found and conversation_complete:
                await self.send(
                    text_data=json.dumps(
                        {
                            "type": "project_creation_starting",
                        }
                    )
                )
                print("🚀 Project creation signal sent (via complete_flag)")

            await self._create_comprehensive_project(final_state)
            final_state = await self._load_state()
        else:
            print("⏸️  Project creation not triggered - waiting for confirmation")

        # Save state
        await self._save_state(final_state)

        # Notify if project created
        if final_state.get("project_created"):
            await self.send(
                text_data=json.dumps(
                    {
                        "type": "project_created",
                        "project_id": final_state.get("project_id"),
                        "project_code": final_state.get("project_code"),
                    }
                )
            )

    async def _create_comprehensive_project(self, state: dict):
        """
        Extract complete information and create project with all details.

        This method:
        1. Extracts ALL project information using enhanced schema
        2. Generates professional HTML brief
        3. Creates Project record with complete data
        4. Creates merchandise items if applicable
        5. Handles shipping addresses
        6. Uses proper date/time handling
        """
        try:
            from ai_agents.schemas.comprehensive_extraction import ComprehensiveProjectExtraction
            from langchain_core.messages import HumanMessage, SystemMessage

            # Get conversation messages
            messages = state.get("messages", [])
            if not messages:
                return

            # Format conversation
            conversation_text = self._format_conversation(messages)

            # Extract comprehensive information
            today = date.today()
            extraction_prompt = f"""Analyze this conversation and extract ALL project information accurately.

**IMPORTANT - Today's date is: {today.strftime("%B %d, %Y")} ({today.strftime("%Y-%m-%d")})**

Conversation:
{conversation_text}

EXTRACT ALL OF THE FOLLOWING (if mentioned):

**Basic Information:**
- project_name: The name/title of the project
- work_type_name: EXACT name from the tool result when agent called get_work_types
- work_type_id: Look in the TOOL RESULT from get_work_types call - find the ID field for the selected work type (IDs are NOT shown in conversation text)
- work_type_category: design, merchandise, or digital
- short_description: Brief 1-2 sentence summary
- detailed_requirements: ALL specific requirements, quantities, specifications

**IMPORTANT**: IDs are in TOOL CALL RESULTS, not in the conversation text. Look for AIMessage with tool_calls to find get_work_types, get_merch_items, get_decoration_methods, get_delivery_methods results.

**Timeline:**
- deadline_mentioned: CONVERT relative dates to absolute dates! If they say "tomorrow", write "{(today + timedelta(days=1)).strftime('%B %d, %Y')}". If they say "next week", write a specific date 7 days from today. If they say "in 2 weeks", calculate and write the actual date. ALWAYS provide absolute dates in format "Month DD, YYYY" (e.g., "December 15, 2025").
- urgency_level: urgent/high/medium/low (infer from conversation tone and deadline)

**For Merchandise/Apparel Projects:**
- is_merchandise: true if it's apparel, promotional items, physical products
- merchandise_items: List each item with:
  - item_name (T-Shirt, Mug, etc.)
  - item_id: Look in TOOL RESULT from get_merch_items call - find the ID field for the item
  - quantity (number)
  - sizes (size breakdown like "10 S, 20 M, 15 L, 5 XL")
  - brand_preference (Gildan, Nike, etc.)
  - decoration_method (Screen Printing, Embroidery, etc.)
  - decoration_method_id: Look in TOOL RESULT from get_decoration_methods call - find the ID field
  - design_details: What will be printed (logo, text, etc.)

**Delivery Information (IMPORTANT for merchandise):**
- delivery_method_mentioned: EXACT name from the tool result when agent called get_delivery_methods
- delivery_method_id: Look in TOOL RESULT from get_delivery_methods call - find the ID field for the selected method
- delivery_date_mentioned: When they need it delivered - CONVERT to absolute date! If they say "by next Friday", calculate the actual date. Format: "Month DD, YYYY"
- needs_shipping_address: true if physical shipping is needed
- shipping_name: Recipient name
- shipping_address: Street address
- shipping_city: City
- shipping_state: State
- shipping_zip: ZIP code

**Design Details:**
- style_preferences: Colors, style, aesthetic preferences
- target_audience: Who is this for?
- file_formats_needed: PDF, PNG, AI, etc.

**Other:**
- special_requirements: Any special notes or constraints
- budget_mentioned: Budget if discussed

BE ACCURATE - only extract information that was actually discussed.
For shipping address, parse it carefully (e.g., "John Smith, 123 Main St, Chicago, IL 60601").
"""

            # Use LLM with structured output
            llm_with_structure = self.agent.llm.with_structured_output(ComprehensiveProjectExtraction)

            extracted = await sync_to_async(llm_with_structure.invoke)([
                SystemMessage(content="You are a professional project information extraction specialist. Extract complete, accurate information from conversations."),
                HumanMessage(content=extraction_prompt)
            ])

            print(f"📋 Extracted Information:")
            print(f"   Project: {extracted.project_name}")
            print(f"   Type: {extracted.work_type_name} (ID: {extracted.work_type_id})")
            print(f"   Category: {extracted.work_type_category}")
            print(f"   Is Merchandise: {extracted.is_merchandise}")
            print(f"   Merch Items: {len(extracted.merchandise_items)}")
            for item in extracted.merchandise_items:
                print(f"      - {item.item_name} (ID: {item.item_id}) - Qty: {item.quantity}, Decoration: {item.decoration_method} (ID: {item.decoration_method_id})")
            print(f"   Deadline: {extracted.deadline_mentioned}")
            print(f"   Delivery Method: {extracted.delivery_method_mentioned} (ID: {extracted.delivery_method_id})")
            print(f"   Delivery Date: {extracted.delivery_date_mentioned}")
            print(f"   Needs Shipping: {extracted.needs_shipping_address}")
            if extracted.needs_shipping_address:
                print(f"   Ship To: {extracted.shipping_name}, {extracted.shipping_address}, {extracted.shipping_city}, {extracted.shipping_state} {extracted.shipping_zip}")

            # Generate HTML brief
            html_brief = await self._generate_html_brief(extracted, conversation_text)

            # Create project in database
            await self._save_comprehensive_project(extracted, html_brief, state)

        except Exception as e:
            print(f"❌ Error creating comprehensive project: {e}")
            traceback.print_exc()
            await self.send_error(f"Failed to create project: {str(e)}")

    async def _generate_html_brief(self, extracted: Any, conversation: str) -> str:
        """Generate professional HTML brief for the project (clean HTML content only)."""
        try:
            # Build merchandise section if applicable
            merch_section = ""
            if extracted.is_merchandise and extracted.merchandise_items:
                merch_items_text = "\n".join([
                    f"- {item.item_name}: {item.quantity or 'TBD'} units, Sizes: {item.sizes or 'TBD'}"
                    for item in extracted.merchandise_items
                ])
                merch_section = f"""
**Merchandise Items**:
{merch_items_text}
**Decoration Method**: {extracted.merchandise_items[0].decoration_method if extracted.merchandise_items else 'Not specified'}
"""

            brief_prompt = f"""Generate a professional HTML project brief.

IMPORTANT: Output ONLY clean HTML content with tags like <h2>, <h3>, <p>, <ul>, <li>, <strong>.
DO NOT include <!DOCTYPE>, <html>, <head>, <body>, <style>, or any page structure.
Just the content that goes inside a <div>.

**Project Information**:
- Project Name: {extracted.project_name}
- Work Type: {extracted.work_type_name}
- Description: {extracted.short_description}

**Requirements**:
{extracted.detailed_requirements}

**Timeline**: {extracted.deadline_mentioned or 'Not specified'}
**Urgency**: {extracted.urgency_level}
**Style Preferences**: {extracted.style_preferences or 'None specified'}
**Target Audience**: {extracted.target_audience or 'Not specified'}
**Special Requirements**: {extracted.special_requirements or 'None'}
{merch_section}

**Delivery**: {extracted.delivery_method_mentioned or 'Not specified'}
**Delivery Date**: {extracted.delivery_date_mentioned or 'Not specified'}
{f"**Shipping Address**: {extracted.shipping_name}, {extracted.shipping_address}, {extracted.shipping_city}, {extracted.shipping_state} {extracted.shipping_zip}" if extracted.needs_shipping_address else ""}

Create a well-organized brief with sections:
1. Executive Summary (2-3 sentences)
2. Project Objectives
3. Detailed Requirements & Specifications
4. Timeline & Deliverables
5. Merchandise Details (if applicable)
6. Delivery Information (if applicable)
7. Additional Notes

Output clean HTML only. No full page structure."""

            response = await sync_to_async(self.agent.llm.invoke)([
                SystemMessage(content="You are a project brief writer. Output ONLY clean HTML content (no DOCTYPE, html, head, body tags). Use h2, h3, p, ul, li, strong tags only."),
                HumanMessage(content=brief_prompt)
            ])

            html_content = response.content if hasattr(response, 'content') else str(response)

            # Clean up any accidental full HTML structure
            html_content = self._clean_html_content(html_content)

            print(f"✅ Generated HTML brief ({len(html_content)} characters)")
            return html_content

        except Exception as e:
            print(f"⚠️  Error generating HTML brief: {e}")
            # Return fallback brief
            return self._generate_fallback_brief(extracted)

    def _clean_html_content(self, html: str) -> str:
        """Remove full HTML page structure, keep only content wrapped in a div."""
        import re

        # Remove DOCTYPE, html, head, body tags
        html = re.sub(r'<!DOCTYPE[^>]*>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<html[^>]*>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'</html>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<head>.*?</head>', '', html, flags=re.IGNORECASE | re.DOTALL)
        html = re.sub(r'<body[^>]*>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'</body>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.IGNORECASE | re.DOTALL)
        html = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.IGNORECASE | re.DOTALL)

        # Remove markdown code blocks if present
        html = re.sub(r'```html\s*', '', html)
        html = re.sub(r'```\s*', '', html)

        # Clean up extra whitespace
        html = html.strip()

        # Always wrap content in a parent <div> tag
        # Remove existing outer div if present to avoid double wrapping
        if html.startswith('<div>') and html.endswith('</div>'):
            pass  # Already wrapped
        elif html.startswith('<div ') and html.endswith('</div>'):
            pass  # Already wrapped with attributes
        else:
            html = f"<div>{html}</div>"

        return html

    def _generate_fallback_brief(self, extracted: Any) -> str:
        """Generate fallback brief if LLM fails."""
        merch_html = ""
        if extracted.is_merchandise and extracted.merchandise_items:
            items_html = "".join([
                f"<li>{item.item_name}: {item.quantity or 'TBD'} units ({item.sizes or 'sizes TBD'})</li>"
                for item in extracted.merchandise_items
            ])
            merch_html = f"<h3>Merchandise Items</h3><ul>{items_html}</ul>"

        delivery_html = ""
        if extracted.delivery_method_mentioned:
            delivery_html = f"""<h3>Delivery Information</h3>
<p><strong>Method:</strong> {extracted.delivery_method_mentioned}</p>
<p><strong>Delivery Date:</strong> {extracted.delivery_date_mentioned or 'Not specified'}</p>"""
            if extracted.needs_shipping_address:
                delivery_html += f"""
<p><strong>Ship To:</strong> {extracted.shipping_name}, {extracted.shipping_address}, {extracted.shipping_city}, {extracted.shipping_state} {extracted.shipping_zip}</p>"""

        return f"""<div>
<h2>{extracted.project_name}</h2>
<h3>Overview</h3>
<p>{extracted.short_description}</p>
<h3>Requirements</h3>
<p>{extracted.detailed_requirements}</p>
<h3>Timeline</h3>
<p><strong>Deadline:</strong> {extracted.deadline_mentioned or 'Not specified'}</p>
<p><strong>Priority:</strong> {extracted.urgency_level}</p>
{merch_html}
{delivery_html}
<h3>Additional Information</h3>
<p><strong>Style:</strong> {extracted.style_preferences or 'Not specified'}</p>
<p><strong>Target Audience:</strong> {extracted.target_audience or 'Not specified'}</p>
</div>"""

    async def _resolve_work_type(self, work_type_name: str, is_merchandise: bool):
        """
        Resolve work type with smart matching.

        Maps common terms to actual WorkType records in database:
        - T-Shirt, Apparel items -> Apparel
        - Logo -> Logo Design
        - Flyer, Poster, Banner -> Print Design
        - Website -> Website
        - Social Media -> Social Graphics
        - etc.
        """
        from project.models import WorkType

        if not work_type_name:
            return None

        work_type_lower = work_type_name.lower()

        # Define mapping of common terms to WorkType names
        work_type_mapping = {
            # Apparel/Merchandise
            "t-shirt": "Apparel",
            "tshirt": "Apparel",
            "shirt": "Apparel",
            "hoodie": "Apparel",
            "jacket": "Apparel",
            "cap": "Apparel",
            "hat": "Apparel",
            "apparel": "Apparel",
            "clothing": "Apparel",
            "merchandise": "Apparel",

            # Promotional Items
            "mug": "Promotional Items",
            "pen": "Promotional Items",
            "promotional": "Promotional Items",
            "promo": "Promotional Items",
            "swag": "Promotional Items",

            # Logo Design
            "logo": "Logo Design",
            "brand": "Logo Design",
            "branding": "Logo Design",

            # Print Design
            "flyer": "Print Design",
            "poster": "Print Design",
            "brochure": "Print Design",
            "banner": "Print Design",
            "print": "Print Design",
            "business card": "Print Design",
            "card": "Print Design",

            # Social Graphics
            "social": "Social Graphics",
            "instagram": "Social Graphics",
            "facebook": "Social Graphics",
            "twitter": "Social Graphics",
            "linkedin": "Social Graphics",

            # Web Assets
            "web asset": "Web Assets",
            "web graphic": "Web Assets",
            "digital asset": "Web Assets",

            # Website
            "website": "Website",
            "web design": "Website",
            "landing page": "Website",

            # Email
            "email": "Email Template",
            "newsletter": "Email Template",

            # Signage
            "sign": "Signage",
            "signage": "Signage",
            "yard sign": "Signage",

            # Packaging
            "packaging": "Packaging",
            "box": "Packaging",
            "label": "Packaging",

            # Presentation
            "presentation": "Presentation",
            "powerpoint": "Presentation",
            "slides": "Presentation",
        }

        # Try to find a match in our mapping
        matched_name = None
        for term, wt_name in work_type_mapping.items():
            if term in work_type_lower:
                matched_name = wt_name
                break

        # If merchandise project but no specific match, default to Apparel
        if is_merchandise and not matched_name:
            matched_name = "Apparel"

        # Try to find the WorkType
        work_type = None
        if matched_name:
            work_type = await sync_to_async(
                lambda: WorkType.objects.filter(
                    name__iexact=matched_name,
                    is_active=True
                ).first()
            )()

        # Fallback: try direct match
        if not work_type:
            work_type = await sync_to_async(
                lambda: WorkType.objects.filter(
                    name__icontains=work_type_name,
                    is_active=True
                ).first()
            )()

        if work_type:
            print(f"✅ Resolved work type: '{work_type_name}' -> {work_type.name}")
        else:
            print(f"⚠️  Could not resolve work type: '{work_type_name}'")

        return work_type

    async def _resolve_delivery_method(self, delivery_method_name: str):
        """
        Resolve delivery method with smart matching.

        Maps common terms like 'shipping', 'ship', 'deliver' to actual
        DeliveryMethod records in the database.
        """
        from project.models import DeliveryMethod

        if not delivery_method_name:
            return None

        delivery_lower = delivery_method_name.lower()

        # First, try direct match
        delivery_method = await sync_to_async(
            lambda: DeliveryMethod.objects.filter(
                name__icontains=delivery_method_name,
                is_active=True
            ).first()
        )()

        if delivery_method:
            print(f"✅ Found delivery method (direct): {delivery_method.name}")
            return delivery_method

        # If 'shipping', 'ship', 'deliver', 'mail' mentioned, get first available shipping method
        shipping_keywords = ["shipping", "ship", "deliver", "mail", "send", "fedex", "ups", "usps"]
        if any(keyword in delivery_lower for keyword in shipping_keywords):
            delivery_method = await sync_to_async(
                lambda: DeliveryMethod.objects.filter(is_active=True).first()
            )()
            if delivery_method:
                print(f"✅ Resolved delivery method: '{delivery_method_name}' -> {delivery_method.name}")
                return delivery_method

        # Check for pickup
        if "pickup" in delivery_lower or "pick up" in delivery_lower:
            delivery_method = await sync_to_async(
                lambda: DeliveryMethod.objects.filter(
                    name__icontains="pickup",
                    is_active=True
                ).first()
            )()
            if delivery_method:
                print(f"✅ Resolved delivery method: '{delivery_method_name}' -> {delivery_method.name}")
                return delivery_method

        print(f"⚠️  Could not resolve delivery method: '{delivery_method_name}'")
        return None

    async def _generate_elaborate_description(self, extracted: Any, state: dict) -> str:
        """
        Generate an elaborate, professional description of the project.

        This goes in the 'description' field and should be a comprehensive
        text summary of what the client needs.
        """
        try:
            # Build context from extracted data
            merch_info = ""
            if extracted.is_merchandise and extracted.merchandise_items:
                items = [f"{item.item_name} ({item.quantity or 'qty TBD'})" for item in extracted.merchandise_items]
                merch_info = f"\nMerchandise: {', '.join(items)}"

            # Build delivery info
            delivery_info = ""
            if extracted.delivery_method_mentioned:
                delivery_info = f"\nDelivery: {extracted.delivery_method_mentioned}"
                if extracted.delivery_date_mentioned:
                    delivery_info += f" by {extracted.delivery_date_mentioned}"

            prompt = f"""Write a professional, comprehensive project description (2-3 paragraphs).

Project: {extracted.project_name}
Type: {extracted.work_type_name}
Client Request: {extracted.short_description}

Requirements:
{extracted.detailed_requirements}

Timeline: {extracted.deadline_mentioned or 'Not specified'}
Priority: {extracted.urgency_level}
{merch_info}{delivery_info}

Write a clear, professional description that:
1. Summarizes what the client needs
2. Lists key deliverables and specifications
3. Notes any special requirements or preferences
4. Mentions timeline/urgency and delivery details if relevant

Output plain text only (no HTML, no markdown formatting). Keep it concise but comprehensive."""

            response = await sync_to_async(self.agent.llm.invoke)([
                SystemMessage(content="You are a professional project manager writing clear project descriptions. Output plain text only."),
                HumanMessage(content=prompt)
            ])

            description = response.content if hasattr(response, 'content') else str(response)

            # Clean up any accidental formatting
            description = description.strip()
            print(f"✅ Generated description ({len(description)} characters)")
            return description

        except Exception as e:
            print(f"⚠️  Error generating description: {e}")
            # Fallback to short description
            return extracted.short_description or f"Project request for {extracted.work_type_name}"

    def _parse_relative_date(self, deadline_text: str) -> date | None:
        """
        Parse relative dates like 'tomorrow', 'next week', 'in 2 weeks'.

        Returns parsed date or None if cannot parse.
        """
        if not deadline_text:
            return None

        deadline_lower = deadline_text.lower().strip()
        today = date.today()

        # Handle common relative dates
        if deadline_lower in ["tomorrow", "tmr", "tmrw"]:
            return today + timedelta(days=1)
        elif deadline_lower in ["day after tomorrow", "2 days"]:
            return today + timedelta(days=2)
        elif "next week" in deadline_lower or "1 week" in deadline_lower:
            return today + timedelta(weeks=1)
        elif "2 weeks" in deadline_lower or "two weeks" in deadline_lower:
            return today + timedelta(weeks=2)
        elif "3 weeks" in deadline_lower or "three weeks" in deadline_lower:
            return today + timedelta(weeks=3)
        elif "next month" in deadline_lower or "1 month" in deadline_lower:
            return today + timedelta(days=30)
        elif "2 months" in deadline_lower or "two months" in deadline_lower:
            return today + timedelta(days=60)

        # Try to extract "in X days/weeks"
        import re

        # Match "in X days"
        match = re.search(r'in (\d+) days?', deadline_lower)
        if match:
            return today + timedelta(days=int(match.group(1)))

        # Match "in X weeks"
        match = re.search(r'in (\d+) weeks?', deadline_lower)
        if match:
            return today + timedelta(weeks=int(match.group(1)))

        # Match "in X months"
        match = re.search(r'in (\d+) months?', deadline_lower)
        if match:
            return today + timedelta(days=int(match.group(1)) * 30)

        return None

    async def _save_comprehensive_project(self, extracted: Any, html_brief: str, state: dict):
        """Save complete project with all details to database."""
        from project.models import Project, WorkType, ProjectMerchItem, MerchItem, DecorationMethod, DeliveryMethod
        from datetime import datetime, timedelta
        import dateutil.parser

        try:
            # Get work type - prefer ID, fallback to name matching
            work_type = None
            if extracted.work_type_id:
                # Use ID directly (most accurate!)
                work_type = await sync_to_async(
                    lambda: WorkType.objects.filter(id=extracted.work_type_id, is_active=True).first()
                )()
                if work_type:
                    print(f"✅ Used work_type_id={extracted.work_type_id} -> {work_type.name}")
                else:
                    print(f"⚠️  work_type_id={extracted.work_type_id} not found, falling back to name matching")

            # Fallback to fuzzy matching if ID not available or not found
            if not work_type:
                work_type = await self._resolve_work_type(extracted.work_type_name, extracted.is_merchandise)

            # Generate elaborate description from conversation
            elaborate_description = await self._generate_elaborate_description(extracted, state)

            # Parse deadline with multiple strategies
            desired_due_date = None
            if extracted.deadline_mentioned:
                try:
                    # Strategy 1: Try relative date parsing first
                    desired_due_date = self._parse_relative_date(extracted.deadline_mentioned)

                    if desired_due_date:
                        print(f"✅ Parsed relative date '{extracted.deadline_mentioned}' -> {desired_due_date}")
                    else:
                        # Strategy 2: Try dateutil parser for absolute dates
                        parsed_date = dateutil.parser.parse(extracted.deadline_mentioned, fuzzy=True, default=datetime.now())
                        desired_due_date = parsed_date.date()
                        print(f"✅ Parsed absolute date '{extracted.deadline_mentioned}' -> {desired_due_date}")

                except Exception as e:
                    print(f"⚠️  Could not parse deadline '{extracted.deadline_mentioned}': {e}")
                    # Strategy 3: Fallback based on urgency
                    if extracted.urgency_level == "urgent":
                        desired_due_date = date.today() + timedelta(days=3)
                    elif extracted.urgency_level == "high":
                        desired_due_date = date.today() + timedelta(days=7)
                    else:
                        desired_due_date = date.today() + timedelta(days=14)
                    print(f"⚠️  Using urgency-based fallback: {desired_due_date}")

            # Map urgency to priority
            priority_map = {
                "urgent": 1,
                "high": 2,
                "medium": 3,
                "low": 4,
            }
            priority = priority_map.get(extracted.urgency_level.lower(), 3)

            # Get delivery method - prefer ID, fallback to name matching
            delivery_method = None
            if extracted.delivery_method_id:
                # Use ID directly (most accurate!)
                delivery_method = await sync_to_async(
                    lambda: DeliveryMethod.objects.filter(id=extracted.delivery_method_id, is_active=True).first()
                )()
                if delivery_method:
                    print(f"✅ Used delivery_method_id={extracted.delivery_method_id} -> {delivery_method.name}")
                else:
                    print(f"⚠️  delivery_method_id={extracted.delivery_method_id} not found, falling back to name matching")

            # Fallback to fuzzy matching if ID not available or not found
            if not delivery_method:
                delivery_method = await self._resolve_delivery_method(extracted.delivery_method_mentioned)

            # Create project with proper field mapping
            # - description: elaborate AI-generated description
            # - brief: clean HTML brief
            project_data = {
                "name": extracted.project_name,
                "description": elaborate_description,
                "brief": html_brief,
                "work_type": work_type,
                "client_id": self.user.id,
                "priority": priority,
                "desired_due_date": desired_due_date,
                "delivery_method": delivery_method,
            }

            # Add shipping info if provided
            if extracted.needs_shipping_address:
                project_data.update({
                    "ship_to_name": extracted.shipping_name or "",
                    "ship_to_address": extracted.shipping_address or "",
                    "ship_to_city": extracted.shipping_city or "",
                    "ship_to_state": extracted.shipping_state or "",
                    "ship_to_zip": extracted.shipping_zip or "",
                })

            # Create project
            project = await sync_to_async(Project.objects.create)(**project_data)

            print(f"✅ Project created: {project.code} (ID: {project.id})")

            # Create merchandise items if applicable
            if extracted.is_merchandise and extracted.merchandise_items:
                await self._create_merchandise_items(project, extracted.merchandise_items, work_type)

            # Update state
            state["project_created"] = True
            state["project_id"] = project.id
            state["project_code"] = project.code
            await self._save_state(state)

            # 🛍️ Trigger product order generation (async Celery task)
            print(f"🛍️ Triggering product order generation for project {project.code}")
            await self._trigger_product_order_generation(project.id)

        except Exception as e:
            print(f"❌ Error saving project: {e}")
            traceback.print_exc()
            raise

    async def _create_merchandise_items(self, project, merch_items_data, work_type):
        """Create ProjectMerchItem records for each merchandise item."""
        from project.models import ProjectMerchItem, MerchItem, DecorationMethod

        try:
            for item_data in merch_items_data:
                # Get merch item - prefer ID, fallback to name matching
                merch_item = None
                if item_data.item_id:
                    # Use ID directly (most accurate!)
                    merch_item = await sync_to_async(
                        lambda: MerchItem.objects.filter(id=item_data.item_id, is_active=True).first()
                    )()
                    if merch_item:
                        print(f"✅ Used item_id={item_data.item_id} -> {merch_item.name}")
                    else:
                        print(f"⚠️  item_id={item_data.item_id} not found, falling back to name matching")

                # Fallback to name matching if ID not available or not found
                if not merch_item:
                    merch_item = await sync_to_async(
                        lambda: MerchItem.objects.filter(
                            name__icontains=item_data.item_name,
                            is_active=True
                        ).first()
                    )()

                if not merch_item and work_type:
                    # Try to find any merch item for this work type
                    merch_item = await sync_to_async(
                        lambda: MerchItem.objects.filter(
                            work_type=work_type,
                            is_active=True
                        ).first()
                    )()

                if merch_item:
                    # Get decoration method - prefer ID, fallback to name matching
                    decoration_method = None
                    if item_data.decoration_method_id:
                        # Use ID directly (most accurate!)
                        decoration_method = await sync_to_async(
                            lambda: DecorationMethod.objects.filter(id=item_data.decoration_method_id, is_active=True).first()
                        )()
                        if decoration_method:
                            print(f"✅ Used decoration_method_id={item_data.decoration_method_id} -> {decoration_method.name}")

                    # Fallback to name matching if ID not available or not found
                    if not decoration_method and item_data.decoration_method:
                        decoration_method = await sync_to_async(
                            lambda: DecorationMethod.objects.filter(
                                name__icontains=item_data.decoration_method,
                                is_active=True
                            ).first()
                        )()

                    # Create ProjectMerchItem
                    await sync_to_async(ProjectMerchItem.objects.create)(
                        project=project,
                        merch_item=merch_item,
                        brand=item_data.brand_preference or "",
                        sizes=item_data.sizes or "",
                        decoration_method=decoration_method,
                    )

                    print(f"✅ Added merch item: {item_data.item_name} (ID: {item_data.item_id}, qty: {item_data.quantity})")
                else:
                    print(f"⚠️  Could not find merch item: {item_data.item_name}")

        except Exception as e:
            print(f"⚠️  Error creating merchandise items: {e}")
            traceback.print_exc()

    def _format_conversation(self, messages: list) -> str:
        """Format messages for extraction."""
        formatted = []
        for msg in messages:
            content = ""
            role = "User"

            # Handle LangChain message objects
            if isinstance(msg, BaseMessage):
                if isinstance(msg, HumanMessage):
                    role = "User"
                elif isinstance(msg, AIMessage):
                    role = "Assistant"
                elif isinstance(msg, SystemMessage):
                    continue  # Skip system messages
                content = msg.content if hasattr(msg, "content") else ""
            # Handle dict-based messages
            elif isinstance(msg, dict):
                msg_type = msg.get("_type", msg.get("type", msg.get("role", "")))
                if msg_type in ["HumanMessage", "human", "user"]:
                    role = "User"
                elif msg_type in ["AIMessage", "ai", "assistant"]:
                    role = "Assistant"
                elif msg_type in ["SystemMessage", "system"]:
                    continue  # Skip system messages
                content = msg.get("content", "")
            # Handle messages with type attribute
            elif hasattr(msg, "type"):
                if msg.type in ["human", "user"]:
                    role = "User"
                elif msg.type in ["ai", "assistant"]:
                    role = "Assistant"
                elif msg.type == "system":
                    continue  # Skip system messages
                content = msg.content if hasattr(msg, "content") else ""

            if content and isinstance(content, str):
                # Clean up the content (remove READY_TO_CREATE_PROJECT marker)
                clean_content = content.replace("READY_TO_CREATE_PROJECT", "").strip()
                if clean_content:
                    formatted.append(f"{role}: {clean_content}")

        return "\n\n".join(formatted)

    async def _load_state(self) -> dict:
        """Load conversation state from Redis."""
        state = await sync_to_async(self.session_manager.load_state)(
            self.user.id,
            self.user.name if hasattr(self.user, 'name') else self.user.username
        )
        return state

    async def _save_state(self, state: dict):
        """Save conversation state to Redis."""
        await sync_to_async(self.session_manager.save_state)(state)

    async def send_error(self, error_message: str):
        """Send error message to client."""
        await self.send(
            text_data=json.dumps(
                {
                    "type": "error",
                    "content": error_message,
                }
            )
        )

    async def _trigger_product_order_generation(self, project_id: int):
        """
        Trigger Celery task to generate products and sales orders from project.

        This is called automatically after project creation to convert
        project requests into sales orders.
        """
        try:
            from ai_agents.tasks import generate_product_order_from_project_task

            # Trigger async Celery task (non-blocking)
            await sync_to_async(generate_product_order_from_project_task.delay)(project_id)

            print(f"✅ Product order generation task queued for project {project_id}")

        except Exception as e:
            # Don't fail the entire project creation if order generation fails
            print(f"⚠️ Failed to queue product order generation: {e}")
            traceback.print_exc()

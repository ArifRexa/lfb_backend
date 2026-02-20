"""
Business Assistant Consumer

WebSocket consumer for the multi-agent business automation assistant.
Handles routing, status streaming, HITL approvals, and message persistence.

Key Features:
- Consumer-controlled tool loop (no auto-execution of write tools)
- Editable approval forms for write operations
- DB-backed pending approvals (survive restarts/reconnections)
- Real-time status streaming (thinking, routing, complete)
- Message persistence to database
- Role-based access control
- Stop/cancel functionality
- Dynamic session creation (frontend connects without session_id)
- Unified agent interface: all agents use get_llm_decision / continue_with_tool_results

Connection Flow:
1. Frontend connects to ws://host/ws/ai/assistant/ (no session_id)
2. Backend creates a new session and sends session_created event with session_id
3. Frontend stores session_id for subsequent connections/messages
4. OR: Frontend connects to ws://host/ws/ai/assistant/{session_id}/ (existing session)
"""

import asyncio
import json
import logging
import uuid
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async
from langchain_core.messages import AIMessage, ToolMessage

from user.constants import UserRoleChoices
from ai_agents.session.business_manager import BusinessSessionManager
from ai_agents.agents.supervisor_agent import SupervisorAgent, AGENT_REGISTRY
from ai_agents.models import BusinessSession, BusinessMessage, BusinessOperation
from ai_agents.hitl import HITLManager

logger = logging.getLogger(__name__)

# Roles allowed to use the business assistant
ALLOWED_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
]

# Maximum iterations of the consumer tool loop to prevent infinite cycles
MAX_TOOL_LOOP_ITERATIONS = 10

# Keywords that indicate user wants to create a new project (fast-path detection)
PROJECT_CREATION_KEYWORDS = [
    "create a new project",
    "new project",
    "create project",
    "start a project",
    "start new project",
    "i want to create a project",
    "i want to order",
    "place an order",
    "start a new order",
    "new order",
    "create an order",
]


class BusinessAssistantConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for business automation assistant.

    Architecture: Consumer-Controlled Tool Loop with Domain Agents
    ==============================================================

    The supervisor is routing-only (zero tools). Domain agents own their tools.

    Flow:
    1. Message arrives
    2. If active_agent is set -> delegate to that agent
    3. Otherwise -> supervisor routes to correct agent
    4. Consumer runs unified tool loop for any agent:
       - read-only tools: auto-execute
       - write tools: HITL approval
       - "done" signal: return to supervisor
       - "text" response: finalize
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session_id: str | None = None
        self.session_manager: BusinessSessionManager | None = None
        self.supervisor: SupervisorAgent | None = None
        self.active_agent = None  # Currently active domain agent (has tools)
        self.hitl_manager: HITLManager | None = None
        self.user = None
        self._cancelled: bool = False
        self._processing: bool = False
        self._is_new_session: bool = False
        self._reroute_depth: int = 0
        self._cached_user_context: list | None = None
        self._pending_email_list: dict | None = None  # Set by email list tools, consumed in _finalize_response

    # -------------------------------------------------------------------------
    # Connection Lifecycle
    # -------------------------------------------------------------------------

    async def connect(self):
        """
        Handle WebSocket connection.

        Supports two connection modes:
        1. New session: ws://host/ws/ai/assistant/ or ws://host/ws/ai/assistant/new/
           - Backend generates session_id and sends session_created event
        2. Existing session: ws://host/ws/ai/assistant/{session_id}/
           - Backend loads existing session and restores state
        """
        url_session_id = self.scope["url_route"]["kwargs"].get("session_id", "")
        self.user = self.scope.get("user")

        # Auth check
        if not self.user or not self.user.is_authenticated:
            await self.close(code=4001)
            return

        # Role check
        if not await self._has_permission():
            await self.close(code=4003)
            return

        # Determine if this is a new session or existing one
        if not url_session_id or url_session_id == "new":
            self.session_id = str(uuid.uuid4())
            self._is_new_session = True
        else:
            existing_session = await self._get_existing_session(url_session_id)
            if existing_session:
                if existing_session.is_deleted:
                    await self.accept()
                    await self._send_error("This chat session has been deleted")
                    await self.close(code=4004)
                    return
                self.session_id = url_session_id
                self._is_new_session = False
            else:
                self.session_id = url_session_id
                self._is_new_session = True

        # Initialize managers and supervisor
        self.session_manager = BusinessSessionManager(self.session_id)
        self.supervisor = SupervisorAgent()
        self.hitl_manager = HITLManager()

        await self.accept()

        if self._is_new_session:
            await self._send_session_created()
            state = await self._load_state()
            await self._send_greeting()
        else:
            state = await self._load_state()
            messages = state.get("messages", [])

            if messages:
                await self._send_message_history(messages)
                await self._resend_pending_approvals()
            else:
                await self._send_greeting()

    async def _get_existing_session(self, session_id: str) -> BusinessSession | None:
        """Check if session exists and user has access."""
        try:
            session = await sync_to_async(
                BusinessSession.objects.filter(session_id=session_id)
                .select_related("user")
                .first
            )()

            if not session:
                return None

            user_role = await sync_to_async(lambda: self.user.role)()
            if session.user_id == self.user.id or user_role in [
                UserRoleChoices.SUPER_ADMIN,
                UserRoleChoices.ADMIN,
                UserRoleChoices.OWNER,
                UserRoleChoices.PROJECT_MANAGER,
            ]:
                return session

            return None
        except Exception as e:
            logger.error("Error fetching session %s: %s", session_id, e)
            return None

    async def _send_session_created(self):
        """Send session_created event with session_id to frontend."""
        await self.send(
            json.dumps(
                {
                    "type": "session_created",
                    "session_id": self.session_id,
                }
            )
        )

    async def disconnect(self, close_code):
        """Handle disconnection."""
        if self.session_manager and self.session_manager.session:
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="system",
                tool_input={"event": "disconnected", "code": close_code},
            )
            await self._save_session_summary()

    MAX_SESSION_SUMMARIES = 10

    async def _save_session_summary(self):
        """Save a brief summary of topics discussed to UserContext for cross-session memory."""
        if (
            not self.user
            or not self.session_manager
            or not self.session_manager.session
        ):
            return

        try:
            session = self.session_manager.session

            user_messages = await sync_to_async(
                lambda: list(
                    BusinessMessage.objects.filter(
                        session=session, role=BusinessMessage.Role.USER
                    )
                    .order_by("sequence_number")
                    .values_list("content", flat=True)[:10]
                )
            )()

            if len(user_messages) < 2:
                return

            topics = []
            for msg in user_messages:
                line = msg.strip().split("\n")[0][:80]
                if line:
                    topics.append(line)

            summary = {
                "session_id": self.session_id,
                "title": session.title or topics[0] if topics else "Untitled",
                "topics": topics[:5],
                "date": session.last_activity_at.isoformat()
                if session.last_activity_at
                else None,
            }

            from ai_agents.services.user_context_service import UserContextService

            service = UserContextService(self.user.id)

            existing = await sync_to_async(service.get_value)("session_summaries", [])
            if not isinstance(existing, list):
                existing = []

            # Avoid duplicate entries for same session
            existing = [s for s in existing if s.get("session_id") != self.session_id]
            existing.append(summary)

            # Keep only recent summaries
            existing = existing[-self.MAX_SESSION_SUMMARIES :]

            await sync_to_async(service.set_value)("session_summaries", existing)
        except Exception as e:
            logger.error("Failed to save session summary: %s", e)

    # -------------------------------------------------------------------------
    # Message Handling
    # -------------------------------------------------------------------------

    async def receive(self, text_data):
        """Handle incoming messages."""
        try:
            data = json.loads(text_data)
            message_type = data.get("type", "message")

            if message_type == "stop":
                await self._handle_stop(data)
                return

            if message_type == "approval":
                await self._handle_approval(data)
                return

            if message_type == "upload_complete":
                await self._send_response(
                    "Files uploaded successfully! I've attached them to your project. Is there anything else you'd like to do?",
                    agent="system",
                )
                await self._send_status("complete")
                return

            content = self._extract_content(data, message_type)

            if content:
                await self._handle_message(content)

        except json.JSONDecodeError:
            await self._send_error("Invalid message format")
        except Exception as e:
            logger.error("Error in receive: %s", e, exc_info=True)
            await self._send_error(str(e))

    def _is_project_creation_intent(self, message: str) -> bool:
        """Fast-path detection for project creation intent."""
        message_lower = message.lower().strip()
        for keyword in PROJECT_CREATION_KEYWORDS:
            if keyword in message_lower:
                return True
        return False

    def _extract_content(self, data: dict, message_type: str) -> str:
        """Extract message content based on type."""
        if message_type == "message":
            return data.get("content", "").strip()
        elif message_type == "choice":
            return data.get("label", data.get("value", ""))
        elif message_type == "multi_select":
            values = data.get("values", [])
            labels = [v.get("label", v.get("value", "")) for v in values]
            return ", ".join(labels)
        elif message_type == "form":
            form_data = data.get("data", {})
            return "\n".join(f"{k}: {v}" for k, v in form_data.items())
        elif message_type == "confirmation":
            return "Yes" if data.get("confirmed") else "No"
        return ""

    # -------------------------------------------------------------------------
    # Consumer-Controlled Tool Loop
    # -------------------------------------------------------------------------

    async def _handle_message(self, user_message: str):
        """
        Process user message through the consumer-controlled tool loop.

        Flow:
        1. Check for pending approvals (block new messages if any)
        2. If active domain agent -> delegate directly
        3. If project creation intent -> fast-path route
        4. Otherwise -> supervisor routes to correct agent
        5. Enter unified tool loop
        """
        self._cancelled = False
        self._processing = True
        self._reroute_depth = 0
        self._pending_email_list = None

        try:
            # Guard: block new messages while approvals are pending
            pending = await sync_to_async(self.session_manager.get_pending_approvals)()
            if pending:
                await self._send_response(
                    "Please resolve the pending approval(s) before sending a new message.",
                    agent="system",
                )
                return

            await self._send_status("thinking")

            # Save user message
            await sync_to_async(self.session_manager.save_message)(
                role="user",
                content=user_message,
            )

            if self._cancelled:
                return

            # Load current state
            state = await self._load_state()
            current_agent_name = state.get("current_agent", "supervisor")

            if self._cancelled:
                return

            # If a domain agent is active, delegate directly
            if (
                current_agent_name != "supervisor"
                and current_agent_name in AGENT_REGISTRY
            ):
                logger.debug("Continuing with active agent: %s", current_agent_name)
                self.active_agent = await sync_to_async(self.supervisor.get_agent)(
                    current_agent_name
                )
                if self.active_agent:
                    decision = await sync_to_async(self.active_agent.get_llm_decision)(
                        user_message, state
                    )
                    await self._tool_loop(decision, current_agent_name)
                    return
                else:
                    # Agent failed to load - reset to supervisor
                    await sync_to_async(self.session_manager.update_current_agent)(
                        "supervisor"
                    )

            # Fast-path: project creation intent
            if self._is_project_creation_intent(user_message):
                logger.debug(
                    "Project creation intent detected - routing to project_creation"
                )
                await self._route_to_agent("project_creation", user_message, state)
                return

            # Ask supervisor to route
            logger.debug("Routing via supervisor: %s...", user_message[:50])
            decision = await sync_to_async(self.supervisor.get_llm_decision)(
                user_message, state
            )

            response_type = decision["response_type"]

            if response_type == "route":
                route_to = decision["route_to"]
                await self._route_to_agent(route_to, user_message, state)
            elif response_type == "text":
                # Supervisor responded directly (greeting, general chat)
                await self._finalize_response(decision, agent_name="supervisor")
            else:
                # Supervisor should never return tool_calls (it has no tools)
                logger.warning("Unexpected supervisor response_type: %s", response_type)
                await self._finalize_response(decision, agent_name="supervisor")

        except Exception as e:
            if not self._cancelled:
                logger.error("Error processing message: %s", e, exc_info=True)
                await self._send_error(f"Error processing message: {str(e)}")
                await self._send_status("error")
        finally:
            self._processing = False

    async def _route_to_agent(self, agent_name: str, user_message: str, state: dict):
        """
        Route to a domain agent and enter its tool loop.

        1. Load the agent
        2. Update current_agent in session
        3. Call agent.get_llm_decision()
        4. Enter _tool_loop()
        """
        await self._send_status("routing", agent=agent_name)

        self.active_agent = await sync_to_async(self.supervisor.get_agent)(agent_name)
        if not self.active_agent:
            await self._send_error(f"Agent '{agent_name}' not available")
            await self._send_status("error")
            return

        # Update current_agent in DB
        await sync_to_async(self.session_manager.update_current_agent)(agent_name)

        # Call the domain agent
        decision = await sync_to_async(self.active_agent.get_llm_decision)(
            user_message, state
        )

        # Enter the tool loop
        await self._tool_loop(decision, agent_name)

    async def _tool_loop(self, decision: dict, agent_name: str):
        """
        Unified tool loop that works with any agent.

        Handles:
        - "done" -> return to supervisor (_handle_agent_done)
        - "text" -> finalize response
        - "route" -> re-route (shouldn't happen from domain agents)
        - "tool_calls" -> classify read/write, execute, loop
        """
        for iteration in range(MAX_TOOL_LOOP_ITERATIONS):
            if self._cancelled:
                return

            response_type = decision["response_type"]

            # --- Agent done: return to supervisor ---
            if response_type == "done" or decision.get("done"):
                await self._handle_agent_done(decision, agent_name)
                return

            # --- Text response: done ---
            if response_type == "text":
                await self._finalize_response(decision, agent_name=agent_name)
                return

            # --- Route (from supervisor or domain agent signaling wrong domain) ---
            if response_type == "route":
                route_to = decision.get("route_to")
                if route_to:
                    user_message = self._get_last_user_message(
                        decision.get("state", {})
                    )
                    await self._route_to_agent(
                        route_to, user_message, decision.get("state", {})
                    )
                return

            # --- Tool calls: classify and handle ---
            if response_type == "tool_calls":
                tool_calls = decision["tool_calls"]
                state = decision["state"]

                # Classify into read vs write
                read_calls = []
                write_calls = []
                for tc in tool_calls:
                    tool_name = tc["name"]
                    tool_args = tc.get("args", {})
                    if self.hitl_manager.needs_approval(tool_name, tool_args):
                        write_calls.append(tc)
                    else:
                        read_calls.append(tc)

                # Auto-execute read-only tools
                read_results = []
                for tc in read_calls:
                    result = await self._execute_tool(tc["name"], tc["args"])
                    read_results.append(
                        ToolMessage(
                            content=json.dumps(result)
                            if isinstance(result, dict)
                            else str(result),
                            tool_call_id=tc["id"],
                        )
                    )
                    if tc["name"] == "remember_preference":
                        self._cached_user_context = None

                    # Capture email list results for consumer-side interactive rendering
                    if (
                        tc["name"] in self._EMAIL_LIST_TOOLS
                        and isinstance(result, dict)
                        and result.get("emails")
                    ):
                        self._pending_email_list = self._build_email_list_interactive(
                            result, tc["name"]
                        )

                # Extract and persist focus context updates from tool results
                if read_results:
                    await self._process_context_updates(read_results, agent_name)

                # If write tools exist: send approval forms and wait
                if write_calls:
                    await self._request_approvals(
                        write_calls=write_calls,
                        read_results=read_results,
                        decision=decision,
                        agent_name=agent_name,
                    )
                    return

                # Only read tools: feed results back to the active agent and loop
                if read_results:
                    decision = await sync_to_async(
                        self.active_agent.continue_with_tool_results
                    )(read_results, state)
                    continue

            # Unexpected response type
            logger.warning("Unexpected response_type: %s", response_type)
            await self._send_status("complete")
            return

        # Max iterations reached
        logger.warning(
            "Max tool loop iterations (%d) reached", MAX_TOOL_LOOP_ITERATIONS
        )
        ai_message = decision.get("ai_message")
        if ai_message and ai_message.content:
            await self._finalize_response(decision, agent_name=agent_name)
        else:
            await self._send_response(
                "I made several queries but couldn't complete the request. Could you try rephrasing?",
                agent=agent_name,
            )
            await self._send_status("complete")

    async def _handle_agent_done(self, decision: dict, agent_name: str):
        """
        Handle an agent signaling it's done (returning to supervisor).

        1. Save done_data to agent_context
        2. If project_creation conversation_complete -> create project in DB
        3. Reset current_agent to supervisor
        4. Clear active_agent
        5. If wrong_domain: auto-reroute through supervisor (user doesn't repeat)
        6. Otherwise: send the final message
        """
        done_data = decision.get("done_data", {})
        done_reason = decision.get("done_reason", "completed")

        logger.info("Agent '%s' done: %s", agent_name, done_reason)

        # For project creation: create the project in the database before
        # clearing the active agent (we need its LLM for extraction).
        if agent_name == "project_creation" and done_reason == "conversation_complete":
            project_result = await self._create_project_from_conversation(decision)
            if project_result:
                done_data["project_id"] = project_result["project_id"]
                done_data["project_code"] = project_result["project_code"]
                done_data["project_created"] = True
                done_reason = "project_created"

        # Save done_data to agent_context, preserving focus from previous context
        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        existing_context = metadata.get("agent_context", {}) if metadata else {}
        agent_context = done_data.copy()
        agent_context["last_agent"] = agent_name
        agent_context["done_reason"] = done_reason
        # Preserve focus context across agent switches
        if "focus" in existing_context and "focus" not in agent_context:
            agent_context["focus"] = existing_context["focus"]
        await sync_to_async(self.session_manager.update_metadata)(
            agent_context=agent_context,
        )

        # Reset to supervisor
        await sync_to_async(self.session_manager.update_current_agent)("supervisor")
        self.active_agent = None

        # Auto-reroute: if the agent said "wrong_domain", transparently re-run
        # the user's message through the supervisor so the user doesn't have to
        # repeat themselves. Depth limit prevents infinite reroute loops.
        if done_reason == "wrong_domain" and self._reroute_depth < 2:
            self._reroute_depth += 1
            state = await self._load_state()
            user_message = self._get_last_user_message(state)

            if user_message and not self._cancelled:
                logger.debug(
                    "Auto-rerouting after wrong_domain (depth=%d): %s...",
                    self._reroute_depth,
                    user_message[:50],
                )
                await self._send_status("routing")

                supervisor_decision = await sync_to_async(
                    self.supervisor.get_llm_decision
                )(user_message, state)

                if supervisor_decision["response_type"] == "route":
                    route_to = supervisor_decision["route_to"]
                    await self._route_to_agent(route_to, user_message, state)
                    return
                elif supervisor_decision["response_type"] == "text":
                    # Supervisor chose to respond directly (e.g. unclear intent)
                    await self._finalize_response(
                        supervisor_decision, agent_name="supervisor"
                    )
                    return

        # Normal done: send the final message from the agent
        await self._finalize_response(decision, agent_name=agent_name)

        # After project creation, send project_created event and upload prompt
        if done_reason == "project_created" and done_data.get("project_id"):
            await self.send(
                json.dumps(
                    {
                        "type": "project_created",
                        "project_id": done_data["project_id"],
                        "project_code": done_data.get("project_code"),
                    }
                )
            )
            await self.send(
                json.dumps(
                    {
                        "type": "upload_prompt",
                        "project_id": done_data["project_id"],
                        "content_type": "project.project",
                        "message": "Would you like to upload any reference files or images for this project?",
                    }
                )
            )

    async def _create_project_from_conversation(self, decision: dict) -> dict | None:
        """
        Create a project in the database from the completed conversation.

        Called when the project_creation agent signals conversation_complete.
        Uses ProjectCreationService for extraction and DB persistence.

        Returns:
            dict with project_id and project_code, or None on failure.
        """
        try:
            await self._send_status("creating_project")

            # Get the LLM from the active agent's inner agent
            llm = None
            if self.active_agent and hasattr(self.active_agent, "_inner"):
                llm = self.active_agent._inner.llm
            elif self.active_agent and hasattr(self.active_agent, "llm"):
                llm = self.active_agent.llm

            if not llm:
                # Fallback: create a new LLM instance
                from langchain_openai import ChatOpenAI
                from django.conf import settings

                llm = ChatOpenAI(
                    model="gpt-4o-mini",
                    temperature=0.1,
                    max_tokens=4000,
                    api_key=settings.OPENAI_API_KEY,
                )

            # Get conversation messages from the decision state
            state = decision.get("state", {})
            messages = state.get("messages", [])

            if not messages:
                # Fallback: load from session
                loaded_state = await self._load_state()
                messages = loaded_state.get("messages", [])

            if not messages:
                logger.warning("No messages found for project creation")
                return None

            from ai_agents.services.project_creator import ProjectCreationService

            service = ProjectCreationService(llm)
            result = await sync_to_async(service.create_from_conversation)(
                messages=messages,
                user=self.user,
                client_id=None,  # Optional: can be set if client was selected
            )

            logger.info(
                "Project created: %s (ID: %s)",
                result["project_code"],
                result["project_id"],
            )
            return result

        except Exception as e:
            logger.error("Error creating project: %s", e, exc_info=True)
            await self._send_error(
                f"Project conversation completed but failed to save: {str(e)}"
            )
            return None

    async def _process_context_updates(
        self, tool_results: list[ToolMessage], agent_name: str
    ):
        """
        Scan tool results for _context_update keys and persist to agent_context["focus"].

        Called after tool execution, before feeding results back to the agent.
        This enables shared focus context across all agents without extra LLM calls.
        """
        from ai_agents.context.focus import merge_context_update

        metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
        agent_context = (metadata or {}).get("agent_context", {})
        current_focus = agent_context.get("focus", {})
        any_update = False

        for result in tool_results:
            try:
                content = result.content
                if isinstance(content, str):
                    data = json.loads(content)
                elif isinstance(content, dict):
                    data = content
                else:
                    continue

                update = data.get("_context_update") if isinstance(data, dict) else None
                if update and isinstance(update, dict):
                    current_focus = merge_context_update(
                        current_focus, update, updated_by=agent_name
                    )
                    any_update = True
            except (json.JSONDecodeError, AttributeError):
                continue

        if any_update:
            agent_context["focus"] = current_focus
            await sync_to_async(self.session_manager.update_metadata)(
                agent_context=agent_context,
            )

    async def _request_approvals(
        self,
        write_calls: list[dict],
        read_results: list[ToolMessage],
        decision: dict,
        agent_name: str = "supervisor",
    ):
        """
        Create DB-backed pending approvals and send editable forms to frontend.
        """
        session = self.session_manager.session

        # Serialize read results for storage
        serialized_read_results = []
        for rm in read_results:
            serialized_read_results.append(
                {
                    "content": rm.content,
                    "tool_call_id": rm.tool_call_id,
                }
            )

        pending_ids = []

        for tc in write_calls:
            tool_name = tc["name"]
            tool_args = tc["args"]
            tool_call_id = tc["id"]

            # Create DB record with agent_name
            operation = await sync_to_async(self.hitl_manager.create_pending_db)(
                session=session,
                tool_name=tool_name,
                tool_args=tool_args,
                tool_call_id=tool_call_id,
                agent_name=agent_name,
            )
            pending_ids.append(operation.id)

            editable_fields, read_only_fields = (
                self.hitl_manager.generate_editable_fields(tool_name, tool_args)
            )
            summary = self.hitl_manager.generate_summary(tool_name, tool_args)

            await self.send(
                json.dumps(
                    {
                        "type": "approval_request",
                        "approval_id": str(operation.id),
                        "tool_name": tool_name,
                        "tool_call_id": tool_call_id,
                        "summary": summary,
                        "editable_fields": editable_fields,
                        "read_only_fields": read_only_fields,
                        "agent": agent_name,
                    }
                )
            )

        # Serialize the AIMessage's tool_calls so we can reconstruct it on resume.
        # Without this, the AIMessage with tool_calls is lost (only in memory),
        # and resume would call the LLM without the tool call context, causing
        # it to make duplicate tool calls.
        ai_message = decision.get("ai_message")
        serialized_ai_tool_calls = []
        if ai_message and hasattr(ai_message, "tool_calls") and ai_message.tool_calls:
            for tc in ai_message.tool_calls:
                serialized_ai_tool_calls.append(
                    {
                        "name": tc["name"],
                        "args": tc["args"],
                        "id": tc["id"],
                    }
                )

        # Store resumption context
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={
                "read_results": serialized_read_results,
                "pending_ids": pending_ids,
                "has_pending_tools": True,
                "agent_name": agent_name,
                "ai_tool_calls": serialized_ai_tool_calls,
                "ai_content": ai_message.content if ai_message else "",
            }
        )

        await self._send_status("awaiting_approval")

    # -------------------------------------------------------------------------
    # Approval Handling
    # -------------------------------------------------------------------------

    async def _handle_approval(self, data: dict):
        """Handle user's approval/rejection response."""
        approval_id = data.get("approval_id")
        approved = data.get("approved", False)
        edited_args = data.get("edited_args")
        reason = data.get("reason", "")

        if not approval_id:
            await self._send_error("Missing approval_id")
            return

        try:
            approval_id_int = int(approval_id)
        except (ValueError, TypeError):
            await self._send_error("Invalid approval_id")
            return

        operation = await sync_to_async(self.session_manager.resolve_approval)(
            operation_id=approval_id_int,
            approved=approved,
            user=self.user,
            edited_args=edited_args,
            reason=reason,
        )

        if not operation:
            await self._send_error("Approval request not found or already resolved")
            return

        if approved:
            await self._send_status("executing", tool=operation.tool_name)

            final_args = dict(operation.tool_input)
            tool_call_id = final_args.pop("_tool_call_id", "")

            result = await self._execute_tool(operation.tool_name, final_args)

            await sync_to_async(self.session_manager.complete_operation)(
                operation=operation,
                tool_output=result
                if isinstance(result, dict)
                else {"result": str(result)},
                success=True,
            )

            tool_result_msg = ToolMessage(
                content=json.dumps(result) if isinstance(result, dict) else str(result),
                tool_call_id=tool_call_id,
            )

            await self._resume_after_approval(tool_result_msg)

        else:
            tool_input = dict(operation.tool_input)
            tool_call_id = tool_input.pop("_tool_call_id", "")

            rejection_msg = ToolMessage(
                content=json.dumps({"rejected": True, "reason": reason}),
                tool_call_id=tool_call_id,
            )

            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.APPROVAL_RESPONSE,
                agent_name="user",
                tool_name=operation.tool_name,
                tool_input={"rejected": True, "reason": reason},
                success=True,
            )

            await self._resume_after_approval(rejection_msg)

    async def _resume_after_approval(self, new_tool_result: ToolMessage):
        """
        Check if all approvals are resolved. If so, collect all results
        and re-enter the tool loop with the correct agent.
        """
        remaining = await sync_to_async(self.session_manager.get_pending_approvals)()
        if remaining:
            await self._send_status("awaiting_approval")
            return

        self._processing = True
        try:
            await self._send_status("thinking")

            # Load resumption context
            session = self.session_manager.session
            metadata = await sync_to_async(lambda: session.metadata)()
            pending_context = metadata.get("_pending_context", {})

            # Determine which agent to resume with
            agent_name = pending_context.get("agent_name", "supervisor")

            # Load the correct agent
            if agent_name != "supervisor" and agent_name in AGENT_REGISTRY:
                self.active_agent = await sync_to_async(self.supervisor.get_agent)(
                    agent_name
                )
            else:
                self.active_agent = None

            # Rebuild read results
            all_tool_results = []
            for sr in pending_context.get("read_results", []):
                all_tool_results.append(
                    ToolMessage(
                        content=sr["content"],
                        tool_call_id=sr["tool_call_id"],
                    )
                )

            # Collect results from resolved operations
            resolved_ops = await sync_to_async(list)(
                BusinessOperation.objects.filter(
                    session=session,
                    operation_type=BusinessOperation.OperationType.APPROVAL_REQUEST,
                    approval_status__in=[
                        BusinessOperation.ApprovalStatus.APPROVED,
                        BusinessOperation.ApprovalStatus.REJECTED,
                    ],
                    id__in=pending_context.get("pending_ids", []),
                )
            )

            for op in resolved_ops:
                tool_input = dict(op.tool_input)
                tool_call_id = tool_input.pop("_tool_call_id", "")

                if op.approval_status == BusinessOperation.ApprovalStatus.APPROVED:
                    content = json.dumps(op.tool_output) if op.tool_output else "{}"
                else:
                    content = json.dumps(
                        {
                            "rejected": True,
                            "reason": op.error_message,
                        }
                    )

                all_tool_results.append(
                    ToolMessage(
                        content=content,
                        tool_call_id=tool_call_id,
                    )
                )

            # Extract and persist focus context updates from approval results
            if all_tool_results:
                await self._process_context_updates(all_tool_results, agent_name)

            # Clear pending context
            await sync_to_async(self.session_manager.update_metadata)(
                _pending_context={},
            )

            # Load state and continue with the correct agent
            state = await self._load_state()

            # Reconstruct the AIMessage with tool_calls from pending context.
            # load_state() strips tool_calls from historical AIMessages, so
            # without this the ToolMessages would be orphaned and dropped by
            # sanitize_messages, causing the LLM to re-issue the same tool call.
            ai_tool_calls = pending_context.get("ai_tool_calls", [])
            ai_content = pending_context.get("ai_content", "")
            if ai_tool_calls:
                reconstructed_ai_msg = AIMessage(
                    content=ai_content,
                    tool_calls=ai_tool_calls,
                )
                state["messages"].append(reconstructed_ai_msg)

            if self.active_agent:
                decision = await sync_to_async(
                    self.active_agent.continue_with_tool_results
                )(all_tool_results, state)
                await self._tool_loop(decision, agent_name)
            else:
                # Fallback: shouldn't happen, but handle gracefully
                await self._send_response(
                    "Operation completed. How can I help you next?",
                    agent="supervisor",
                )
                await self._send_status("complete")

        except Exception as e:
            logger.error("Error resuming after approval: %s", e, exc_info=True)
            await self._send_error(f"Error resuming after approval: {str(e)}")
            await self._send_status("error")
        finally:
            self._processing = False

    # -------------------------------------------------------------------------
    # Tool Execution
    # -------------------------------------------------------------------------

    TOOL_TIMEOUT_SECONDS = 30
    USER_CONTEXT_TOOLS = {"remember_preference"}
    _EMAIL_LIST_TOOLS = frozenset(
        {"search_emails", "get_emails_by_project", "get_emails_by_client", "get_recent_emails"}
    )

    async def _execute_tool(self, name: str, args: dict):
        """Execute a tool by name via the active agent's tool registry."""
        tool = None
        if self.active_agent:
            tool = self.active_agent.get_tool_by_name(name)

        if not tool:
            return {"error": f"Tool '{name}' not found"}

        if name in self.USER_CONTEXT_TOOLS and self.user:
            args = {**args, "user_id": self.user.id}

        try:
            result = await asyncio.wait_for(
                sync_to_async(tool._run)(**args),
                timeout=self.TOOL_TIMEOUT_SECONDS,
            )
            return result
        except asyncio.TimeoutError:
            logger.error(
                "Tool '%s' timed out after %ds", name, self.TOOL_TIMEOUT_SECONDS
            )
            return {"error": f"Tool '{name}' timed out"}
        except Exception as e:
            return {"error": str(e)}

    def _build_email_list_interactive(self, tool_result: dict, tool_name: str) -> dict:
        """
        Build an email_list interactive payload from a raw tool result dict.

        Called when email list tools (search_emails, get_recent_emails, etc.) return
        results, so the consumer can render the interactive UI directly without relying
        on the LLM to copy and format potentially large JSON (which gets truncated).
        """
        _TOOL_TITLES = {
            "search_emails": "Email Search Results",
            "get_emails_by_project": "Project Emails",
            "get_emails_by_client": "Client Emails",
            "get_recent_emails": "Recent Emails",
        }
        emails = tool_result.get("emails", [])
        total = tool_result.get("total", len(emails))
        title = tool_result.get("title") or _TOOL_TITLES.get(tool_name, "Emails")

        return {
            "type": "email_list",
            "title": title,
            "total": total,
            "showing": len(emails),
            "emails": emails,
        }

    # -------------------------------------------------------------------------
    # Response Finalization
    # -------------------------------------------------------------------------

    async def _finalize_response(self, decision: dict, agent_name: str = "supervisor"):
        """Save assistant text response and send to user."""
        ai_message = decision["ai_message"]
        content = ai_message.content if hasattr(ai_message, "content") else ""

        if not content:
            content = "I'm not sure how to respond to that."

        # Save to database
        await sync_to_async(self.session_manager.save_message)(
            role="assistant",
            content=content,
            agent_name=agent_name,
        )

        # Consumer-side email list: bypasses LLM JSON formatting entirely,
        # preventing token-truncation failures on large result sets.
        if self._pending_email_list:
            interactive_data = self._pending_email_list
            self._pending_email_list = None
            # Only include a brief intro sentence — NOT the full markdown list the
            # LLM may have written, which would duplicate the card display.
            first_line = content.split("\n")[0].strip() if content else ""
            if first_line and len(first_line) < 200 and not any(
                c in first_line for c in ["**Subject:**", "1.", "- "]
            ):
                interactive_data["text_before"] = first_line
            await self.send(
                json.dumps({"type": "interactive", "data": interactive_data})
            )
            await self._send_status("complete")
            return

        # Parse for interactive UI elements (choice, form, confirmation, etc.)
        cleaned_text, interactive_data = self._parse_interactive_message(content)

        if interactive_data:
            if cleaned_text:
                interactive_data["text_before"] = cleaned_text

            await self.send(
                json.dumps(
                    {
                        "type": "interactive",
                        "data": interactive_data,
                    }
                )
            )
        else:
            await self._send_response(content, agent=agent_name)

        await self._send_status("complete")

    def _get_last_user_message(self, state: dict) -> str:
        """Extract last user message from state."""
        from langchain_core.messages import HumanMessage

        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, HumanMessage):
                return msg.content
        return ""

    def _parse_interactive_message(self, content: str) -> tuple[str, dict | None]:
        """
        Parse agent response for interactive UI structures.

        Returns:
            (cleaned_text, interactive_message_dict or None)
        """
        import re

        json_block_pattern = r"```json\s*\n(.*?)\n\s*```"
        matches = re.findall(json_block_pattern, content, re.DOTALL)

        if matches:
            try:
                interactive_data = json.loads(matches[0])

                if interactive_data.get("type") in [
                    "choice",
                    "multi_select",
                    "form",
                    "confirmation",
                    "email_list",
                ]:
                    cleaned_content = re.sub(
                        json_block_pattern, "", content, count=1, flags=re.DOTALL
                    )
                    cleaned_content = re.sub(
                        r"\n*\s*(Please select.*?[!.]|Which.*?would you like.*?[!.])\s*$",
                        "",
                        cleaned_content,
                        flags=re.IGNORECASE,
                    )
                    cleaned_content = cleaned_content.strip()
                    return cleaned_content, interactive_data

            except Exception as e:
                logger.debug("Failed to parse interactive message JSON: %s", e)

        return content, None

    # -------------------------------------------------------------------------
    # State Management
    # -------------------------------------------------------------------------

    async def _load_state(self) -> dict:
        """Load state from database."""
        state = await sync_to_async(self.session_manager.load_state)(self.user)

        if self.session_manager.session:
            metadata = await sync_to_async(
                lambda: self.session_manager.session.metadata
            )()
            if metadata and "agent_context" in metadata:
                state["agent_context"] = metadata["agent_context"]

        if self._cached_user_context is None and self.user:
            from ai_agents.services.user_context_service import UserContextService

            context_service = UserContextService(self.user.id)
            self._cached_user_context = await sync_to_async(
                context_service.get_context_for_ai
            )()

        state["user_context"] = self._cached_user_context or []
        return state

    async def _has_permission(self) -> bool:
        """Check if user has permission to use assistant."""
        user_role = await sync_to_async(lambda: self.user.role)()
        return user_role in ALLOWED_ROLES

    # -------------------------------------------------------------------------
    # WebSocket Messaging
    # -------------------------------------------------------------------------

    async def _send_status(self, status: str, **kwargs):
        """Send status update to client."""
        await self.send(
            json.dumps(
                {
                    "type": "status",
                    "status": status,
                    **kwargs,
                }
            )
        )

    async def _send_response(self, content: str, agent: str = "supervisor"):
        """Send assistant response to client."""
        await self.send(
            json.dumps(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": content,
                    "agent": agent,
                }
            )
        )

    async def _send_error(self, message: str):
        """Send error message to client."""
        await self.send(
            json.dumps(
                {
                    "type": "error",
                    "message": message,
                }
            )
        )

    async def _send_greeting(self):
        """Send initial greeting."""
        greeting = self.supervisor.generate_greeting()

        await sync_to_async(self.session_manager.save_message)(
            role="assistant",
            content=greeting,
            agent_name="supervisor",
        )

        await self._send_response(greeting, agent="supervisor")

    async def _send_message_history(self, messages: list):
        """Send message history for reconnection."""
        history = []
        for m in messages:
            role = "assistant"
            if hasattr(m, "type"):
                if m.type == "human":
                    role = "user"
                elif m.type == "system":
                    continue

            content = m.content if hasattr(m, "content") else str(m)
            if content:
                history.append({"role": role, "content": content})

        if history:
            await self.send(
                json.dumps(
                    {
                        "type": "history",
                        "messages": history,
                    }
                )
            )

    async def _resend_pending_approvals(self):
        """Re-send pending approval forms on reconnection."""
        pending_ops = await sync_to_async(self.session_manager.get_pending_approvals)()

        for operation in pending_ops:
            tool_input = dict(operation.tool_input)
            tool_call_id = tool_input.pop("_tool_call_id", "")
            tool_name = operation.tool_name
            tool_args = tool_input

            editable_fields, read_only_fields = (
                self.hitl_manager.generate_editable_fields(tool_name, tool_args)
            )
            summary = self.hitl_manager.generate_summary(tool_name, tool_args)

            await self.send(
                json.dumps(
                    {
                        "type": "approval_request",
                        "approval_id": str(operation.id),
                        "tool_name": tool_name,
                        "tool_call_id": tool_call_id,
                        "summary": summary,
                        "editable_fields": editable_fields,
                        "read_only_fields": read_only_fields,
                        "agent": operation.agent_name,
                    }
                )
            )

        if pending_ops:
            await self._send_status("awaiting_approval")

    # -------------------------------------------------------------------------
    # Stop/Cancel Handling
    # -------------------------------------------------------------------------

    async def _handle_stop(self, data: dict):
        """Handle user's stop/cancel request."""
        reason = data.get("reason", "User requested stop")

        self._cancelled = True

        # Reject all pending approvals
        pending_ops = await sync_to_async(self.session_manager.get_pending_approvals)()
        for op in pending_ops:
            await sync_to_async(self.session_manager.resolve_approval)(
                operation_id=op.id,
                approved=False,
                user=self.user,
                reason="Cancelled by user",
            )

        # Clear pending context
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={},
        )

        # Reset to supervisor
        await sync_to_async(self.session_manager.update_current_agent)("supervisor")
        self.active_agent = None

        # Log
        if self.session_manager and self.session_manager.session:
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="user",
                tool_input={"action": "stop", "reason": reason},
            )

        await self._send_status("cancelled", reason=reason)

        await self._send_response(
            f"Stopped. {reason}\n\nWhat would you like to do instead?",
            agent="supervisor",
        )

        self._processing = False

    def is_cancelled(self) -> bool:
        """Check if execution should be cancelled."""
        return self._cancelled

    def is_processing(self) -> bool:
        """Check if currently processing a message."""
        return self._processing

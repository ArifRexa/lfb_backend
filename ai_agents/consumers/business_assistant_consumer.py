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

Connection Flow:
1. Frontend connects to ws://host/ws/ai/assistant/ (no session_id)
2. Backend creates a new session and sends session_created event with session_id
3. Frontend stores session_id for subsequent connections/messages
4. OR: Frontend connects to ws://host/ws/ai/assistant/{session_id}/ (existing session)
"""

import json
import traceback
import uuid
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async
from langchain_core.messages import AIMessage, ToolMessage

from user.constants import UserRoleChoices
from ai_agents.session.business_manager import BusinessSessionManager
from ai_agents.agents.supervisor_agent import SupervisorAgent
from ai_agents.models import BusinessSession, BusinessOperation
from ai_agents.hitl import HITLManager


# Roles allowed to use the business assistant
ALLOWED_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
]

# Maximum iterations of the consumer tool loop to prevent infinite cycles
MAX_TOOL_LOOP_ITERATIONS = 10


class BusinessAssistantConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for business automation assistant.

    Architecture: Consumer-Controlled Tool Loop
    =============================================

    Instead of letting LangGraph's ToolNode auto-execute all tools,
    the consumer intercepts tool calls and:

    1. Classifies each as read-only (auto-execute) or write (needs approval)
    2. Auto-executes read-only tools immediately
    3. Sends editable approval forms for write tools
    4. Waits for user approval/rejection
    5. Executes approved tools (with possibly edited args)
    6. Feeds all results back to the LLM
    7. Loops until the LLM returns a text response (no more tool calls)
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session_id: str | None = None
        self.session_manager: BusinessSessionManager | None = None
        self.agent: SupervisorAgent | None = None
        self.hitl_manager: HITLManager | None = None
        self.user = None
        self._cancelled: bool = False
        self._processing: bool = False
        self._is_new_session: bool = False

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
        # Get session_id from URL (may be empty, "new", or actual session_id)
        url_session_id = self.scope["url_route"]["kwargs"].get("session_id", "")
        self.user = self.scope.get("user")

        # Auth check
        if not self.user or not self.user.is_authenticated:
            await self.close(code=4001)  # Unauthorized
            return

        # Role check
        if not await self._has_permission():
            await self.close(code=4003)  # Forbidden
            return

        # Determine if this is a new session or existing one
        if not url_session_id or url_session_id == "new":
            # New session - generate UUID
            self.session_id = str(uuid.uuid4())
            self._is_new_session = True
        else:
            # Check if session exists and belongs to user (or user has access)
            existing_session = await self._get_existing_session(url_session_id)
            if existing_session:
                # Check if session is soft-deleted
                if existing_session.is_deleted:
                    await self.accept()
                    await self._send_error("This chat session has been deleted")
                    await self.close(code=4004)
                    return
                self.session_id = url_session_id
                self._is_new_session = False
            else:
                # Session doesn't exist - could be new with custom ID or invalid
                # Treat as new session with provided ID
                self.session_id = url_session_id
                self._is_new_session = True

        # Initialize managers and agent
        self.session_manager = BusinessSessionManager(self.session_id)
        self.agent = SupervisorAgent()
        self.hitl_manager = HITLManager()

        await self.accept()

        # For new sessions, send the session_id to frontend immediately
        if self._is_new_session:
            await self._send_session_created()
            # New session - send greeting
            state = await self._load_state()
            await self._send_greeting()
        else:
            # Existing session - load and restore state
            state = await self._load_state()
            messages = state.get("messages", [])

            if messages:
                # Reconnection - restore history
                await self._send_message_history(messages)
                # Re-send any pending approvals
                await self._resend_pending_approvals()
            else:
                # Session exists but no messages - send greeting
                await self._send_greeting()

    async def _get_existing_session(self, session_id: str) -> BusinessSession | None:
        """Check if session exists and user has access."""
        try:
            session = await sync_to_async(BusinessSession.objects.filter(
                session_id=session_id
            ).select_related("user").first)()

            if not session:
                return None

            # Check access: user owns the session or has manager role
            user_role = await sync_to_async(lambda: self.user.role)()
            if session.user_id == self.user.id or user_role in [
                UserRoleChoices.SUPER_ADMIN,
                UserRoleChoices.ADMIN,
                UserRoleChoices.OWNER,
                UserRoleChoices.PROJECT_MANAGER,
            ]:
                return session

            return None
        except Exception:
            return None

    async def _send_session_created(self):
        """Send session_created event with session_id to frontend."""
        await self.send(json.dumps({
            "type": "session_created",
            "session_id": self.session_id,
        }))

    async def disconnect(self, close_code):
        """Handle disconnection."""
        if self.session_manager and self.session_manager.session:
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="system",
                tool_input={"event": "disconnected", "code": close_code},
            )

    # -------------------------------------------------------------------------
    # Message Handling
    # -------------------------------------------------------------------------

    async def receive(self, text_data):
        """Handle incoming messages."""
        try:
            data = json.loads(text_data)
            message_type = data.get("type", "message")

            # Handle stop/cancel request
            if message_type == "stop":
                await self._handle_stop(data)
                return

            # Handle HITL approval responses
            if message_type == "approval":
                await self._handle_approval(data)
                return

            content = self._extract_content(data, message_type)

            if content:
                await self._handle_message(content)

        except json.JSONDecodeError:
            await self._send_error("Invalid message format")
        except Exception as e:
            traceback.print_exc()
            await self._send_error(str(e))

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
        2. Call agent.get_llm_decision() to get LLM's intent
        3. Classify tool calls as read-only vs write
        4. Auto-execute read tools, gate write tools behind approval
        5. If write tools: send approval forms, wait for user
        6. If only read tools: feed results back, loop
        7. If text response: send to user, done
        """
        self._cancelled = False
        self._processing = True

        try:
            # Guard: block new messages while approvals are pending
            pending = await sync_to_async(self.session_manager.get_pending_approvals)()
            if pending:
                await self._send_response(
                    "Please resolve the pending approval(s) before sending a new message.",
                    agent="system",
                )
                return

            # Send status: thinking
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

            # Check which agent is active
            current_agent = state.get("current_agent", "supervisor")
            if current_agent != "supervisor":
                await self._send_status("routing", agent=current_agent)

            if self._cancelled:
                return

            # Get LLM's first decision
            print(f"[consumer] Processing message: {user_message[:50]}...")
            decision = await sync_to_async(self.agent.get_llm_decision)(
                user_message, state
            )

            # Enter the tool loop
            await self._tool_loop(decision)

        except Exception as e:
            if not self._cancelled:
                traceback.print_exc()
                await self._send_error(f"Error processing message: {str(e)}")
                await self._send_status("error")
        finally:
            self._processing = False

    async def _tool_loop(self, decision: dict):
        """
        Consumer-controlled loop that processes LLM decisions.

        Iterates until the LLM returns a text response or routes to a sub-agent,
        handling read/write tool classification along the way.
        """
        for iteration in range(MAX_TOOL_LOOP_ITERATIONS):
            if self._cancelled:
                return

            response_type = decision["response_type"]

            # --- Text response: done ---
            if response_type == "text":
                await self._finalize_response(decision)
                return

            # --- Route to sub-agent: delegate ---
            if response_type == "route":
                await self._handle_route(decision)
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
                    if self.hitl_manager.needs_approval(tool_name):
                        write_calls.append(tc)
                    else:
                        read_calls.append(tc)

                # Auto-execute read-only tools
                read_results = []
                for tc in read_calls:
                    result = await self._execute_tool(tc["name"], tc["args"])
                    read_results.append(ToolMessage(
                        content=json.dumps(result) if isinstance(result, dict) else str(result),
                        tool_call_id=tc["id"],
                    ))

                # If write tools exist: send approval forms and wait
                if write_calls:
                    await self._request_approvals(
                        write_calls=write_calls,
                        read_results=read_results,
                        decision=decision,
                    )
                    # Exit loop - will resume when approvals are resolved
                    return

                # Only read tools: feed results back to LLM and loop
                if read_results:
                    decision = await sync_to_async(
                        self.agent.continue_with_tool_results
                    )(read_results, state)
                    continue

            # Unexpected response type - end the loop
            print(f"[consumer] Unexpected response_type: {response_type}")
            await self._send_status("complete")
            return

        # Max iterations reached
        print(f"[consumer] Max tool loop iterations ({MAX_TOOL_LOOP_ITERATIONS}) reached")
        ai_message = decision.get("ai_message")
        if ai_message and ai_message.content:
            await self._finalize_response(decision)
        else:
            await self._send_response(
                "I made several queries but couldn't complete the request. Could you try rephrasing?",
                agent="supervisor",
            )
            await self._send_status("complete")

    async def _request_approvals(
        self,
        write_calls: list[dict],
        read_results: list[ToolMessage],
        decision: dict,
    ):
        """
        Create DB-backed pending approvals and send editable forms to frontend.

        Stores resumption context in session metadata so we can continue
        the tool loop after all approvals are resolved.
        """
        session = self.session_manager.session
        state = decision["state"]

        # Store resumption context: read results collected so far + state
        # We serialize read_results as list of dicts for JSON storage
        serialized_read_results = []
        for rm in read_results:
            serialized_read_results.append({
                "content": rm.content,
                "tool_call_id": rm.tool_call_id,
            })

        pending_ids = []

        for tc in write_calls:
            tool_name = tc["name"]
            tool_args = tc["args"]
            tool_call_id = tc["id"]

            # Create DB record
            operation = await sync_to_async(self.hitl_manager.create_pending_db)(
                session=session,
                tool_name=tool_name,
                tool_args=tool_args,
                tool_call_id=tool_call_id,
            )
            pending_ids.append(operation.id)

            # Generate editable fields and summary
            editable_fields, read_only_fields = self.hitl_manager.generate_editable_fields(
                tool_name, tool_args
            )
            summary = self.hitl_manager.generate_summary(tool_name, tool_args)

            # Send approval form to frontend
            await self.send(json.dumps({
                "type": "approval_request",
                "approval_id": str(operation.id),
                "tool_name": tool_name,
                "tool_call_id": tool_call_id,
                "summary": summary,
                "editable_fields": editable_fields,
                "read_only_fields": read_only_fields,
            }))

        # Store resumption context in session metadata
        await sync_to_async(self.session_manager.update_metadata)(
            _pending_context={
                "read_results": serialized_read_results,
                "pending_ids": pending_ids,
                # We need the full state (messages list) to resume.
                # But messages contain LangChain objects, so we just store
                # a flag indicating the state should be re-loaded + the
                # AIMessage's tool_calls for ToolMessage reconstruction.
                "has_pending_tools": True,
            }
        )

        await self._send_status("awaiting_approval")

    # -------------------------------------------------------------------------
    # Approval Handling
    # -------------------------------------------------------------------------

    async def _handle_approval(self, data: dict):
        """
        Handle user's approval/rejection response with editable fields.

        Expected data format:
        {
            "type": "approval",
            "approval_id": "123",
            "approved": true/false,
            "edited_args": {"name": "Design Logo v2", "priority": 2},  # optional
            "reason": "optional rejection reason"
        }
        """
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

        # Resolve in database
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

            # Extract final args (edited_args have been merged by resolve_approval)
            final_args = dict(operation.tool_input)
            tool_call_id = final_args.pop("_tool_call_id", "")

            # Execute the tool
            result = await self._execute_tool(operation.tool_name, final_args)

            # Update operation with result
            await sync_to_async(self.session_manager.complete_operation)(
                operation=operation,
                tool_output=result if isinstance(result, dict) else {"result": str(result)},
                success=True,
            )

            # Build ToolMessage for this approval
            tool_result_msg = ToolMessage(
                content=json.dumps(result) if isinstance(result, dict) else str(result),
                tool_call_id=tool_call_id,
            )

            # Check if more approvals are still pending
            await self._resume_after_approval(tool_result_msg)

        else:
            # Rejected - build a rejection ToolMessage
            tool_input = dict(operation.tool_input)
            tool_call_id = tool_input.pop("_tool_call_id", "")

            rejection_msg = ToolMessage(
                content=json.dumps({"rejected": True, "reason": reason}),
                tool_call_id=tool_call_id,
            )

            # Log rejection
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
        and re-enter the tool loop.
        """
        # Check for remaining pending approvals
        remaining = await sync_to_async(self.session_manager.get_pending_approvals)()
        if remaining:
            # More approvals outstanding - wait
            await self._send_status("awaiting_approval")
            return

        # All resolved - collect results and resume
        self._processing = True
        try:
            await self._send_status("thinking")

            # Load resumption context from metadata
            session = self.session_manager.session
            metadata = await sync_to_async(lambda: session.metadata)()
            pending_context = metadata.get("_pending_context", {})

            # Rebuild read results from stored context
            all_tool_results = []
            for sr in pending_context.get("read_results", []):
                all_tool_results.append(ToolMessage(
                    content=sr["content"],
                    tool_call_id=sr["tool_call_id"],
                ))

            # Collect results from resolved operations (approved + rejected)
            resolved_ops = await sync_to_async(list)(
                BusinessOperation.objects.filter(
                    session=session,
                    operation_type=BusinessOperation.OperationType.APPROVAL_REQUEST,
                    approval_status__in=[
                        BusinessOperation.ApprovalStatus.APPROVED,
                        BusinessOperation.ApprovalStatus.REJECTED,
                    ],
                    # Only get operations from this approval batch
                    id__in=pending_context.get("pending_ids", []),
                )
            )

            for op in resolved_ops:
                tool_input = dict(op.tool_input)
                tool_call_id = tool_input.pop("_tool_call_id", "")

                if op.approval_status == BusinessOperation.ApprovalStatus.APPROVED:
                    # Use the stored tool_output
                    content = json.dumps(op.tool_output) if op.tool_output else "{}"
                else:
                    # Rejection
                    content = json.dumps({
                        "rejected": True,
                        "reason": op.error_message,
                    })

                all_tool_results.append(ToolMessage(
                    content=content,
                    tool_call_id=tool_call_id,
                ))

            # Clear pending context from metadata
            await sync_to_async(self.session_manager.update_metadata)(
                _pending_context={},
            )

            # Load state and continue the tool loop
            state = await self._load_state()

            # We need the AIMessage with tool_calls in the state for the
            # ToolMessages to be valid. The state from _load_state won't have it
            # (since we don't persist AIMessages with tool_calls).
            # Instead, we reconstruct by getting the last AI message from the
            # LLM and appending our tool results.

            # Feed tool results back to LLM
            decision = await sync_to_async(
                self.agent.continue_with_tool_results
            )(all_tool_results, state)

            await self._tool_loop(decision)

        except Exception as e:
            traceback.print_exc()
            await self._send_error(f"Error resuming after approval: {str(e)}")
            await self._send_status("error")
        finally:
            self._processing = False

    # -------------------------------------------------------------------------
    # Tool Execution
    # -------------------------------------------------------------------------

    async def _execute_tool(self, name: str, args: dict):
        """
        Execute a tool by name via the agent's tool registry.

        Args:
            name: Tool name (e.g., "create_task")
            args: Arguments dict

        Returns:
            Tool result (usually a dict)
        """
        tool = self.agent.get_tool_by_name(name)
        if not tool:
            return {"error": f"Tool '{name}' not found"}

        try:
            result = await sync_to_async(tool._run)(**args)
            return result
        except Exception as e:
            return {"error": str(e)}

    # -------------------------------------------------------------------------
    # Route Handling
    # -------------------------------------------------------------------------

    async def _handle_route(self, decision: dict):
        """Handle routing to a sub-agent."""
        route_to = decision["route_to"]
        state = decision["state"]

        await self._send_status("routing", agent=route_to)

        # Process through the full graph for sub-agent routing
        # (Sub-agents use process_message which runs the full LangGraph)
        result = await sync_to_async(self.agent.process_message)(
            # Get the last user message from state
            self._get_last_user_message(state),
            state,
        )

        response_content = self._extract_response(result)
        agent_used = result.get("current_agent", "supervisor")

        # Save and send
        await sync_to_async(self.session_manager.save_message)(
            role="assistant",
            content=response_content,
            agent_name=agent_used,
        )

        agent_context = result.get("agent_context", {})
        if agent_context:
            await sync_to_async(self.session_manager.update_metadata)(
                agent_context=agent_context
            )

        if agent_used != state.get("current_agent", "supervisor"):
            await sync_to_async(self.session_manager.update_current_agent)(
                agent_used
            )

        await self._send_response(response_content, agent=agent_used)
        await self._send_status("complete")

    def _get_last_user_message(self, state: dict) -> str:
        """Extract last user message from state."""
        from langchain_core.messages import HumanMessage
        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, HumanMessage):
                return msg.content
        return ""

    # -------------------------------------------------------------------------
    # Response Finalization
    # -------------------------------------------------------------------------

    async def _finalize_response(self, decision: dict):
        """Save assistant text response and send to user."""
        ai_message = decision["ai_message"]
        content = ai_message.content if hasattr(ai_message, "content") else ""

        if not content:
            content = "I'm not sure how to respond to that."

        # Save to database
        await sync_to_async(self.session_manager.save_message)(
            role="assistant",
            content=content,
            agent_name="supervisor",
        )

        await self._send_response(content, agent="supervisor")
        await self._send_status("complete")

    def _extract_response(self, result: dict) -> str:
        """Extract response content from agent result (for sub-agent routing)."""
        messages = result.get("messages", [])
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                return msg.content
            if hasattr(msg, "content"):
                return msg.content
        return "I'm not sure how to respond to that."

    # -------------------------------------------------------------------------
    # State Management
    # -------------------------------------------------------------------------

    async def _load_state(self) -> dict:
        """Load state from database."""
        state = await sync_to_async(self.session_manager.load_state)(self.user)

        # Also load agent_context from session metadata
        if self.session_manager.session:
            metadata = await sync_to_async(lambda: self.session_manager.session.metadata)()
            if metadata and "agent_context" in metadata:
                state["agent_context"] = metadata["agent_context"]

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
        await self.send(json.dumps({
            "type": "status",
            "status": status,
            **kwargs,
        }))

    async def _send_response(self, content: str, agent: str = "supervisor"):
        """Send assistant response to client."""
        await self.send(json.dumps({
            "type": "message",
            "role": "assistant",
            "content": content,
            "agent": agent,
        }))

    async def _send_error(self, message: str):
        """Send error message to client."""
        await self.send(json.dumps({
            "type": "error",
            "message": message,
        }))

    async def _send_greeting(self):
        """Send initial greeting."""
        greeting = self.agent.generate_greeting()

        # Save to database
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
                    continue  # Skip system messages

            content = m.content if hasattr(m, "content") else str(m)
            if content:  # Only include non-empty messages
                history.append({"role": role, "content": content})

        if history:
            await self.send(json.dumps({
                "type": "history",
                "messages": history,
            }))

    async def _resend_pending_approvals(self):
        """Re-send pending approval forms on reconnection."""
        pending_ops = await sync_to_async(self.session_manager.get_pending_approvals)()

        for operation in pending_ops:
            tool_input = dict(operation.tool_input)
            tool_call_id = tool_input.pop("_tool_call_id", "")
            tool_name = operation.tool_name
            tool_args = tool_input  # Remaining args after removing _tool_call_id

            editable_fields, read_only_fields = self.hitl_manager.generate_editable_fields(
                tool_name, tool_args
            )
            summary = self.hitl_manager.generate_summary(tool_name, tool_args)

            await self.send(json.dumps({
                "type": "approval_request",
                "approval_id": str(operation.id),
                "tool_name": tool_name,
                "tool_call_id": tool_call_id,
                "summary": summary,
                "editable_fields": editable_fields,
                "read_only_fields": read_only_fields,
            }))

        if pending_ops:
            await self._send_status("awaiting_approval")

    # -------------------------------------------------------------------------
    # Stop/Cancel Handling
    # -------------------------------------------------------------------------

    async def _handle_stop(self, data: dict):
        """
        Handle user's stop/cancel request.

        Expected data format:
        {
            "type": "stop",
            "reason": "optional reason"
        }
        """
        reason = data.get("reason", "User requested stop")

        # Set cancellation flag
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

        # Log the stop action
        if self.session_manager and self.session_manager.session:
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="user",
                tool_input={"action": "stop", "reason": reason},
            )

        # Send cancelled status
        await self._send_status("cancelled", reason=reason)

        # Send confirmation message
        await self._send_response(
            f"Stopped. {reason}\n\nWhat would you like to do instead?",
            agent="supervisor",
        )

        # Reset processing flag
        self._processing = False

    def is_cancelled(self) -> bool:
        """Check if execution should be cancelled."""
        return self._cancelled

    def is_processing(self) -> bool:
        """Check if currently processing a message."""
        return self._processing

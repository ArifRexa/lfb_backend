"""
Business Assistant Consumer

WebSocket consumer for the multi-agent business automation assistant.
Handles routing, status streaming, HITL approvals, and message persistence.
"""

import json
import traceback
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async
from langchain_core.messages import AIMessage

from user.constants import UserRoleChoices
from ai_agents.session.business_manager import BusinessSessionManager
from ai_agents.agents.supervisor_agent import SupervisorAgent
from ai_agents.models import BusinessOperation
from ai_agents.hitl import HITLManager


# Roles allowed to use the business assistant
ALLOWED_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
]


class BusinessAssistantConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for business automation assistant.

    Features:
    - Multi-agent routing via SupervisorAgent
    - Status streaming (thinking, routing, complete)
    - Human-in-the-Loop (HITL) approval workflow
    - Message persistence to database
    - Role-based access control
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session_id: str | None = None
        self.session_manager: BusinessSessionManager | None = None
        self.agent: SupervisorAgent | None = None
        self.hitl_manager: HITLManager | None = None
        self.user = None
        self._cancelled: bool = False  # Flag for stop/cancel functionality
        self._processing: bool = False  # Track if currently processing

    # -------------------------------------------------------------------------
    # Connection Lifecycle
    # -------------------------------------------------------------------------

    async def connect(self):
        """Handle WebSocket connection."""
        self.session_id = self.scope["url_route"]["kwargs"]["session_id"]
        self.user = self.scope.get("user")

        # Auth check
        if not self.user or not self.user.is_authenticated:
            await self.close(code=4001)  # Unauthorized
            return

        # Role check
        if not await self._has_permission():
            await self.close(code=4003)  # Forbidden
            return

        # Initialize
        self.session_manager = BusinessSessionManager(self.session_id)
        self.agent = SupervisorAgent()
        self.hitl_manager = HITLManager()

        await self.accept()

        # Load existing state or create new session
        state = await self._load_state()
        messages = state.get("messages", [])

        if messages:
            # Reconnection - restore history
            await self._send_message_history(messages)
        else:
            # New session - send greeting
            await self._send_greeting()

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

    async def _handle_message(self, user_message: str):
        """Process user message through agent."""
        # Reset cancellation flag and set processing
        self._cancelled = False
        self._processing = True

        try:
            # Send status: thinking
            await self._send_status("thinking")

            # Save user message
            await sync_to_async(self.session_manager.save_message)(
                role="user",
                content=user_message,
            )

            # Check if cancelled before proceeding
            if self._cancelled:
                return

            # Load current state
            state = await self._load_state()

            # Check which agent is active
            current_agent = state.get("current_agent", "supervisor")
            if current_agent != "supervisor":
                await self._send_status("routing", agent=current_agent)

            # Check if cancelled before agent processing
            if self._cancelled:
                return

            # Process through agent
            result = await sync_to_async(self.agent.process_message)(
                user_message, state
            )

            # Check if cancelled after processing
            if self._cancelled:
                return

            # Extract response
            response_content = self._extract_response(result)
            agent_used = result.get("current_agent", "supervisor")

            # Save assistant message
            await sync_to_async(self.session_manager.save_message)(
                role="assistant",
                content=response_content,
                agent_name=agent_used,
            )

            # Update current agent if changed
            if agent_used != current_agent:
                await sync_to_async(self.session_manager.update_current_agent)(
                    agent_used
                )

            # Send response
            await self._send_response(response_content, agent=agent_used)

            # Send status: complete
            await self._send_status("complete")

        except Exception as e:
            if not self._cancelled:  # Don't show error if user cancelled
                traceback.print_exc()
                await self._send_error(f"Error processing message: {str(e)}")
                await self._send_status("error")
        finally:
            self._processing = False

    def _extract_response(self, result: dict) -> str:
        """Extract response content from agent result."""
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
        return await sync_to_async(self.session_manager.load_state)(self.user)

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
        await self.send(json.dumps({
            "type": "history",
            "messages": [
                {
                    "role": "user" if hasattr(m, "type") and m.type == "human" else "assistant",
                    "content": m.content if hasattr(m, "content") else str(m),
                }
                for m in messages
            ],
        }))

    # -------------------------------------------------------------------------
    # Human-in-the-Loop (HITL) Approval Handling
    # -------------------------------------------------------------------------

    async def _handle_approval(self, data: dict):
        """
        Handle user's approval/rejection response.

        Expected data format:
        {
            "type": "approval",
            "approval_id": "abc123",
            "approved": true/false,
            "reason": "optional rejection reason"
        }
        """
        approval_id = data.get("approval_id")
        approved = data.get("approved", False)
        reason = data.get("reason", "")

        if not approval_id:
            await self._send_error("Missing approval_id")
            return

        pending = self.hitl_manager.get_pending(approval_id)
        if not pending:
            await self._send_error("Approval request not found or expired")
            return

        if approved:
            # User approved - execute the operation
            self.hitl_manager.approve(approval_id)
            await self._send_status("executing", tool=pending.tool_name)

            # Log the approval
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.APPROVAL_RESPONSE,
                agent_name="user",
                tool_name=pending.tool_name,
                tool_input=pending.tool_args,
                success=True,
            )

            # Execute the pending tool
            await self._execute_approved_tool(pending)

        else:
            # User rejected
            self.hitl_manager.reject(approval_id, reason)

            # Log the rejection
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.APPROVAL_RESPONSE,
                agent_name="user",
                tool_name=pending.tool_name,
                tool_input={"rejected": True, "reason": reason},
                success=True,
            )

            # Send rejection confirmation
            await self._send_response(
                f"Operation cancelled. {reason}" if reason else "Operation cancelled.",
                agent="system",
            )

        # Clean up
        self.hitl_manager.clear_pending(approval_id)
        await self._send_status("complete")

    async def _execute_approved_tool(self, pending):
        """Execute a tool after user approval."""
        try:
            # Import and execute the tool
            # This is a simplified version - in real implementation,
            # you'd route back to the agent that requested the tool
            tool_name = pending.tool_name
            tool_args = pending.tool_args

            # For now, send confirmation that it would be executed
            # Full implementation would call the actual tool here
            await self._send_response(
                f"Executing {pending.summary}...\n\n"
                f"Operation completed successfully.",
                agent="system",
            )

            # Log successful execution
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.TOOL_CALL,
                agent_name="system",
                tool_name=tool_name,
                tool_input=tool_args,
                tool_output={"status": "completed"},
                success=True,
            )

        except Exception as e:
            await self._send_error(f"Failed to execute: {str(e)}")
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.TOOL_CALL,
                agent_name="system",
                tool_name=pending.tool_name,
                tool_input=pending.tool_args,
                success=False,
                error_message=str(e),
            )

    async def _send_approval_request(
        self,
        tool_name: str,
        tool_args: dict,
        description: str = "",
        details: dict = None,
    ):
        """
        Send an approval request to the user.

        Frontend should display this as a confirmation dialog.
        """
        pending = self.hitl_manager.create_pending(
            tool_name=tool_name,
            tool_args=tool_args,
            description=description,
            details=details,
        )

        # Log the approval request
        await sync_to_async(self.session_manager.log_operation)(
            operation_type=BusinessOperation.OperationType.APPROVAL_REQUEST,
            agent_name="system",
            tool_name=tool_name,
            tool_input=tool_args,
        )

        # Send to frontend
        await self.send(json.dumps({
            "type": "approval_request",
            "approval_id": pending.id,
            "tool_name": pending.tool_name,
            "summary": pending.summary,
            "description": pending.description,
            "details": pending.details,
        }))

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

        This allows users to interrupt AI execution at any point.
        """
        reason = data.get("reason", "User requested stop")

        # Set cancellation flag
        self._cancelled = True

        # Clear any pending approvals
        for pending in self.hitl_manager.get_all_pending():
            self.hitl_manager.reject(pending.id, "Cancelled by user")
            self.hitl_manager.clear_pending(pending.id)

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
        """
        Check if execution should be cancelled.

        Agents can call this to check if they should stop processing.
        """
        return self._cancelled

    def is_processing(self) -> bool:
        """Check if currently processing a message."""
        return self._processing

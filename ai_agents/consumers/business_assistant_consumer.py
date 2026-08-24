"""
Business Assistant Consumer — Thin WebSocket Adapter

WebSocket consumer for the multi-agent business automation assistant.
Delegates all business logic to AgentOrchestrator; this consumer only
handles WebSocket I/O, authentication, connection lifecycle, and
message serialization.

Key Features:
- Consumer-controlled tool loop (via AgentOrchestrator)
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
import logging
import uuid
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async

from user.constants import UserRoleChoices
from ai_agents.session.business_manager import BusinessSessionManager
from ai_agents.models import BusinessSession, BusinessMessage, BusinessOperation
from ai_agents.orchestrator.engine import AgentOrchestrator, OrchestratorCallbacks

logger = logging.getLogger(__name__)

# Roles allowed to use the business assistant.
#
# CLIENT is included: CLIENT sessions are gated by:
#   1. `get_registry_for_user(user)` (supervisor_agent) — only client-safe
#      agents are reachable. Internal agents (inventory, PO, Slack, etc.)
#      are physically filtered out of the router's candidate list.
#   2. `scope_queryset_for_user()` (tools/_scope) — every DB read on a
#      client-reachable tool filters by the caller's client FK.
#   3. `client_must()` guards on every write tool, blocking CLIENT calls
#      at the tool layer regardless of what the LLM tries.
#   4. `_route_to_agent` refuses a route that isn't in the allowed
#      registry, so hallucinated routes fall back to a polite refusal.
ALLOWED_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
    UserRoleChoices.CLIENT,
    UserRoleChoices.PRODUCTION_LEAD,
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.PHOTOGRAPHER_LEAD,
    UserRoleChoices.JR_DESIGNER,
    UserRoleChoices.JR_PHOTOGRAPHER,
    UserRoleChoices.WAREHOUSE,
    
]


class BusinessAssistantConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for business automation assistant.

    Architecture: Thin Adapter + AgentOrchestrator
    ================================================

    The consumer handles ONLY WebSocket concerns:
    - Connection/disconnection lifecycle
    - Authentication and authorization
    - Message parsing and serialization
    - WebSocket send methods

    All business logic (routing, tool loop, HITL, context) is in AgentOrchestrator.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session_id: str | None = None
        self.session_manager: BusinessSessionManager | None = None
        self.orchestrator: AgentOrchestrator | None = None
        self.user = None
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
            if existing_session is False:
                # Session exists but belongs to another user — reject before accepting
                await self.close(code=4003)
                return
            if existing_session:
                if existing_session.is_deleted:
                    await self.accept()
                    await self._send_error("This chat session has been deleted")
                    await self.close(code=4004)
                    return
                self.session_id = url_session_id
                self._is_new_session = False
            else:
                # Session not found — create a fresh one
                self.session_id = url_session_id
                self._is_new_session = True

        # Initialize session manager and orchestrator
        self.session_manager = BusinessSessionManager(self.session_id)

        callbacks = OrchestratorCallbacks(
            on_status=self._send_status,
            on_response=self._send_response,
            on_error=self._send_error,
            on_approval_request=self._send_approval_request,
            on_interactive=self._send_interactive,
            on_project_created=self._send_project_created,
            on_upload_prompt=self._send_upload_prompt,
            on_plan_event=self._send_plan_event,
            on_agent_reply=self._send_agent_reply,
        )

        self.orchestrator = AgentOrchestrator(
            session_manager=self.session_manager,
            user=self.user,
            callbacks=callbacks,
        )

        await self.accept()

        if self._is_new_session:
            # Pre-create the session in DB before notifying the frontend.
            # Without this, the frontend reconnects (after session_created) before
            # get_or_create_session() inside load_state() commits, causing
            # _get_existing_session() on the next connection to return None and
            # re-enter the session_created loop indefinitely.
            await sync_to_async(self.session_manager.get_or_create_session)(self.user)
            await self._send_session_created()
            state = await self.orchestrator.load_state()
            await self._send_greeting()
        else:
            state = await self.orchestrator.load_state()
            messages = state.get("messages", [])

            if messages:
                await self._send_message_history(messages)
                await self._resend_pending_approvals()
            else:
                await self._send_greeting()

    async def _get_existing_session(self, session_id: str) -> "BusinessSession | None | bool":
        """
        Check if a session exists and belongs to this user.

        Returns:
          - BusinessSession: found and owned by this user — proceed
          - None: not found — caller should create a new session
          - False: found but owned by someone else — caller must close 4003
        """
        try:
            session = await sync_to_async(
                BusinessSession.objects.filter(session_id=session_id)
                .select_related("user")
                .first
            )()

            if not session:
                return None

            if session.user_id == self.user.id:
                return session

            # Session exists but belongs to another user — signal forbidden
            logger.warning(
                "User %s attempted to join session %s owned by user %s",
                self.user.id, session_id, session.user_id,
            )
            return False

        except Exception as e:
            logger.error("Error fetching session %s: %s", session_id, e)
            return None

    async def disconnect(self, close_code):
        """Handle disconnection."""
        session = await sync_to_async(lambda: self.session_manager.session)() if self.session_manager else None
        if session:
            await sync_to_async(self.session_manager.log_operation)(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="system",
                tool_input={"event": "disconnected", "code": close_code},
            )
            await self._save_session_summary()

    MAX_SESSION_SUMMARIES = 10

    async def _save_session_summary(self):
        """Save a brief summary of topics discussed to UserContext for cross-session memory."""
        if not self.user or not self.session_manager:
            return

        try:
            session = await sync_to_async(lambda: self.session_manager.session)()
            if not session:
                return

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
        """Handle incoming messages — parse and delegate to orchestrator."""
        try:
            data = json.loads(text_data)
            message_type = data.get("type", "message")

            if message_type == "stop":
                reason = data.get("reason", "User requested stop")
                await self.orchestrator.cancel(reason)
                return

            if message_type == "approval":
                await self.orchestrator.process_approval(data)
                return

            if message_type == "upload_complete":
                await self._send_response(
                    "Files uploaded successfully! I've attached them to your project. Is there anything else you'd like to do?",
                    "system",
                )
                await self._send_status("complete")
                return

            content = self._extract_content(data, message_type)

            if content:
                await self.orchestrator.process_message(content)

        except json.JSONDecodeError:
            await self._send_error("Invalid message format")
        except Exception as e:
            logger.error("Error in receive: %s", e, exc_info=True)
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
    # WebSocket Send Methods (Callbacks for Orchestrator)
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

    async def _send_agent_reply(self, payload: dict, agent: str = "supervisor"):
        """Send the CLIENT-portal structured reply envelope.

        Fires alongside the legacy `message` frame when the agent emitted
        a `bravo_reply` fence. Frontends that don't render v2 can safely
        ignore this frame — the `message` frame still carries the prose.
        """
        await self.send(
            json.dumps(
                {
                    "type": "agent_reply_v2",
                    "role": "assistant",
                    "agent": agent,
                    **payload,
                }
            )
        )

    async def _send_plan_event(self, event: dict):
        """Forward planner/executor progress events to the client."""
        await self.send(json.dumps({"type": "plan_event", **event}))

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

    async def _send_approval_request(self, data: dict):
        """Send approval request to client."""
        await self.send(
            json.dumps(
                {
                    "type": "approval_request",
                    **data,
                }
            )
        )

    async def _send_interactive(self, data: dict):
        """Send interactive UI element to client."""
        await self.send(
            json.dumps({"type": "interactive", "data": data})
        )

    async def _send_project_created(self, data: dict):
        """Send project_created event to client."""
        await self.send(
            json.dumps(
                {
                    "type": "project_created",
                    **data,
                }
            )
        )

    async def _send_upload_prompt(self, data: dict):
        """Send upload prompt to client."""
        await self.send(
            json.dumps(
                {
                    "type": "upload_prompt",
                    **data,
                }
            )
        )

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

    async def _send_greeting(self):
        """Send initial greeting."""
        first_name = await sync_to_async(lambda: self.user.name.split()[0] if self.user.name else "")()
        greeting = self.orchestrator.generate_greeting(name=first_name)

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
        from ai_agents.hitl import HITLManager

        hitl_manager = HITLManager()
        pending_ops = await sync_to_async(self.session_manager.get_pending_approvals)()

        for operation in pending_ops:
            tool_input = dict(operation.tool_input)
            tool_call_id = tool_input.pop("_tool_call_id", "")
            tool_name = operation.tool_name
            tool_args = tool_input

            editable_fields, read_only_fields = await sync_to_async(
                hitl_manager.generate_editable_fields
            )(tool_name, tool_args)
            summary = hitl_manager.generate_summary(tool_name, tool_args)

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
    # Auth
    # -------------------------------------------------------------------------

    async def _has_permission(self) -> bool:
        """Check if user has permission to use assistant."""
        user_role = await sync_to_async(lambda: self.user.role)()
        return user_role in ALLOWED_ROLES

    def is_cancelled(self) -> bool:
        """Check if execution should be cancelled."""
        return self.orchestrator.is_cancelled if self.orchestrator else False

    def is_processing(self) -> bool:
        """Check if currently processing a message."""
        return self.orchestrator.is_processing if self.orchestrator else False

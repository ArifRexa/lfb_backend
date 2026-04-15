"""
Business Session Manager

Manages sessions for the business automation assistant.
Handles state persistence, message storage, and operation logging.
"""

from typing import Any
from django.utils import timezone
from langchain_core.messages import (
    HumanMessage,
    AIMessage,
    SystemMessage,
    ToolMessage,
    BaseMessage,
)

from ai_agents.models import BusinessSession, BusinessMessage, BusinessOperation


class BusinessSessionManager:
    """
    Manages business assistant sessions in the database.

    Provides:
    - Session state persistence
    - Message storage and retrieval
    - Operation logging for audit trail
    - LangChain message conversion
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._session: BusinessSession | None = None

    @property
    def session(self) -> BusinessSession | None:
        """Get cached session or fetch from DB."""
        if self._session is None:
            self._session = BusinessSession.objects.filter(
                session_id=self.session_id
            ).first()
        return self._session

    def get_or_create_session(self, user) -> BusinessSession:
        """Get existing session or create new one."""
        if self._session:
            return self._session

        self._session, created = BusinessSession.objects.get_or_create(
            session_id=self.session_id,
            defaults={
                "user": user,
                "status": BusinessSession.Status.ACTIVE,
                "current_agent": "supervisor",
            }
        )

        if created:
            self.log_operation(
                operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                agent_name="system",
                tool_input={"event": "session_started", "user_id": user.id},
            )

        return self._session

    # Raised for claude-opus-4-6 (1M context). Agents further trim via
    # utils.messages.MAX_HISTORY_DEFAULT / MAX_HISTORY_WITH_TOOLS.
    MAX_MESSAGES_TO_LOAD = 200

    def load_state(self, user) -> dict[str, Any]:
        """
        Load conversation state from database.

        Returns dict compatible with LangGraph agent state.
        """
        session = self.get_or_create_session(user)

        # Load only recent messages (agents truncate to 20-30 anyway)
        db_messages = list(
            BusinessMessage.objects.filter(session=session)
            .order_by("-sequence_number")[:self.MAX_MESSAGES_TO_LOAD]
        )
        db_messages.reverse()

        messages = []
        for db_msg in db_messages:
            lc_msg = self._to_langchain_message(db_msg)
            if lc_msg:
                messages.append(lc_msg)

        return {
            "messages": messages,
            "user_id": session.user_id,
            "user_name": session.user.name or session.user.username,
            "session_id": self.session_id,
            "current_agent": session.current_agent,
            **session.metadata,
        }

    def save_message(
        self,
        role: str,
        content: str,
        agent_name: str | None = None,
        tool_calls: list | None = None,
        tool_call_id: str | None = None,
        metadata: dict | None = None,
    ) -> BusinessMessage:
        """Save a single message to the database."""
        session = self.session
        if not session:
            raise ValueError("Session not initialized. Call get_or_create_session first.")

        # Get next sequence number
        last_msg = session.messages.order_by("-sequence_number").first()
        seq = (last_msg.sequence_number + 1) if last_msg else 0

        msg = BusinessMessage.objects.create(
            session=session,
            role=role,
            content=content or "",
            agent_name=agent_name,
            tool_calls=tool_calls or [],
            tool_call_id=tool_call_id,
            sequence_number=seq,
            metadata=metadata or {},
        )

        # Update session message count
        session.message_count = seq + 1
        update_fields = ["message_count", "last_activity_at"]

        # Auto-generate title from first user message if not already set
        if role == "user" and not session.title and content:
            session.title = self._generate_title(content)
            update_fields.append("title")

        session.save(update_fields=update_fields)

        return msg

    def _generate_title(self, content: str) -> str:
        """Generate a title from message content."""
        # Clean up and truncate
        title = content.strip().split('\n')[0]
        if len(title) > 50:
            return title[:47] + "..."
        return title

    def save_langchain_message(
        self,
        message: BaseMessage,
        agent_name: str | None = None,
    ) -> BusinessMessage:
        """Convert and save a LangChain message."""
        role, content, tool_calls, tool_call_id = self._from_langchain_message(message)
        return self.save_message(
            role=role,
            content=content,
            agent_name=agent_name,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
        )

    def update_current_agent(self, agent_name: str) -> None:
        """Update which agent is currently active."""
        if self.session:
            old_agent = self.session.current_agent
            self.session.current_agent = agent_name
            self.session.save(update_fields=["current_agent", "last_activity_at"])

            # Log the handoff
            if old_agent != agent_name:
                self.log_operation(
                    operation_type=BusinessOperation.OperationType.AGENT_HANDOFF,
                    agent_name="supervisor",
                    tool_input={"from": old_agent, "to": agent_name},
                )

    def update_metadata(self, **kwargs) -> None:
        """Update session metadata."""
        if self.session:
            self.session.metadata.update(kwargs)
            self.session.save(update_fields=["metadata", "last_activity_at"])

    def complete_session(self) -> None:
        """Mark session as completed."""
        if self.session:
            self.session.status = BusinessSession.Status.COMPLETED
            self.session.completed_at = timezone.now()
            self.session.save(update_fields=["status", "completed_at"])

    def log_operation(
        self,
        operation_type: str,
        agent_name: str,
        tool_name: str | None = None,
        tool_input: dict | None = None,
        tool_output: dict | None = None,
        success: bool = True,
        error_message: str = "",
        requires_approval: bool = False,
    ) -> BusinessOperation:
        """Log an operation for audit trail."""
        if not self.session:
            raise ValueError("Session not initialized.")

        return BusinessOperation.objects.create(
            session=self.session,
            operation_type=operation_type,
            agent_name=agent_name,
            tool_name=tool_name,
            tool_input=tool_input or {},
            tool_output=tool_output or {},
            success=success,
            error_message=error_message,
            approval_status=(
                BusinessOperation.ApprovalStatus.PENDING
                if requires_approval
                else BusinessOperation.ApprovalStatus.NOT_REQUIRED
            ),
        )

    def complete_operation(
        self,
        operation: BusinessOperation,
        tool_output: dict | None = None,
        success: bool = True,
        error_message: str = "",
    ) -> None:
        """Mark an operation as completed."""
        operation.completed_at = timezone.now()
        operation.success = success
        operation.error_message = error_message
        if tool_output:
            operation.tool_output = tool_output

        # Calculate duration
        if operation.started_at:
            delta = operation.completed_at - operation.started_at
            operation.duration_ms = int(delta.total_seconds() * 1000)

        operation.save()

    # -------------------------------------------------------------------------
    # Approval Persistence
    # -------------------------------------------------------------------------

    def get_pending_approvals(self) -> list:
        """
        Get all pending approval operations for this session.

        Returns:
            List of BusinessOperation instances with PENDING approval_status
        """
        if not self.session:
            return []
        return list(
            BusinessOperation.objects.filter(
                session=self.session,
                approval_status=BusinessOperation.ApprovalStatus.PENDING,
            ).order_by("started_at")
        )

    def get_pending_approval_by_id(self, operation_id: int) -> BusinessOperation | None:
        """
        Fetch a specific pending approval by its ID.

        Args:
            operation_id: The BusinessOperation primary key

        Returns:
            BusinessOperation instance or None
        """
        if not self.session:
            return None
        return BusinessOperation.objects.filter(
            id=operation_id,
            session=self.session,
            approval_status=BusinessOperation.ApprovalStatus.PENDING,
        ).first()

    def resolve_approval(
        self,
        operation_id: int,
        approved: bool,
        user=None,
        edited_args: dict | None = None,
        reason: str = "",
    ) -> BusinessOperation | None:
        """
        Mark a pending approval as APPROVED or REJECTED.

        If approved with edited_args, merges the edits into tool_input
        (preserving _tool_call_id and read-only fields).

        Args:
            operation_id: The BusinessOperation primary key
            approved: True to approve, False to reject
            user: The user who approved/rejected
            edited_args: Edited field values from the frontend form
            reason: Rejection reason (if rejected)

        Returns:
            Updated BusinessOperation or None if not found
        """
        operation = self.get_pending_approval_by_id(operation_id)
        if not operation:
            return None

        if approved:
            operation.approval_status = BusinessOperation.ApprovalStatus.APPROVED
            # Merge edited args into tool_input (keep _tool_call_id and read-only fields)
            if edited_args:
                tool_input = dict(operation.tool_input)
                tool_input.update(edited_args)
                operation.tool_input = tool_input
        else:
            operation.approval_status = BusinessOperation.ApprovalStatus.REJECTED
            operation.error_message = reason

        operation.approved_by = user
        operation.completed_at = timezone.now()
        if operation.started_at:
            delta = operation.completed_at - operation.started_at
            operation.duration_ms = int(delta.total_seconds() * 1000)
        operation.save()

        return operation

    # -------------------------------------------------------------------------
    # LangChain Message Conversion
    # -------------------------------------------------------------------------

    def _to_langchain_message(self, db_msg: BusinessMessage) -> BaseMessage | None:
        """
        Convert database message to LangChain message.

        Note: Tool messages are NOT loaded from database because they would be
        orphaned (no matching tool_calls in the current conversation context).
        Tool calls need to be re-executed within the current agent turn.

        Similarly, AIMessages with tool_calls are converted to regular AIMessages
        without tool_calls, since the tool execution context is not preserved.
        """
        if db_msg.role == BusinessMessage.Role.USER:
            return HumanMessage(content=db_msg.content)

        elif db_msg.role == BusinessMessage.Role.ASSISTANT:
            # Don't restore tool_calls from previous sessions - they would be orphaned
            # Just keep the content which is the final response
            return AIMessage(content=db_msg.content)

        elif db_msg.role == BusinessMessage.Role.SYSTEM:
            return SystemMessage(content=db_msg.content)

        elif db_msg.role == BusinessMessage.Role.TOOL:
            # Skip tool messages - they're not useful from previous sessions
            # The tool would need to be called again within the current turn
            return None

        return None

    def _from_langchain_message(
        self, message: BaseMessage
    ) -> tuple[str, str, list, str | None]:
        """
        Extract data from LangChain message.

        Returns: (role, content, tool_calls, tool_call_id)
        """
        content = ""
        if hasattr(message, "content"):
            if isinstance(message.content, str):
                content = message.content
            elif isinstance(message.content, list):
                # Handle multimodal content
                content = str(message.content)

        tool_calls = []
        tool_call_id = None

        if isinstance(message, HumanMessage):
            return "user", content, [], None

        elif isinstance(message, AIMessage):
            if hasattr(message, "tool_calls") and message.tool_calls:
                tool_calls = message.tool_calls
            return "assistant", content, tool_calls, None

        elif isinstance(message, SystemMessage):
            return "system", content, [], None

        elif isinstance(message, ToolMessage):
            if hasattr(message, "tool_call_id"):
                tool_call_id = message.tool_call_id
            return "tool", content, [], tool_call_id

        return "assistant", content, [], None

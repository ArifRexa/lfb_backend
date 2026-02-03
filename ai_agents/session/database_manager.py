"""
Database Session Manager

Manages chat sessions using Django database instead of Redis.
Provides the same interface as ChatbotSessionManager for compatibility.
"""

from typing import Dict, Any, List
from datetime import datetime
from django.utils import timezone
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage, ToolMessage, BaseMessage

from ai_agents.models import ChatSession, ChatMessage, ChatSessionEvent


class DatabaseSessionManager:
    """
    Manages chatbot sessions in the database.

    Provides session persistence, message storage, and event tracking.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._session = None

    def _get_or_create_session(self, user_id: int = None, user_name: str = None) -> ChatSession:
        """Get existing session or create new one."""
        if not self._session:
            from user.models import User

            # Try to get existing session
            self._session = ChatSession.objects.filter(session_id=self.session_id).first()

            # Create new if doesn't exist
            if not self._session and user_id:
                user = User.objects.get(id=user_id)
                self._session = ChatSession.objects.create(
                    session_id=self.session_id,
                    user=user,
                    agent_type="professional_project_manager",
                    status="active"
                )
                # Log session started event
                ChatSessionEvent.objects.create(
                    session=self._session,
                    event_type="session_started",
                    description=f"Session started for user {user_name or user.username}"
                )

        return self._session

    def load_state(self, user_id: int = None, user_name: str = None) -> Dict[str, Any]:
        """
        Load conversation state from database.

        Returns state dict compatible with LangGraph agent.
        """
        session = self._get_or_create_session(user_id, user_name)

        if not session:
            # Return empty state if no user provided
            return {
                "messages": [],
                "user_id": user_id,
                "user_name": user_name,
                "conversation_complete": False,
                "project_created": False,
                "project_id": None,
                "project_code": None,
            }

        # Load messages from database
        db_messages = ChatMessage.objects.filter(session=session).order_by("sequence_number")
        messages = []

        for db_msg in db_messages:
            # Reconstruct LangChain message objects
            message = self._db_message_to_langchain(db_msg)
            if message:
                messages.append(message)

        # Build state from session and metadata
        state = {
            "messages": messages,
            "user_id": session.user_id,
            "user_name": user_name or session.user.username,
            "conversation_complete": session.conversation_complete,
            "project_created": session.project_created,
            "project_id": session.project_id,
            "project_code": session.project.code if session.project else None,
        }

        # Merge any additional metadata
        if session.metadata:
            state.update(session.metadata)

        return state

    def save_state(self, state: Dict[str, Any]) -> None:
        """
        Save conversation state to database.

        Stores messages and updates session metadata.
        """
        user_id = state.get("user_id")
        user_name = state.get("user_name")

        session = self._get_or_create_session(user_id, user_name)
        if not session:
            return

        # Save messages
        messages = state.get("messages", [])
        existing_count = ChatMessage.objects.filter(session=session).count()

        # Only save new messages (avoid duplicates)
        new_messages = messages[existing_count:]
        for idx, msg in enumerate(new_messages):
            sequence_number = existing_count + idx
            self._save_langchain_message(session, msg, sequence_number)

        # Update session metadata
        session.conversation_complete = state.get("conversation_complete", False)
        session.project_created = state.get("project_created", False)
        session.message_count = len(messages)
        session.last_activity_at = timezone.now()

        # Store project if created
        if state.get("project_id"):
            from project.models import Project
            project = Project.objects.filter(id=state["project_id"]).first()
            if project:
                session.project = project
                session.status = "completed"
                session.completed_at = timezone.now()

                # Log project creation event
                ChatSessionEvent.objects.create(
                    session=session,
                    event_type="project_created",
                    description=f"Project {project.code} created",
                    event_data={"project_id": project.id, "project_code": project.code}
                )

        # Store additional metadata
        session.metadata = {
            key: val for key, val in state.items()
            if key not in ["messages", "user_id", "user_name", "conversation_complete", "project_created", "project_id", "project_code"]
        }

        session.save()

    def clear_state(self) -> None:
        """Clear session state and mark as reset."""
        session = ChatSession.objects.filter(session_id=self.session_id).first()
        if session:
            # Delete all messages
            ChatMessage.objects.filter(session=session).delete()

            # Reset session
            session.conversation_complete = False
            session.project_created = False
            session.project = None
            session.message_count = 0
            session.metadata = {}
            session.status = "active"
            session.completed_at = None
            session.save()

            # Log reset event
            ChatSessionEvent.objects.create(
                session=session,
                event_type="session_reset",
                description="Session manually reset by user"
            )

    def log_event(self, event_type: str, description: str = "", event_data: Dict[str, Any] = None) -> None:
        """Log an event for this session."""
        session = ChatSession.objects.filter(session_id=self.session_id).first()
        if session:
            ChatSessionEvent.objects.create(
                session=session,
                event_type=event_type,
                description=description,
                event_data=event_data or {}
            )

    def _db_message_to_langchain(self, db_msg: ChatMessage) -> BaseMessage | None:
        """
        Convert database ChatMessage to LangChain message object.

        Note: Tool messages are NOT loaded because they would be orphaned
        (no matching tool_calls in the current conversation context).
        Similarly, AIMessages with tool_calls are converted without tool_calls
        since the tool execution context is not preserved across sessions.
        """
        if db_msg.role == "user":
            return HumanMessage(content=db_msg.content)
        elif db_msg.role == "assistant":
            # Don't restore tool_calls from previous sessions - they would be orphaned
            # Just keep the content which is the final response
            return AIMessage(content=db_msg.content)
        elif db_msg.role == "system":
            return SystemMessage(content=db_msg.content)
        elif db_msg.role == "tool":
            # Skip tool messages - they're not useful from previous sessions
            return None
        return None

    def _save_langchain_message(self, session: ChatSession, message: BaseMessage, sequence_number: int) -> None:
        """Convert LangChain message to database ChatMessage and save."""
        role = "user"
        message_type = "text"
        tool_calls = []
        tool_call_id = None

        if isinstance(message, HumanMessage):
            role = "user"
        elif isinstance(message, AIMessage):
            role = "assistant"
            # Extract tool calls if present
            if hasattr(message, "tool_calls") and message.tool_calls:
                tool_calls = message.tool_calls
                message_type = "tool_call"
        elif isinstance(message, SystemMessage):
            role = "system"
        elif isinstance(message, ToolMessage):
            role = "tool"
            message_type = "tool_result"
            if hasattr(message, "tool_call_id"):
                tool_call_id = message.tool_call_id

        # Get content, handle empty content for tool calls
        content = ""
        if hasattr(message, "content"):
            if isinstance(message.content, str):
                content = message.content
            elif isinstance(message.content, list):
                # Handle list content (multimodal messages)
                content = str(message.content)

        # Create database record
        ChatMessage.objects.create(
            session=session,
            role=role,
            content=content or "",  # Ensure never None
            message_type=message_type,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
            sequence_number=sequence_number
        )

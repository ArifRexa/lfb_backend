"""
Redis-based session state management for chatbot conversations.

This module handles persistence of conversation state across WebSocket connections.
"""

import json
import redis
from typing import Dict, Any, Optional, List
from django.conf import settings
from langchain_core.messages import (
    BaseMessage,
    HumanMessage,
    AIMessage,
    SystemMessage,
    ToolMessage,
)


def serialize_messages(messages: List[Any]) -> List[Dict[str, Any]]:
    """
    Serialize LangChain messages to JSON-compatible format.

    Preserves message type information for proper deserialization.
    """
    serialized = []
    for msg in messages:
        if isinstance(msg, BaseMessage):
            msg_dict = {
                "_type": msg.__class__.__name__,
                "content": msg.content,
            }
            # Preserve additional attributes
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                msg_dict["tool_calls"] = msg.tool_calls
            if hasattr(msg, "tool_call_id") and msg.tool_call_id:
                msg_dict["tool_call_id"] = msg.tool_call_id
            if hasattr(msg, "name") and msg.name:
                msg_dict["name"] = msg.name
            if hasattr(msg, "additional_kwargs") and msg.additional_kwargs:
                msg_dict["additional_kwargs"] = msg.additional_kwargs
            serialized.append(msg_dict)
        elif isinstance(msg, dict):
            # Already a dict, keep as-is but ensure _type is set
            if "_type" not in msg:
                # Try to infer type from dict structure
                msg_type = msg.get("type", msg.get("role", "unknown"))
                if msg_type in ["human", "user"]:
                    msg["_type"] = "HumanMessage"
                elif msg_type in ["ai", "assistant"]:
                    msg["_type"] = "AIMessage"
                elif msg_type == "system":
                    msg["_type"] = "SystemMessage"
                elif msg_type == "tool":
                    msg["_type"] = "ToolMessage"
            serialized.append(msg)
        else:
            # Unknown type, convert to string
            serialized.append({"_type": "HumanMessage", "content": str(msg)})
    return serialized


def deserialize_messages(messages: List[Dict[str, Any]]) -> List[BaseMessage]:
    """
    Deserialize messages back to LangChain message objects.

    Reconstructs proper message types from stored format.
    """
    deserialized = []
    for msg_dict in messages:
        if not isinstance(msg_dict, dict):
            # Not a dict, wrap as HumanMessage
            deserialized.append(HumanMessage(content=str(msg_dict)))
            continue

        msg_type = msg_dict.get("_type", "")
        content = msg_dict.get("content", "")

        if msg_type == "HumanMessage":
            deserialized.append(HumanMessage(content=content))
        elif msg_type == "AIMessage":
            kwargs = {"content": content}
            if "tool_calls" in msg_dict:
                kwargs["tool_calls"] = msg_dict["tool_calls"]
            if "additional_kwargs" in msg_dict:
                kwargs["additional_kwargs"] = msg_dict["additional_kwargs"]
            deserialized.append(AIMessage(**kwargs))
        elif msg_type == "SystemMessage":
            deserialized.append(SystemMessage(content=content))
        elif msg_type == "ToolMessage":
            deserialized.append(ToolMessage(
                content=content,
                tool_call_id=msg_dict.get("tool_call_id", ""),
                name=msg_dict.get("name", "")
            ))
        else:
            # Fallback: try to infer from structure
            role = msg_dict.get("role", msg_dict.get("type", ""))
            if role in ["human", "user"]:
                deserialized.append(HumanMessage(content=content))
            elif role in ["ai", "assistant"]:
                deserialized.append(AIMessage(content=content))
            elif role == "system":
                deserialized.append(SystemMessage(content=content))
            else:
                # Default to HumanMessage
                deserialized.append(HumanMessage(content=content or str(msg_dict)))

    return deserialized


class ChatbotSessionManager:
    """
    Manages chatbot conversation sessions in Redis.

    Each session is stored with a unique session_id as the key.
    Sessions expire after 24 hours of inactivity.
    """

    # Session TTL: 24 hours
    SESSION_TTL = 60 * 60 * 24

    def __init__(self, session_id: str):
        """
        Initialize session manager for a specific session.

        Args:
            session_id: Unique session identifier
        """
        self.session_id = session_id
        self.redis_key = f"chatbot:session:{session_id}"

        # Get Redis connection from settings
        redis_host = getattr(settings, "CHANNEL_REDIS_HOST", "localhost")
        redis_port = 6379
        redis_db = 1  # Use database 1 for chatbot sessions (0 is for Channels)

        self.redis_client = redis.Redis(
            host=redis_host, port=redis_port, db=redis_db, decode_responses=True
        )

    def load_state(self, user_id: int, user_name: str) -> Dict[str, Any]:
        """
        Load conversation state from Redis.

        If no session exists, returns a new initialized state.
        Messages are deserialized back to proper LangChain message objects.

        Args:
            user_id: User ID for the session
            user_name: User name for the session

        Returns:
            Conversation state dictionary with proper LangChain messages
        """
        try:
            # Try to load from Redis
            state_json = self.redis_client.get(self.redis_key)

            if state_json:
                state = json.loads(state_json)

                # Deserialize messages back to LangChain objects
                if "messages" in state and state["messages"]:
                    state["messages"] = deserialize_messages(state["messages"])

                # Refresh TTL on access
                self.redis_client.expire(self.redis_key, self.SESSION_TTL)
                return state

        except Exception as e:
            print(f"Error loading session state: {e}")

        # Return new state if not found or error
        return self._initialize_state(user_id, user_name)

    def save_state(self, state: Dict[str, Any]) -> bool:
        """
        Save conversation state to Redis.

        Messages are serialized to preserve type information for proper
        reconstruction on load.

        Args:
            state: Conversation state to save

        Returns:
            True if successful, False otherwise
        """
        try:
            # Create a copy to avoid modifying the original
            state_to_save = dict(state)

            # Serialize messages to JSON-compatible format
            if "messages" in state_to_save and state_to_save["messages"]:
                state_to_save["messages"] = serialize_messages(state_to_save["messages"])

            # Serialize state to JSON
            state_json = json.dumps(state_to_save, default=str)

            # Save to Redis with TTL
            self.redis_client.setex(self.redis_key, self.SESSION_TTL, state_json)

            return True

        except Exception as e:
            print(f"Error saving session state: {e}")
            return False

    def clear_state(self) -> bool:
        """
        Clear session state from Redis.

        Returns:
            True if successful, False otherwise
        """
        try:
            self.redis_client.delete(self.redis_key)
            return True
        except Exception as e:
            print(f"Error clearing session state: {e}")
            return False

    def update_state(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update specific fields in the state.

        Loads current state, applies updates, saves back to Redis.

        Args:
            updates: Dictionary of fields to update

        Returns:
            Updated state
        """
        # Load current state (will be empty dict if no existing session)
        current_state = self.redis_client.get(self.redis_key)

        if current_state:
            state = json.loads(current_state)
        else:
            # If no state exists, we can't update it
            # Caller should use save_state with full state
            raise ValueError("No existing session to update")

        # Apply updates
        state.update(updates)

        # Save back
        self.save_state(state)

        return state

    def _initialize_state(self, user_id: int, user_name: str) -> Dict[str, Any]:
        """
        Initialize a new conversation state.

        Args:
            user_id: User ID
            user_name: User name

        Returns:
            New state dictionary
        """
        return {
            "user_id": user_id,
            "user_name": user_name,
            "messages": [],
            "merch_items": [],
            "attachment_asset_ids": [],
            "ready_to_create": False,
            "project_created": False,
            "retry_count": 0,
            "missing_fields": [],
            # All other fields will be None by default (not included in dict)
        }

    @classmethod
    def list_active_sessions(cls, prefix: str = "chatbot:session:") -> list[str]:
        """
        List all active session IDs.

        Args:
            prefix: Redis key prefix to search for

        Returns:
            List of session IDs
        """
        try:
            redis_host = getattr(settings, "CHANNEL_REDIS_HOST", "localhost")
            redis_client = redis.Redis(
                host=redis_host, port=6379, db=1, decode_responses=True
            )

            # Get all keys matching pattern
            keys = redis_client.keys(f"{prefix}*")

            # Extract session IDs from keys
            session_ids = [key.replace(prefix, "") for key in keys]

            return session_ids

        except Exception as e:
            print(f"Error listing sessions: {e}")
            return []

    @classmethod
    def delete_expired_sessions(cls) -> int:
        """
        Delete expired sessions (with TTL <= 0).

        This is handled automatically by Redis, but this method
        can be used for manual cleanup if needed.

        Returns:
            Number of sessions deleted
        """
        try:
            redis_host = getattr(settings, "CHANNEL_REDIS_HOST", "localhost")
            redis_client = redis.Redis(
                host=redis_host, port=6379, db=1, decode_responses=True
            )

            # Get all session keys
            keys = redis_client.keys("chatbot:session:*")

            deleted = 0
            for key in keys:
                # Check TTL
                ttl = redis_client.ttl(key)
                if ttl <= 0:
                    redis_client.delete(key)
                    deleted += 1

            return deleted

        except Exception as e:
            print(f"Error deleting expired sessions: {e}")
            return 0

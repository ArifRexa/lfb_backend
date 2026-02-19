"""
Base Agent class for building AI agents with LangChain and OpenAI.

This is a simplified base class focused on agent execution without tracking overhead.
Migrated to LangChain 1.0.1 using the new create_agent API.
"""

import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from django.conf import settings
from langchain_openai import ChatOpenAI
from langchain.agents import create_agent
from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    """
    Abstract base class for AI agents.

    Subclasses must implement:
    - get_system_prompt(): Return the system prompt
    - get_tools(): Return list of LangChain tools
    - prepare_input(): Transform input into prompt
    """

    # Override in subclasses
    agent_name: str = "base_agent"
    default_model: str = "gpt-4o"
    default_temperature: float = 0.1
    default_max_tokens: int = 4000
    default_recursion_limit: int = 50

    def __init__(
        self, model_name: str = None, temperature: float = None, max_tokens: int = None
    ):
        """
        Initialize the agent.

        Args:
            model_name: OpenAI model to use (default: gpt-4o)
            temperature: Temperature for LLM (default: 0.1)
            max_tokens: Max tokens for response (default: 4000)
        """
        self.model_name = model_name or self.default_model
        self.temperature = (
            temperature if temperature is not None else self.default_temperature
        )
        self.max_tokens = max_tokens or self.default_max_tokens
        self.llm = self._create_llm()

    def _create_llm(self) -> ChatOpenAI:
        """Create ChatOpenAI instance."""
        api_key = getattr(settings, "OPENAI_API_KEY", None)
        if not api_key:
            raise ValueError(
                "OPENAI_API_KEY not found in settings. "
                "Add it to your .env file: OPENAI_API_KEY='sk-proj-...'"
            )

        return ChatOpenAI(
            model=self.model_name,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            api_key=api_key,
        )

    @abstractmethod
    def get_system_prompt(self) -> str:
        """
        Return the system prompt for this agent.
        Should describe agent's role, capabilities, and guidelines.
        """
        pass

    @abstractmethod
    def get_tools(self) -> List[BaseTool]:
        """
        Return list of LangChain tools available to this agent.
        Tools define what actions the agent can take.
        """
        pass

    def prepare_input(self, **kwargs) -> str:
        """
        Transform input kwargs into a prompt string.
        Override in subclass for custom input processing.

        Args:
            **kwargs: Input parameters

        Returns:
            Formatted prompt string
        """
        return str(kwargs)

    def validate_input(self, **kwargs) -> bool:
        """
        Validate input before execution.
        Override in subclass for custom validation.

        Args:
            **kwargs: Input parameters

        Returns:
            True if valid, raises ValueError if invalid
        """
        return True

    def run(self, **kwargs) -> Dict[str, Any]:
        """
        Execute the agent with given input.

        Args:
            **kwargs: Input parameters for the agent

        Returns:
            Dictionary containing agent output
        """
        try:
            # Validate input
            self.validate_input(**kwargs)

            # Prepare prompt
            user_prompt = self.prepare_input(**kwargs)

            # Get tools
            tools = self.get_tools()
            logger.debug(
                "[%s] Loading %d tools: %s",
                self.agent_name,
                len(tools),
                [t.name for t in tools],
            )

            # Explicitly bind tools to the model
            # This ensures the LLM knows to use tool calling format
            # Force tool usage on first turn for product_order_generator
            if self.agent_name == "product_order_generator" and tools:
                # Force OpenAI to call at least one tool on first response
                model_with_tools = self.llm.bind_tools(tools, tool_choice="required")
                logger.debug(
                    "[%s] Tools bound to model with tool_choice='required': %s",
                    self.agent_name,
                    self.model_name,
                )
            else:
                model_with_tools = self.llm.bind_tools(tools)
                logger.debug(
                    "[%s] Tools bound to model: %s", self.agent_name, self.model_name
                )

            # Create agent using LangChain 1.0 API
            # The new create_agent replaces create_openai_tools_agent + AgentExecutor
            agent = create_agent(
                model=model_with_tools,
                tools=tools,
                system_prompt=self.get_system_prompt(),
                debug=True,
            )
            logger.debug("[%s] Agent graph created successfully", self.agent_name)

            # Execute agent - invoke returns a dictionary with 'messages' key
            logger.debug(
                "[%s] Invoking agent with recursion_limit=%d...",
                self.agent_name,
                self.default_recursion_limit,
            )
            result = agent.invoke(
                {"messages": [{"role": "user", "content": user_prompt}]},
                config={"recursion_limit": self.default_recursion_limit},
            )
            logger.info("[%s] Agent completed", self.agent_name)

            # Extract the final message content
            messages = result.get("messages", [])
            output = ""
            if messages:
                # The last message should be the AI's response
                last_message = messages[-1]
                if hasattr(last_message, "content"):
                    output = last_message.content
                elif isinstance(last_message, dict):
                    output = last_message.get("content", "")

            # Extract metrics from messages (tool calls are now in message content)
            metrics = self._extract_metrics_from_messages(messages)

            return {
                "success": True,
                "output": output,
                "metrics": metrics,
                "input": user_prompt,
            }

        except Exception as e:
            logger.error(
                "[%s] Agent execution failed: %s", self.agent_name, e, exc_info=True
            )

            import traceback as tb

            return {
                "success": False,
                "error": str(e),
                "traceback": tb.format_exc(),
            }

    def _extract_metrics_from_messages(self, messages: List) -> Dict[str, Any]:
        """
        Extract metrics from messages in LangChain 1.0 format.

        In v1.0, tool calls and results are embedded in the message history,
        not in intermediate_steps.
        """
        tool_calls = []
        tasks_created = []
        tasks_updated = []

        for message in messages:
            # Check for tool calls in the message
            if hasattr(message, "tool_calls") and message.tool_calls:
                for tool_call in message.tool_calls:
                    tool_name = (
                        tool_call.get("name", "unknown")
                        if isinstance(tool_call, dict)
                        else getattr(tool_call, "name", "unknown")
                    )
                    tool_calls.append(tool_name)

            # Check for ToolMessage (tool results)
            if (
                hasattr(message, "__class__")
                and message.__class__.__name__ == "ToolMessage"
            ):
                # Try to parse the content as it might contain result info
                content = message.content if hasattr(message, "content") else ""

                # Check if the message has tool_call_id to trace back to the tool
                if hasattr(message, "name"):
                    tool_name = message.name

                    # Parse content for task operations
                    if isinstance(content, str):
                        try:
                            # Try to parse as JSON if it looks like a dict
                            import json

                            if content.strip().startswith("{"):
                                result = json.loads(content)

                                if tool_name == "create_task" and isinstance(
                                    result, dict
                                ):
                                    if result.get("success"):
                                        tasks_created.append(result.get("task_id"))
                                elif tool_name in [
                                    "update_task",
                                    "update_task_status",
                                ] and isinstance(result, dict):
                                    if result.get("success"):
                                        tasks_updated.append(result.get("task_id"))
                        except:
                            pass

        return {
            "total_tool_calls": len(tool_calls),
            "tool_calls": tool_calls,
            "tasks_created": len(tasks_created),
            "tasks_updated": len(tasks_updated),
            "tasks_created_ids": tasks_created,
            "tasks_updated_ids": tasks_updated,
        }

    def __str__(self):
        return f"{self.agent_name} (model={self.model_name})"

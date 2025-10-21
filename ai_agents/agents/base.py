"""
Base Agent class for building AI agents with LangChain and OpenAI.

This is a simplified base class focused on agent execution without tracking overhead.
"""

import traceback
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from django.conf import settings
from langchain_openai import ChatOpenAI

# from langchain.agents import AgentExecutor, create_openai_tools_agent
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.tools import BaseTool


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

            # Create agent
            tools = self.get_tools()
            prompt = ChatPromptTemplate.from_messages(
                [
                    ("system", self.get_system_prompt()),
                    ("human", "{input}"),
                    MessagesPlaceholder(variable_name="agent_scratchpad"),
                ]
            )

            agent = create_openai_tools_agent(self.llm, tools, prompt)
            agent_executor = AgentExecutor(
                agent=agent,
                tools=tools,
                verbose=True,
                return_intermediate_steps=True,
                handle_parsing_errors=True,
            )

            # Execute agent
            result = agent_executor.invoke({"input": user_prompt})

            # Extract metrics from intermediate steps
            metrics = self._extract_metrics(result.get("intermediate_steps", []))

            return {
                "success": True,
                "output": result.get("output", ""),
                "metrics": metrics,
                "input": user_prompt,
            }

        except Exception as e:
            error_msg = f"{str(e)}\n{traceback.format_exc()}"
            print(f"❌ Agent execution failed: {error_msg}")

            return {
                "success": False,
                "error": str(e),
                "traceback": traceback.format_exc(),
            }

    def _extract_metrics(self, intermediate_steps: List) -> Dict[str, Any]:
        """Extract metrics from intermediate steps."""
        tool_calls = []
        tasks_created = []
        tasks_updated = []

        for step in intermediate_steps:
            if len(step) >= 2:
                action, result = step[0], step[1]
                tool_name = action.tool if hasattr(action, "tool") else "unknown"

                tool_calls.append(tool_name)

                # Track task operations
                if tool_name == "create_task" and isinstance(result, dict):
                    if result.get("success"):
                        tasks_created.append(result.get("task_id"))
                elif tool_name in ["update_task", "update_task_status"] and isinstance(
                    result, dict
                ):
                    if result.get("success"):
                        tasks_updated.append(result.get("task_id"))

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

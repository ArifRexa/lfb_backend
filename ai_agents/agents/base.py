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

from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.observability.metadata import langchain_run_config, resolve_model, resolve_provider

logger = logging.getLogger(__name__)


def get_llm(
    *,
    fast: bool = False,
    temperature: float = 0.1,
    max_tokens: int = 4000,
    model_override: Optional[str] = None,
):
    """Factory returning a LangChain chat model based on LLM_PROVIDER setting.

    fast=True picks the cheap/fast model (Haiku / gpt-4o-mini) for classifiers,
    summarizers, and shortcut routing.

    429 mitigation: on Anthropic, we configure max_retries + timeout so the
    anthropic-python client transparently retries with exponential backoff on
    rate-limit errors. Tune via ANTHROPIC_MAX_RETRIES / ANTHROPIC_REQUEST_TIMEOUT
    in settings. If you still see frequent 429s, the root cause is almost always
    per-minute RPM/ITPM quotas at your Anthropic org tier — a single Bravo chat
    turn fires 3-10 calls (router → classifier → agent decision → tool loop →
    summarizer), so moderate usage can exceed Tier 1 limits (50 RPM / 20k ITPM).
    Options: raise tier, lower BRAVO_PARALLEL_TOOL_CALLS, or enable prompt
    caching (separate follow-up).
    """
    provider = getattr(settings, "LLM_PROVIDER", "openai").lower()

    if provider == "anthropic":
        api_key = getattr(settings, "ANTHROPIC_API_KEY", "")
        if not api_key:
            logger.warning("ANTHROPIC_API_KEY missing — falling back to OpenAI")
            provider = "openai"
        else:
            try:
                from langchain_anthropic import ChatAnthropic
            except ImportError as exc:
                raise ImportError(
                    "langchain-anthropic not installed. Run: uv sync"
                ) from exc

            from ai_agents.config import HAIKU_MODEL, SONNET_MODEL

            model = model_override or (
                getattr(settings, "ANTHROPIC_MODEL_FAST", HAIKU_MODEL)
                if fast
                else getattr(settings, "ANTHROPIC_MODEL", SONNET_MODEL)
            )
            kwargs: Dict[str, Any] = {
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "api_key": api_key,
                # Built-in exponential backoff on 429/5xx. 8 retries ≈ up to
                # ~60s total delay in the worst case — enough to ride out a
                # per-minute RPM spike without surfacing the error to the user.
                "max_retries": getattr(settings, "ANTHROPIC_MAX_RETRIES", 8),
                "default_request_timeout": getattr(
                    settings, "ANTHROPIC_REQUEST_TIMEOUT", 60.0
                ),
            }
            logger.debug(
                "[get_llm] anthropic model=%s fast=%s max_retries=%s",
                model, fast, kwargs["max_retries"],
            )
            return ChatAnthropic(**kwargs)

    # OpenAI (default + fallback)
    api_key = getattr(settings, "OPENAI_API_KEY", "")
    if not api_key:
        raise ValueError(
            "Neither ANTHROPIC_API_KEY nor OPENAI_API_KEY set. "
            "Configure LLM_PROVIDER and the matching key in .env"
        )
    from ai_agents.config import OPENAI_MODEL, OPENAI_MODEL_FAST

    model = model_override or (
        getattr(settings, "OPENAI_MODEL_FAST", OPENAI_MODEL_FAST)
        if fast
        else getattr(settings, "OPENAI_MODEL", OPENAI_MODEL)
    )
    return ChatOpenAI(
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        api_key=api_key,
    )


def get_opus_llm(temperature: float = 0.1, max_tokens: int = 8000) -> Any:
    """Return the most powerful model for complex reasoning, provider-aware."""
    from ai_agents.config import OPUS_MODEL, OPENAI_MODEL_OPUS

    provider = getattr(settings, "LLM_PROVIDER", "openai").lower()
    if provider == "anthropic":
        model = getattr(settings, "ANTHROPIC_MODEL_OPUS", OPUS_MODEL)
    else:
        model = getattr(settings, "OPENAI_MODEL_OPUS", OPENAI_MODEL_OPUS)
    return get_llm(temperature=temperature, max_tokens=max_tokens, model_override=model)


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

    def _create_llm(self):
        """Create chat model via provider-aware factory."""
        # If subclass set an explicit OpenAI model name, honor it as override
        # only when the active provider is OpenAI (otherwise let provider pick).
        provider = getattr(settings, "LLM_PROVIDER", "openai").lower()
        override = self.model_name if provider == "openai" else None
        return get_llm(
            fast=False,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            model_override=override,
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
            parallel = getattr(settings, "BRAVO_PARALLEL_TOOL_CALLS", True)
            bind_kwargs: Dict[str, Any] = {}
            # parallel_tool_calls is OpenAI-specific; Anthropic parallels by default
            if parallel and getattr(settings, "LLM_PROVIDER", "openai").lower() == "openai":
                bind_kwargs["parallel_tool_calls"] = True

            if self.agent_name == "product_order_generator" and tools:
                model_with_tools = self.llm.bind_tools(
                    tools, tool_choice="required", **bind_kwargs
                )
                logger.debug(
                    "[%s] Tools bound (tool_choice=required, parallel=%s)",
                    self.agent_name,
                    parallel,
                )
            else:
                model_with_tools = self.llm.bind_tools(tools, **bind_kwargs)
                logger.debug(
                    "[%s] Tools bound (parallel=%s) on %s",
                    self.agent_name,
                    parallel,
                    self.model_name,
                )

            # Create agent using LangChain 1.0 API
            # The new create_agent replaces create_openai_tools_agent + AgentExecutor
            # VAULT_USAGE_PROMPT teaches every agent to consult the LFB vault
            # before punting on questions about LFB's people, vendors, or SOPs.
            agent = create_agent(
                model=model_with_tools,
                tools=tools,
                system_prompt=get_voice_prompt() + self.get_system_prompt() + VAULT_USAGE_PROMPT,
                debug=True,
            )
            logger.debug("[%s] Agent graph created successfully", self.agent_name)

            # Execute agent - invoke returns a dictionary with 'messages' key
            logger.debug(
                "[%s] Invoking agent with recursion_limit=%d...",
                self.agent_name,
                self.default_recursion_limit,
            )
            run_config = langchain_run_config(
                run_name=f"{self.agent_name}_run",
                operation_name=f"{self.agent_name}_run",
                agent_name=self.agent_name,
                provider=resolve_provider(),
                model=self.model_name or resolve_model(fast=False),
            )
            result = agent.invoke(
                {"messages": [{"role": "user", "content": user_prompt}]},
                config={**run_config, "recursion_limit": self.default_recursion_limit},
            )
            logger.info("[%s] Agent completed", self.agent_name)

            # Extract the final message content
            messages = result.get("messages", [])
            output = ""
            if messages:
                last_message = messages[-1]
                if hasattr(last_message, "content"):
                    from ai_agents.utils.llm_content import coerce_to_text
                    output = coerce_to_text(last_message.content)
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

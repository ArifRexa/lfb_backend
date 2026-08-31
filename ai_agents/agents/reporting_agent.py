"""
Reporting Agent

Handles all natural-language business analytics and reporting queries.
Unlike other agents that use a single LLM tool-loop, this agent runs a
full LangGraph pipeline (schema retrieval → planning → SQL → execute → format)
or falls back to ORM tools for common pre-built reports.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""
import logging
from datetime import date

from langchain.tools import BaseTool
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from ai_agents.config import REPORTING_FORCE_SQL_PIPELINE as _FORCE_SQL_PIPELINE

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.tools.shared_registry import get_shared_tools_for_agent
from ai_agents.utils.messages import (
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
    limit_message_history,
    sanitize_messages,
)

logger = logging.getLogger(__name__)


class ReportingAgent:
    """
    Natural-language reporting agent.

    Two execution modes:
    1. ORM tool mode (default): Haiku picks a pre-built ORM tool and returns
       structured data. Fast, cheap, safe — covers ~80% of reporting questions.
    2. Pipeline mode: `run_nl_pipeline()` runs the full LangGraph Agentic-RAG
       → SQL generation → validation → execution → formatting pipeline.
       Called explicitly (e.g. when the user's question is too complex for ORM tools).
    """

    agent_name = "reporting"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.0):
        self.llm = get_llm(fast=True, temperature=temperature, max_tokens=3000)
        self.tools = self._get_tools()
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]
        logger.debug(
            "[reporting_agent] initialized | tools=%s",
            [t.name for t in self.tools],
        )

    def _get_tools(self) -> list[BaseTool]:
        from ai_agents.reporting.tools import ORM_REPORTING_TOOLS
        return ORM_REPORTING_TOOLS + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        return f"""You are Bravo's business analytics specialist.
Today is {today}.

REPORT TYPES:
- TASK reports: use get_billable_tasks_report
- PROJECT reports: use get_project_time_tracking_report
- SHIPMENT reports: use get_shipment_report
- Revenue / billing: use get_client_billing
- Accounts receivable: use get_ar_aging
- Profitability / margins: use get_margin_summary
- Task completion: use get_task_throughput
- Personal / filtered hours (I, a named person, a task/project, last week): use get_logged_hours
- Team hours totals: use get_time_logged
- Vendor delivery: use get_vendor_lead_times
- Procurement spend: use get_vendor_spend
- Client orders: use get_client_co_history
- Inventory: use get_inventory_status
- Stock movements: use get_stock_movements

COLUMNS:
- Tasks: ID, Name, Project, Client, Due At, Assigned By, Assignee, Tracked Hours, Tracking Period, Invoice ID, Status, Created At, Updated At
- Projects: ID, Project, Client Name, Status, Tracked Hours, Tracking Period, Created At, Updated At
- Shipments: ID, Tracking Number, ShipStation ID, Status, Status Description, Client, Order, Recipient, Ship Via, Service, Zone, Subtotal, Tax Amount, Amount, Placed At, Delivered At, Created At

RULES:
- Use the appropriate tool for each report type
- Use limit=500 or higher to show all results
- Format numbers clearly: currency with $, percentages with %
"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        if _FORCE_SQL_PIPELINE:
            logger.info(
                "[reporting_agent] MODE=nl_pipeline (FORCED) | question=%r",
                user_message[:120],
            )
            result = self.run_nl_pipeline(question=user_message)
            answer = result.get("formatted_answer") or result.get("error") or "No results."
            updated_state = {**state, "messages": list(state.get("messages", []))}
            from langchain_core.messages import AIMessage as AI
            fake_ai = AI(content=answer)
            updated_state["messages"].append(HumanMessage(content=user_message))
            updated_state["messages"].append(fake_ai)
            return self._classify_response(fake_ai, updated_state)

        logger.info(
            "[reporting_agent] MODE=orm_tools | get_llm_decision | question=%r",
            user_message[:120],
        )

        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state)))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_DEFAULT)
        messages = sanitize_messages(messages)

        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = invoke_with_trace(

            llm_with_tools,

            messages,

            operation_name="agent_tool_loop",

            agent_name=self.agent_name,

            phase="decision",

        )

        # Log which tool(s) the LLM decided to call
        tool_calls = getattr(ai_message, "tool_calls", []) or []
        if tool_calls:
            for tc in tool_calls:
                logger.info(
                    "[reporting_agent] TOOL_CALL | tool=%r args=%s",
                    tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "?"),
                    tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", {}),
                )
        else:
            logger.info(
                "[reporting_agent] NO_TOOL_CALL | LLM responded directly | preview=%r",
                (ai_message.content or "")[:120],
            )

        messages.append(ai_message)
        updated_state = {**state, "messages": messages}
        return self._classify_response(ai_message, updated_state)

    def continue_with_tool_results(self, tool_results: list[ToolMessage], state: dict) -> dict:
        for tr in tool_results:
            content = tr.content if isinstance(tr.content, str) else str(tr.content)
            logger.info(
                "[reporting_agent] TOOL_RESULT | tool_call_id=%s preview=%r",
                getattr(tr, "tool_call_id", "?"),
                content[:200],
            )

        messages = list(state.get("messages", []))
        messages.extend(tool_results)

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state)))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_WITH_TOOLS)
        messages = sanitize_messages(messages)

        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = invoke_with_trace(

            llm_with_tools,

            messages,

            operation_name="agent_tool_loop",

            agent_name=self.agent_name,

            phase="continue",

        )

        tool_calls = getattr(ai_message, "tool_calls", []) or []
        if tool_calls:
            for tc in tool_calls:
                logger.info(
                    "[reporting_agent] FOLLOW_UP_TOOL_CALL | tool=%r args=%s",
                    tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "?"),
                    tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", {}),
                )
        else:
            logger.info(
                "[reporting_agent] FINAL_ANSWER | chars=%d preview=%r",
                len(ai_message.content or ""),
                (ai_message.content or "")[:120],
            )

        messages.append(ai_message)
        updated_state = {**state, "messages": messages}
        return self._classify_response(ai_message, updated_state)

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    def run_nl_pipeline(
        self,
        question: str,
        user_id: int | None = None,
        user_role: str | None = None,
        period: str | None = None,
    ) -> dict:
        """
        Run the full NL Reporting LangGraph pipeline for complex analytics questions.
        Returns the complete pipeline state including formatted_answer and follow_up_suggestions.

        user_id / user_role are optional — if omitted they are read from the
        acting-user contextvar set by the orchestrator engine.
        """
        from ai_agents.reporting.pipeline.graph import nl_reporting_graph
        from ai_agents.reporting.pipeline.state import NLReportingState
        from ai_agents.tools._scope import get_acting_user

        if user_id is None or user_role is None:
            acting = get_acting_user()
            if acting is not None:
                user_id = user_id or acting.id
                user_role = user_role or str(getattr(acting, "role", "owner"))

        resolved_role = user_role or "owner"

        logger.info(
            "[reporting_agent] MODE=nl_pipeline | START | question=%r user_id=%s user_role=%r period=%r",
            question[:120], user_id, resolved_role, period,
        )

        initial_state: NLReportingState = {
            "question": question,
            "user_id": user_id,
            "user_role": resolved_role,
            "period": period,
            "sub_queries": [],
            "retrieved_tables": [],
            "expanded_tables": [],
            "schema_context": "",
            "sql_plan": "",
            "sql": "",
            "validation_error": "",
            "repair_attempts": 0,
            "query_plan": "",
            "result_columns": [],
            "result_rows": [],
            "row_count": 0,
            "truncated": False,
            "formatted_answer": "",
            "follow_up_suggestions": [],
            "error": "",
            "pipeline_stage": "init",
        }

        from ai_agents.observability.metadata import langchain_run_config

        run_config = langchain_run_config(
            run_name="nl_reporting_pipeline",
            operation_name="nl_reporting_pipeline",
            agent_name="reporting_agent",
            user_id=user_id,
            session_id="none",
        )
        result = nl_reporting_graph.invoke(initial_state, config=run_config)

        logger.info(
            "[reporting_agent] MODE=nl_pipeline | DONE | stage=%s rows=%d error=%r sql=%r",
            result.get("pipeline_stage"),
            result.get("row_count", 0),
            result.get("error") or "none",
            (result.get("sql") or "")[:120].replace("\n", " "),
        )
        return result

    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        return classify_response(ai_message, state, self.agent_name)

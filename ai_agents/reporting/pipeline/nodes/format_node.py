"""
format_node — convert raw SQL results into a human-readable answer and
generate follow-up question suggestions via Haiku.
"""
import logging

from langchain_core.messages import SystemMessage, HumanMessage
from pydantic import BaseModel

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ..state import NLReportingState

logger = logging.getLogger(__name__)


class FormattedReport(BaseModel):
    answer: str
    follow_up_suggestions: list[str]


_FORMAT_SYSTEM = """
You are a business intelligence assistant delivering report results.
Given a business question, the SQL results (columns + rows), and whether the
results were truncated, produce:

1. answer: A concise, well-formatted answer in plain English.
   - Lead with the key insight/metric the user asked for
   - Include a compact markdown table for tabular data (max 20 rows shown)
   - If results were truncated, mention "showing top N results"
   - Use business language, not SQL/database terms
   - Bold the most important numbers

2. follow_up_suggestions: 2-3 natural follow-up questions the user might want
   to ask next, based on the data returned. Make them specific and actionable.

Write the answer in the user's business context — this is a project management
and design services company.
"""


def _build_result_summary(
    columns: list[str],
    rows: list[list],
    truncated: bool,
    max_display: int = 20,
) -> str:
    if not rows:
        return "No results returned."

    display_rows = rows[:max_display]
    header = " | ".join(columns)
    separator = " | ".join("---" for _ in columns)
    body = "\n".join(" | ".join(str(v) for v in row) for row in display_rows)
    table = f"{header}\n{separator}\n{body}"

    note = ""
    if truncated:
        note = f"\n(Results capped at {len(rows)} rows)"
    elif len(rows) > max_display:
        note = f"\n(Showing first {max_display} of {len(rows)} rows)"

    return table + note


def format_node(state: NLReportingState) -> dict:
    pipeline_error = state.get("error", "")
    question = state.get("question", "")
    columns = state.get("result_columns", [])
    rows = state.get("result_rows", [])
    truncated = state.get("truncated", False)

    logger.debug(
        "[format] START | question=%r has_error=%s rows=%d truncated=%s",
        question[:80] if question else "", bool(pipeline_error), len(rows), truncated,
    )

    # Surface pipeline error without an LLM call
    if pipeline_error:
        logger.warning(
            "[format] PIPELINE_ERROR | surfacing to user | stage=%r error=%r",
            state.get("pipeline_stage"), pipeline_error,
        )
        return {
            "formatted_answer": (
                f"I wasn't able to complete this report. "
                f"Reason: {pipeline_error}"
            ),
            "follow_up_suggestions": [
                "Can you rephrase the question?",
                "Try a simpler version of the question.",
            ],
            "pipeline_stage": "format",
        }

    if not rows:
        logger.info(
            "[format] NO_DATA | question=%r columns=%s",
            question[:80], columns,
        )
        return {
            "formatted_answer": (
                "No data was found matching your request for the given time period."
            ),
            "follow_up_suggestions": [
                "Try a broader date range.",
                "Check if the entity name is spelled correctly.",
            ],
            "pipeline_stage": "format",
        }

    result_text = _build_result_summary(columns, rows, truncated)
    prompt = (
        f"Question: {question}\n\n"
        f"SQL Results:\n{result_text}"
    )

    try:
        # max_tokens=1_000: answer (≤500 tokens) + 3 follow-ups (≤150 tokens each)
        structured = get_llm(fast=True, max_tokens=1_000).with_structured_output(FormattedReport)
        report: FormattedReport = invoke_with_trace(
            structured,
            [
                SystemMessage(content=_FORMAT_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_format_report",
            agent_name="nl_reporting",
            phase="llm",
            fast=True,
        )
        logger.info(
            "[format] OK | answer_chars=%d follow_ups=%d",
            len(report.answer), len(report.follow_up_suggestions),
        )
        return {
            "formatted_answer": report.answer,
            "follow_up_suggestions": report.follow_up_suggestions[:3],
            "pipeline_stage": "format",
        }
    except Exception as exc:
        logger.error(
            "[format] LLM_FAIL | falling back to plain table | error=%s rows=%d",
            exc, len(rows),
            exc_info=True,
        )
        return {
            "formatted_answer": f"Here are the results:\n\n{result_text}",
            "follow_up_suggestions": [],
            "pipeline_stage": "format",
        }

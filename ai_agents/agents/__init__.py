"""
AI Agent implementations.

Each agent is a specialized class that inherits from BaseAgent.
"""

from .base import BaseAgent
from .slack_project_task_agent import SlackProjectTaskAgent, run_slack_task_agent
from .gmail_project_task_agent import GmailProjectTaskAgent, run_gmail_task_agent
from .project_task_generator_agent import (
    ProjectTaskGeneratorAgent,
    generate_tasks_for_project,
)
from .document_analysis_agent import DocumentAnalysisAgent, analyze_document
from .task_revision_description_agent import (
    TaskRevisionDescriptionAgent,
    generate_revision_description,
)
from .professional_project_manager import ProfessionalProjectManagerAgent
from .task_management_agent import TaskManagementAgent


__all__ = [
    "BaseAgent",
    "SlackProjectTaskAgent",
    "run_slack_task_agent",
    "GmailProjectTaskAgent",
    "run_gmail_task_agent",
    "ProjectTaskGeneratorAgent",
    "generate_tasks_for_project",
    "DocumentAnalysisAgent",
    "analyze_document",
    "TaskRevisionDescriptionAgent",
    "generate_revision_description",
    "ProfessionalProjectManagerAgent",
    "TaskManagementAgent",
]

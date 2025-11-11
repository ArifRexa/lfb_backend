"""
AI Agent implementations.

Each agent is a specialized class that inherits from BaseAgent.
"""
from .base import BaseAgent
from .slack_project_task_agent import SlackProjectTaskAgent
from .project_task_generator_agent import ProjectTaskGeneratorAgent, generate_tasks_for_project
from .document_analysis_agent import DocumentAnalysisAgent, analyze_document
from .task_revision_description_agent import TaskRevisionDescriptionAgent, generate_revision_description

__all__ = [
    'BaseAgent',
    'SlackProjectTaskAgent',
    'ProjectTaskGeneratorAgent',
    'generate_tasks_for_project',
    'DocumentAnalysisAgent',
    'analyze_document',
    'TaskRevisionDescriptionAgent',
    'generate_revision_description',
]

"""
AI Agent implementations.

Each agent is a specialized class that inherits from BaseAgent.
"""
from .base import BaseAgent
from .slack_project_task_agent import SlackProjectTaskAgent

__all__ = [
    'BaseAgent',
    'SlackProjectTaskAgent',
]

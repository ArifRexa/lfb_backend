"""
AI Agents module for autonomous task execution using LangChain 1.0 and OpenAI.

This is a utility module (not a Django app) that provides AI agents to automate tasks.
Agents can analyze data, make decisions, and execute actions via tool calling.

Migrated to LangChain 1.0.1 with the new create_agent API.

Usage:
    from ai_agents.agents import SlackProjectTaskAgent

    agent = SlackProjectTaskAgent()
    result = agent.run(project_id=123, hours_back=24)
"""

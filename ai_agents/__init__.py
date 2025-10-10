"""
AI Agents module for autonomous task execution using LangChain and OpenAI.

This is a utility module (not a Django app) that provides AI agents to automate tasks.
Agents can analyze data, make decisions, and execute actions via tool calling.

Usage:
    from ai_agents.agents import SlackProjectTaskAgent

    agent = SlackProjectTaskAgent()
    result = agent.run(project_id=123, hours_back=24)
"""

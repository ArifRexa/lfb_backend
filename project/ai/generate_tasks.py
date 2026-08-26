import json
import logging
from project.models import Project, Task

from ai_agents.observability.openai_client import get_openai_client

client = get_openai_client()
model = "gpt-4o-mini"


def generate_tasks_for_project(project: Project, model=model):
    project_description = """
    I want to design a logo for my company that is modern, professional, and conveys creativity and trust.
    """

    # Prompt for generating tasks
    prompt = f"""
    You are a task generator. Based on the following input, create one or more actionable tasks.

    Input:
    \"\"\"{project_description}\"\"\"

    Output format:
    [ 
    {{ "name": "<TASK NAME>", "description": "<TASK DESCRIPTION>" }},
    {{ "name": "<TASK NAME>", "description": "<TASK DESCRIPTION>" }}
    ]

    Rules:
    - Each task should be concise but descriptive.
    - Include all necessary context from the input.
    - Return valid JSON only, no extra text.
    """

    # Send prompt to OpenAI
    response = client.responses.create(
        model=model,
        input=[{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
    )
    try:
        tasks = json.loads(response.output_text)
    except json.JSONDecodeError as e:
        logging.error(f"Failed to decode JSON response from OpenAI: {e}")
        tasks = []
    to_create_tasks = []
    for task in tasks:
        to_create_tasks.append(
            Task(
                name=task["name"],
                description=task["description"],
                project=project,
                is_ai_generated=True,
            )
        )
    return Task.objects.bulk_create(to_create_tasks)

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
    from ai_agents.services.estimation import apply_estimation_fields

    to_create_tasks = []
    for task in tasks:
        instance = Task(
            name=task["name"],
            description=task["description"],
            project=project,
            is_ai_generated=True,
        )
        # bulk_create bypasses Task.save() — populate estimation fields here (A2).
        apply_estimation_fields(instance)
        to_create_tasks.append(instance)
    created = Task.objects.bulk_create(to_create_tasks)
    # Post-create bulk_update ensures DB has the values even if the backend
    # ignored unsaved field state on insert in some Django versions.
    if created:
        Task.objects.bulk_update(
            created,
            ["task_type", "complexity", "estimated_hours"],
        )
    return created

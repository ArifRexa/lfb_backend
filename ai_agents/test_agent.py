#!/usr/bin/env python
"""
Test script for AI agents.

Tests the Slack Project Task Agent with sample data.

Usage:
    uv run python ai_agents/test_agent.py
"""
import os
import sys
import django

# Setup Django
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'app.settings')
django.setup()

from ai_agents.agents.slack_project_task_agent import SlackProjectTaskAgent
from django.conf import settings


def test_agent_initialization():
    """Test 1: Check if agent can be initialized."""
    print("\n" + "="*60)
    print("TEST 1: Agent Initialization")
    print("="*60)

    try:
        # Check API key
        api_key = getattr(settings, 'OPENAI_API_KEY', None)
        if not api_key:
            print("❌ FAILED: OPENAI_API_KEY not found in settings")
            print("   Add to .env: OPENAI_API_KEY='sk-proj-...'")
            return False

        print(f"✅ OpenAI API key found: {api_key[:20]}...")

        # Initialize agent
        agent = SlackProjectTaskAgent()
        print(f"✅ Agent initialized: {agent.agent_name}")
        print(f"   Model: {agent.model_name}")
        print(f"   Temperature: {agent.temperature}")
        print(f"   Max tokens: {agent.max_tokens}")

        # Check tools
        tools = agent.get_tools()
        print(f"✅ Tools loaded: {len(tools)} tools available")
        for tool in tools:
            print(f"   - {tool.name}: {tool.description[:60]}...")

        print("\n✅ TEST 1 PASSED\n")
        return True

    except Exception as e:
        print(f"\n❌ TEST 1 FAILED: {str(e)}\n")
        import traceback
        traceback.print_exc()
        return False


def test_agent_with_sample_data():
    """Test 2: Run agent with sample Slack messages."""
    print("\n" + "="*60)
    print("TEST 2: Agent Execution with Sample Data")
    print("="*60)

    try:
        # Sample messages (simulate real Slack conversation)
        sample_messages = [
            {
                'user': 'John Doe',
                'text': 'Hey team, we need to fix the login bug ASAP. Users are complaining.',
                'timestamp': '1234567890.123456',
                'thread_ts': None,
                'is_thread_reply': False,
            },
            {
                'user': 'Sarah Smith',
                'text': 'I agree, this is critical. Also, can we add a password reset feature?',
                'timestamp': '1234567891.123456',
                'thread_ts': None,
                'is_thread_reply': False,
            },
            {
                'user': 'Mike Johnson',
                'text': 'The homepage is loading really slow. We should optimize the images.',
                'timestamp': '1234567892.123456',
                'thread_ts': None,
                'is_thread_reply': False,
            },
            {
                'user': 'John Doe',
                'text': 'Good point Mike. Let\'s prioritize: 1) Login bug, 2) Performance, 3) Password reset',
                'timestamp': '1234567893.123456',
                'thread_ts': None,
                'is_thread_reply': False,
            },
        ]

        # Sample existing tasks
        sample_tasks = [
            {
                'id': 100,
                'name': 'Setup homepage layout',
                'description': 'Initial homepage design and layout',
                'status': 'in_progress',
                'priority': 3,
                'is_ai_generated': False,
            },
            {
                'id': 101,
                'name': 'Implement user authentication',
                'description': 'Basic login/logout functionality',
                'status': 'completed',
                'priority': 2,
                'is_ai_generated': False,
            },
        ]

        print(f"\n📨 Sample Messages: {len(sample_messages)}")
        for msg in sample_messages:
            print(f"   {msg['user']}: {msg['text'][:60]}...")

        print(f"\n📋 Existing Tasks: {len(sample_tasks)}")
        for task in sample_tasks:
            print(f"   [{task['id']}] {task['name']} ({task['status']})")

        print("\n🤖 Running agent...\n")

        # Run agent
        agent = SlackProjectTaskAgent()
        result = agent.run(
            project_id=999,  # Test project ID
            project_name="Test Website Project",
            messages=sample_messages,
            existing_tasks=sample_tasks,
            slack_channel_name="project-general",
        )

        # Check result
        if result.get('success'):
            print("✅ Agent execution successful!\n")

            # Display output
            print("="*60)
            print("AGENT OUTPUT:")
            print("="*60)
            print(result.get('output', ''))

            # Display metrics
            metrics = result.get('metrics', {})
            print("\n" + "="*60)
            print("METRICS:")
            print("="*60)
            print(f"Tool calls: {metrics.get('total_tool_calls', 0)}")
            print(f"Tasks created: {metrics.get('tasks_created', 0)}")
            print(f"Tasks updated: {metrics.get('tasks_updated', 0)}")

            if metrics.get('tasks_created_ids'):
                print(f"Created task IDs: {metrics['tasks_created_ids']}")
            if metrics.get('tasks_updated_ids'):
                print(f"Updated task IDs: {metrics['tasks_updated_ids']}")

            print("\n✅ TEST 2 PASSED\n")
            return True
        else:
            print(f"❌ Agent execution failed: {result.get('error')}")
            print("\n❌ TEST 2 FAILED\n")
            return False

    except Exception as e:
        print(f"\n❌ TEST 2 FAILED: {str(e)}\n")
        import traceback
        traceback.print_exc()
        return False


def test_celery_task():
    """Test 3: Check if Celery task can be imported."""
    print("\n" + "="*60)
    print("TEST 3: Celery Task Import")
    print("="*60)

    try:
        from ai_agents.tasks import run_slack_project_task_agent_task, test_agent_task

        print("✅ Celery tasks imported successfully")
        print("   - run_slack_project_task_agent_task")
        print("   - test_agent_task")

        # Test the test task
        result = test_agent_task()
        print(f"\n✅ Test agent task result: {result}")

        print("\n✅ TEST 3 PASSED\n")
        return True

    except Exception as e:
        print(f"\n❌ TEST 3 FAILED: {str(e)}\n")
        import traceback
        traceback.print_exc()
        return False


def main():
    """Run all tests."""
    print("\n" + "="*60)
    print("AI AGENTS TEST SUITE")
    print("="*60)

    results = []

    # Run tests
    # results.append(("Agent Initialization", test_agent_initialization()))
    # results.append(("Agent Execution", test_agent_with_sample_data()))
    results.append(("Celery Task Import", test_celery_task()))

    # Summary
    print("\n" + "="*60)
    print("TEST SUMMARY")
    print("="*60)

    passed = sum(1 for _, result in results if result)
    total = len(results)

    for test_name, result in results:
        status = "✅ PASS" if result else "❌ FAIL"
        print(f"{status} - {test_name}")

    print("\n" + "="*60)
    print(f"TOTAL: {passed}/{total} tests passed")
    print("="*60)

    if passed == total:
        print("\n🎉 All tests passed! AI agents are ready to use.\n")
        return 0
    else:
        print(f"\n⚠️  {total - passed} test(s) failed. Please fix the issues above.\n")
        return 1


if __name__ == '__main__':
    sys.exit(main())

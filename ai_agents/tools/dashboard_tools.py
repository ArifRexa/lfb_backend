"""
Dashboard / Executive Tools for AI Agents.

Provides tools for:
- "What needs attention today?"
- "What is at risk this week?"
- "What changed today?"
- Personal work summary
"""

from typing import Any, Dict, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# WHAT NEEDS ATTENTION
# =============================================================================


class GetAttentionItemsInput(BaseModel):
    user_id: Optional[int] = Field(default=None, description="Filter to a specific user's items")


class GetAttentionItemsTool(BaseTool):
    """Get items that need attention today. Read-only."""

    name: str = "get_attention_items"
    description: str = """
    "What needs attention today?" — returns overdue tasks, blocked items,
    tasks due today, dashboard awaiting-approval PROJECTS (status=pending;
    same as CEO "Awaiting approvals" widget), and PM task approvals
    (tasks_awaiting_pm_approval). Read-only.
    """
    args_schema: Type[BaseModel] = GetAttentionItemsInput

    def _run(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_sync(user_id)

    async def _arun(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(user_id)

    def _get_sync(self, user_id: Optional[int]) -> Dict[str, Any]:
        from django.utils import timezone
        from ai_agents.tools._scope import get_acting_user
        from project.constants import TaskStatusChoices
        from project.models import Task
        from project.services.dashboard_pending_projects import (
            pending_projects_for_dashboard,
        )

        today = timezone.now().date()
        result = {}

        # 1. Overdue tasks
        overdue_qs = Task.objects.select_related("project", "assignee").filter(
            due_at__date__lt=today
        ).exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED]
        )
        if user_id:
            overdue_qs = overdue_qs.filter(assignee_id=user_id)

        overdue_tasks = []
        for t in overdue_qs.order_by("due_at")[:10]:
            overdue_tasks.append({
                "id": t.id,
                "name": t.name,
                "project": t.project.name if t.project else None,
                "assignee": t.assignee.name if t.assignee else None,
                "due_date": str(t.due_at.date()) if t.due_at else None,
                "status": t.status,
                "days_overdue": (today - t.due_at.date()).days if t.due_at else None,
            })
        result["overdue_tasks"] = {"count": overdue_qs.count(), "items": overdue_tasks}

        # 2. Blocked tasks
        blocked_qs = Task.objects.select_related("project", "assignee").filter(
            status=TaskStatusChoices.BLOCKED
        )
        if user_id:
            blocked_qs = blocked_qs.filter(assignee_id=user_id)

        blocked_tasks = []
        for t in blocked_qs[:5]:
            blocked_tasks.append({
                "id": t.id,
                "name": t.name,
                "project": t.project.name if t.project else None,
                "assignee": t.assignee.name if t.assignee else None,
            })
        result["blocked_tasks"] = {"count": blocked_qs.count(), "items": blocked_tasks}

        # 3. Tasks due today
        due_today_qs = Task.objects.select_related("project", "assignee").filter(
            due_at__date=today
        ).exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED]
        )
        if user_id:
            due_today_qs = due_today_qs.filter(assignee_id=user_id)

        due_today = []
        for t in due_today_qs[:10]:
            due_today.append({
                "id": t.id,
                "name": t.name,
                "project": t.project.name if t.project else None,
                "status": t.status,
            })
        result["due_today"] = {"count": due_today_qs.count(), "items": due_today}

        acting_user = get_acting_user()
        result["awaiting_approval_projects"] = pending_projects_for_dashboard(
            acting_user
        )

        # PM workflow: tasks in awaiting_approval (not dashboard widget count)
        pm_pending_qs = Task.objects.select_related("project").filter(
            status=TaskStatusChoices.AWAITING_APPROVAL
        )
        result["tasks_awaiting_pm_approval"] = {"count": pm_pending_qs.count()}

        return result


# =============================================================================
# WHAT IS AT RISK THIS WEEK
# =============================================================================


class GetWeeklyRiskInput(BaseModel):
    pass


class GetWeeklyRiskTool(BaseTool):
    """Get items at risk this week. Read-only."""

    name: str = "get_weekly_risk"
    description: str = """
    "What is at risk this week?" — returns projects nearing deadlines,
    tasks due this week without progress, and incomplete items.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetWeeklyRiskInput

    def _run(self) -> Dict[str, Any]:
        return self._get_sync()

    async def _arun(self) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)()

    def _get_sync(self) -> Dict[str, Any]:
        from django.utils import timezone
        from datetime import timedelta
        from project.models import Task, Project
        from project.constants import TaskStatusChoices, ProjectStatusChoices

        today = timezone.now().date()
        # Calendar week (Mon–Sun) for "due this week" / "at risk this week".
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)

        result = {
            "week_start": str(week_start),
            "week_end": str(week_end),
        }

        # 1. Tasks due this calendar week not started
        at_risk_tasks = Task.objects.select_related("project", "assignee").filter(
            due_at__date__gte=week_start,
            due_at__date__lte=week_end,
            status=TaskStatusChoices.PENDING,
        )
        tasks_list = []
        for t in at_risk_tasks[:10]:
            tasks_list.append({
                "id": t.id,
                "name": t.name,
                "project": t.project.name if t.project else None,
                "assignee": t.assignee.name if t.assignee else None,
                "due_date": str(t.due_at.date()) if t.due_at else None,
                "status": t.status,
            })
        result["tasks_due_not_started"] = {"count": at_risk_tasks.count(), "items": tasks_list}

        # 2. Projects with deadlines in this calendar week
        projects_at_risk = Project.objects.select_related("client").filter(
            desired_due_date__gte=week_start,
            desired_due_date__lte=week_end,
        ).exclude(
            status__in=[ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED]
        )
        project_list = []
        for p in projects_at_risk[:10]:
            incomplete = p.tasks.exclude(
                status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED]
            ).count()
            project_list.append({
                "id": p.id,
                "name": p.name,
                "code": p.code,
                "client": p.client.name if p.client else None,
                "due_date": str(p.desired_due_date) if p.desired_due_date else None,
                "status": p.status,
                "incomplete_tasks": incomplete,
            })
        result["projects_nearing_deadline"] = {"count": projects_at_risk.count(), "items": project_list}

        # 3. Already overdue count
        overdue_count = Task.objects.filter(
            due_at__date__lt=today
        ).exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED]
        ).count()
        result["total_overdue_tasks"] = overdue_count

        return result


# =============================================================================
# WHAT CHANGED TODAY
# =============================================================================


class GetTodayChangesInput(BaseModel):
    pass


class GetTodayChangesTool(BaseTool):
    """Get what changed today across the system. Read-only."""

    name: str = "get_today_changes"
    description: str = """
    "What changed today?" — returns new projects, completed tasks,
    status changes, and recent activity from today.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetTodayChangesInput

    def _run(self) -> Dict[str, Any]:
        return self._get_sync()

    async def _arun(self) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)()

    def _get_sync(self) -> Dict[str, Any]:
        from django.utils import timezone
        from project.models import Task, Project
        from project.constants import TaskStatusChoices

        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)

        result = {}

        # 1. New projects created today
        new_projects = Project.objects.filter(created_at__gte=today_start).select_related("client")
        project_list = []
        for p in new_projects[:10]:
            project_list.append({
                "id": p.id,
                "name": p.name,
                "code": p.code,
                "client": p.client.name if p.client else None,
                "status": p.status,
            })
        result["new_projects"] = {"count": new_projects.count(), "items": project_list}

        # 2. Tasks completed today
        completed = Task.objects.filter(
            completed_at__gte=today_start
        ).select_related("project", "assignee")
        completed_list = []
        for t in completed[:10]:
            completed_list.append({
                "id": t.id,
                "name": t.name,
                "project": t.project.name if t.project else None,
                "assignee": t.assignee.name if t.assignee else None,
            })
        result["completed_tasks"] = {"count": completed.count(), "items": completed_list}

        # 3. Tasks updated today (any status change)
        updated_tasks = Task.objects.filter(
            updated_at__gte=today_start
        ).exclude(
            created_at__gte=today_start  # Exclude newly created
        ).count()
        result["updated_tasks_count"] = updated_tasks

        # 4. New tasks created today
        new_tasks = Task.objects.filter(created_at__gte=today_start).count()
        result["new_tasks_count"] = new_tasks

        return result


# =============================================================================
# PERSONAL WORK SUMMARY
# =============================================================================


class GetPersonalSummaryInput(BaseModel):
    user_id: Optional[int] = Field(
        default=None,
        description="User ID to get summary for. Pass user_id OR user_name OR email.",
    )
    user_name: Optional[str] = Field(
        default=None,
        description="Team member name (exact or partial). Pass user_id OR user_name OR email.",
    )
    email: Optional[str] = Field(
        default=None,
        description="Team member email. Pass user_id OR user_name OR email.",
    )


class GetPersonalSummaryTool(BaseTool):
    """Get personal work summary for a user. Read-only."""

    name: str = "get_personal_summary"
    description: str = """
    Get a user's personal work summary: tasks due today, overdue tasks,
    assigned projects, pending approvals, and blocked items.
    Pass user_id, user_name, or email — use search_team_members first if unsure.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetPersonalSummaryInput

    def _run(
        self,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
        email: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._get_sync(user_id=user_id, user_name=user_name, email=email)

    async def _arun(
        self,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
        email: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(
            user_id=user_id, user_name=user_name, email=email
        )

    def _get_sync(
        self,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
        email: Optional[str] = None,
    ) -> Dict[str, Any]:
        from ai_agents.tools.team_tools import resolve_staff_user

        user, error, candidates = resolve_staff_user(
            user_id=user_id, user_name=user_name, email=email
        )
        if error:
            result: Dict[str, Any] = {"error": error}
            if candidates:
                result["candidates"] = candidates
            return result
        user_id = user.id
        from django.utils import timezone
        from project.models import Task, Project
        from project.constants import TaskStatusChoices, ProjectStatusChoices

        today = timezone.now().date()
        result = {
            "user": {
                "id": user.id,
                "name": user.name,
                "email": user.email,
            }
        }

        # Tasks assigned to this user
        my_tasks = Task.objects.filter(assignee_id=user_id).select_related("project")

        # Due today
        due_today = my_tasks.filter(due_at__date=today).exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED]
        )
        result["due_today"] = [{
            "id": t.id, "name": t.name,
            "project": t.project.name if t.project else None,
            "status": t.status,
        } for t in due_today[:10]]

        # Overdue
        overdue = my_tasks.filter(due_at__date__lt=today).exclude(
            status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED]
        )
        result["overdue"] = [{
            "id": t.id, "name": t.name,
            "days_overdue": (today - t.due_at.date()).days if t.due_at else None,
            "project": t.project.name if t.project else None,
        } for t in overdue[:10]]

        # In-progress
        in_progress = my_tasks.filter(status=TaskStatusChoices.IN_PROGRESS)
        result["in_progress"] = [{
            "id": t.id, "name": t.name,
            "project": t.project.name if t.project else None,
        } for t in in_progress[:10]]

        # Blocked
        blocked = my_tasks.filter(status=TaskStatusChoices.BLOCKED)
        result["blocked"] = [{
            "id": t.id, "name": t.name,
            "project": t.project.name if t.project else None,
        } for t in blocked[:5]]

        # Active projects where user is an assignee (M2M, not assignee_id FK)
        active_projects = Project.objects.filter(
            assignees__id=user_id
        ).exclude(
            status__in=[ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED]
        ).distinct()
        result["active_projects"] = [{
            "id": p.id, "name": p.name, "code": p.code, "status": p.status,
        } for p in active_projects[:10]]

        result["summary"] = {
            "due_today_count": due_today.count(),
            "overdue_count": overdue.count(),
            "in_progress_count": in_progress.count(),
            "blocked_count": blocked.count(),
            "active_projects_count": active_projects.count(),
        }

        return result


# =============================================================================
# WEEKLY / DAILY AGENDA
# =============================================================================


class GetWeeklyAgendaInput(BaseModel):
    user_id: int = Field(description="User ID to get agenda for")
    scope: str = Field(
        default="auto",
        description="'full' (Monday briefing), 'lite' (daily), or 'auto' (full on Monday, lite otherwise)",
    )


class GetWeeklyAgendaTool(BaseTool):
    """Get user's weekly agenda / daily briefing. Read-only."""

    name: str = "get_weekly_agenda"
    description: str = """
    Get a user's weekly agenda or daily briefing. Returns action items
    (email + meetings), tasks due, unrouted emails, learning stats, and
    project health. Use for "what's my agenda?", "Monday rundown",
    "weekly briefing", "what should I focus on?". Read-only.
    """
    args_schema: Type[BaseModel] = GetWeeklyAgendaInput

    def _run(self, user_id: int, scope: str = "auto") -> Dict[str, Any]:
        return self._get_sync(user_id, scope)

    async def _arun(self, user_id: int, scope: str = "auto") -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(user_id, scope)

    def _get_sync(self, user_id: int, scope: str) -> Dict[str, Any]:
        from django.utils import timezone
        from integration.services.agenda import WeeklyAgendaService
        from user.models import User

        user = User.objects.filter(id=user_id).first()
        if not user:
            return {"error": f"User {user_id} not found"}

        if scope == "auto":
            scope = "full" if timezone.now().weekday() == 0 else "lite"

        if scope == "full":
            agenda = WeeklyAgendaService.build_full_agenda(user)
        else:
            agenda = WeeklyAgendaService.build_lite_agenda(user)

        if not WeeklyAgendaService.has_actionable_items(agenda):
            day_str = timezone.now().strftime("%B %d")
            title = "Weekly Agenda" if scope == "full" else "Daily Briefing"
            return {
                "title": f"{title} — {day_str}",
                "summary": "No actionable items right now. All clear!",
                "scope": scope,
            }

        text = WeeklyAgendaService.format_agenda_text(agenda, scope)
        day_str = timezone.now().strftime("%B %d")
        title = "Weekly Agenda" if scope == "full" else "Daily Briefing"

        return {
            "title": f"{title} — {day_str}",
            "summary": text,
            "scope": scope,
        }

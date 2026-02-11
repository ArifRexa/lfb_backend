"""
Utility for importing projects and tasks from Asana Excel exports.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from django.utils.dateparse import parse_date, parse_datetime
from django.utils.timezone import timedelta
import pandas as pd
from django.db import transaction
from django.utils import timezone

from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models.project import Project
from project.models.task import Task
from user.models import User
from django.utils import timezone
from project.constants import TaskStatusChoices
from project.models import Project
from user.models import User
from django.core.exceptions import ValidationError
from project.constants import ProjectStatusChoices
from user.models import ClientUser
from django.contrib.auth.hashers import make_password
from user.constants import UserRoleChoices
import pandas as pd
from django.utils.safestring import mark_safe
import html

logger = logging.getLogger(__name__)


class AsanaExcelImporter:
    """Import projects and tasks from Asana Excel files."""

    def __init__(self, client_email: str | None = None):
        """
        Initialize the importer.

        Args:
            client_email: Email of the client who owns the projects.
                         If None, projects will be created without a client.
        """
        self.client = None
        if client_email:
            try:
                self.client = User.objects.get(email=client_email)
            except User.DoesNotExist:
                logger.warning(f"Client with email {client_email} not found")

        self.stats = {
            "projects_created": 0,
            "projects_updated": 0,
            "tasks_created": 0,
            "tasks_updated": 0,
            "errors": [],
        }
        self.user_cache: dict[str, User | None] = {}
        self.task_name_to_id: dict[str, int] = {}

    def import_from_file(
        self, file_path: str | Path, project_name: str | None = None
    ) -> dict[str, Any]:
        """
        Import a single Excel file.

        Args:
            file_path: Path to the Excel file
            project_name: Name for the project. If None, uses the filename.

        Returns:
            Dict with import statistics
        """
        file_path = Path(file_path)

        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        if not project_name:
            project_name = file_path.stem.replace("_", " ")

        logger.info(f"Importing project '{project_name}' from {file_path}")

        try:
            # Read the Excel file
            df = pd.read_excel(file_path, header=1)

            # Set proper column names from first row
            df.columns = df.iloc[0].tolist()
            df = df.iloc[1:]

            # Reset stats for this file
            self.task_name_to_id.clear()

            with transaction.atomic():
                project = self._get_or_create_project(project_name, df)
                self._import_tasks(project, df)

            logger.info(
                f"Successfully imported {self.stats['tasks_created']} tasks "
                f"for project '{project_name}'"
            )

        except Exception as e:
            error_msg = f"Error importing {file_path}: {str(e)}"
            logger.error(error_msg)
            self.stats["errors"].append(error_msg)

        return self.stats

    def import_from_folder(self, folder_path: str | Path) -> dict[str, Any]:
        """
        Import all Excel files from a folder.

        Args:
            folder_path: Path to folder containing Excel files

        Returns:
            Dict with import statistics
        """
        folder_path = Path(folder_path)

        if not folder_path.exists() or not folder_path.is_dir():
            raise ValueError(f"Invalid folder path: {folder_path}")

        excel_files = list(folder_path.glob("*.xlsx"))

        if not excel_files:
            logger.warning(f"No Excel files found in {folder_path}")
            return self.stats

        logger.info(f"Found {len(excel_files)} Excel files to import")

        for excel_file in excel_files:
            self.import_from_file(excel_file)

        return self.stats

    def _get_or_create_project(self, project_name: str, df: pd.DataFrame) -> Project:
        """Get or create a project."""
        # Try to find existing project by name and client
        query = {"name": project_name}
        if self.client:
            query["client"] = self.client

        project, created = Project.objects.get_or_create(
            **query,
            defaults={
                "client": self.client,
                "description": f"Imported from Asana Excel export",
                "status": ProjectStatusChoices.IN_PROGRESS,
            },
        )

        if created:
            self.stats["projects_created"] += 1
            logger.info(f"Created project: {project_name}")
        else:
            self.stats["projects_updated"] += 1
            logger.info(f"Using existing project: {project_name}")

        return project

    def _import_tasks(self, project: Project, df: pd.DataFrame) -> None:
        """Import tasks from DataFrame."""
        # First pass: Create all tasks without parent relationships
        for idx, row in df.iterrows():
            try:
                task_name = self._get_value(row, "Name")
                if not task_name or pd.isna(task_name):
                    continue

                # Check if task already exists
                task = Task.objects.filter(project=project, name=task_name).first()

                if task:
                    self._update_task(task, row)
                else:
                    task = self._create_task(project, row)

                # Store task for parent relationship mapping
                self.task_name_to_id[task_name] = task.id

            except Exception as e:
                error_msg = f"Error importing task at row {idx}: {str(e)}"
                logger.error(error_msg)
                self.stats["errors"].append(error_msg)

        # Second pass: Set parent relationships and dependencies
        for idx, row in df.iterrows():
            try:
                task_name = self._get_value(row, "Name")
                if not task_name or pd.isna(task_name):
                    continue

                task_id = self.task_name_to_id.get(task_name)
                if not task_id:
                    continue

                task = Task.objects.get(id=task_id)
                update_fields = []

                # Set parent task if exists
                parent_task_name = self._get_value(row, "Parent task")
                if parent_task_name and not pd.isna(parent_task_name):
                    parent_id = self.task_name_to_id.get(parent_task_name)
                    if parent_id and task.parent_id != parent_id:
                        task.parent_id = parent_id
                        update_fields.append("parent")

                # Set dependencies (Blocked By)
                blocked_by = self._get_value(row, "Blocked By (Dependencies)")
                if blocked_by and not pd.isna(blocked_by):
                    # Can be a single task name or comma-separated list
                    # For now, we'll use the first dependency (Task model supports one depends_on)
                    dependency_names = str(blocked_by).split(",")
                    dependency_name = dependency_names[0].strip()

                    dependency_id = self.task_name_to_id.get(dependency_name)
                    if dependency_id and task.depends_on_id != dependency_id:
                        task.depends_on_id = dependency_id
                        update_fields.append("depends_on")

                        # Set dependent status to COMPLETED (task can start when dependency completes)
                        if not task.dependent_status:
                            task.dependent_status = TaskStatusChoices.COMPLETED
                            update_fields.append("dependent_status")

                        # Update task status to BLOCKED if not already completed
                        if task.status not in [
                            TaskStatusChoices.COMPLETED,
                            TaskStatusChoices.CANCELLED,
                        ]:
                            # Check if dependency is completed
                            dependency = Task.objects.get(id=dependency_id)
                            if dependency.status != TaskStatusChoices.COMPLETED:
                                task.status = TaskStatusChoices.BLOCKED
                                update_fields.append("status")

                                # Set blocked timestamp
                                if not task.blocked_at:
                                    task.blocked_at = timezone.now()
                                    update_fields.append("blocked_at")

                if update_fields:
                    task.save(update_fields=list(set(update_fields)))

            except Exception as e:
                error_msg = f"Error setting relationships for row {idx}: {str(e)}"
                logger.error(error_msg)
                self.stats["errors"].append(error_msg)

    def _create_task(self, project: Project, row: pd.Series) -> Task:
        """Create a new task from row data."""
        task_data = self._parse_task_data(project, row)
        task = Task.objects.create(**task_data)
        self.stats["tasks_created"] += 1
        logger.debug(f"Created task: {task.name}")
        return task

    def _update_task(self, task: Task, row: pd.Series) -> None:
        """Update an existing task from row data."""
        task_data = self._parse_task_data(task.project, row)

        # Remove fields that shouldn't be updated
        task_data.pop("project", None)

        # Update task fields
        updated = False
        for field, value in task_data.items():
            if getattr(task, field) != value:
                setattr(task, field, value)
                updated = True

        if updated:
            task.save()
            self.stats["tasks_updated"] += 1
            logger.debug(f"Updated task: {task.name}")

    def _parse_task_data(self, project: Project, row: pd.Series) -> dict[str, Any]:
        """Parse task data from Excel row."""
        task_name = self._get_value(row, "Name")
        notes = self._get_value(row, "Notes", "")
        section = self._get_value(row, "Section/Column", "")
        blocking = self._get_value(row, "Blocking (Dependencies)", "")

        # Combine notes, section, and blocking info into description
        description_parts = []
        if section:
            description_parts.append(f"Section: {section}")
        if notes:
            description_parts.append(notes)
        if blocking:
            description_parts.append(f"🚧 Blocking Tasks: {blocking}")
        description = "\n\n".join(description_parts)

        # Get assignee
        assignee_email = self._get_value(row, "Assignee Email")
        assignee = self._get_user_by_email(assignee_email) if assignee_email else None

        # Get dates
        due_date = self._parse_datetime(row, "Due Date")
        completed_at = self._parse_datetime(row, "Completed At")

        # Determine status
        status = TaskStatusChoices.PENDING
        if completed_at:
            status = TaskStatusChoices.COMPLETED
        elif assignee:
            status = TaskStatusChoices.IN_PROGRESS

        task_data = {
            "project": project,
            "name": task_name,
            "description": description,
            "assignee": assignee,
            "due_at": due_date,
            "status": status,
        }

        # Set timestamp fields based on status
        if completed_at:
            task_data["completed_at"] = completed_at
        if status == TaskStatusChoices.IN_PROGRESS:
            task_data["in_progress_at"] = timezone.now()

        return task_data

    def _get_user_by_email(self, email: str) -> User | None:
        """Get user by email with caching."""
        if not email or pd.isna(email):
            return None

        email = str(email).strip().lower()

        if email not in self.user_cache:
            try:
                user = User.objects.get(email__iexact=email)
                self.user_cache[email] = user
            except User.DoesNotExist:
                logger.warning(f"User not found: {email}")
                self.user_cache[email] = None

        return self.user_cache[email]

    @staticmethod
    def _get_value(row: pd.Series, column: str, default: Any = None) -> Any:
        """Safely get value from row."""
        try:
            value = row.get(column, default)
            if pd.isna(value):
                return default
            return value
        except Exception:
            return default

    @staticmethod
    def _parse_datetime(row: pd.Series, column: str) -> datetime | None:
        """Parse datetime from Excel column."""
        value = AsanaExcelImporter._get_value(row, column)
        if not value or pd.isna(value):
            return None

        try:
            if isinstance(value, datetime):
                # Make timezone aware
                if timezone.is_naive(value):
                    return timezone.make_aware(value)
                return value
            elif isinstance(value, str):
                dt = pd.to_datetime(value)
                if timezone.is_naive(dt):
                    return timezone.make_aware(dt)
                return dt
        except Exception as e:
            logger.warning(f"Error parsing datetime from {column}: {e}")
            return None

        return None


user_list = User.objects.in_bulk(field_name="email")

EXCEL_STATUS_TO_TASK_STATUS: dict[str, TaskStatusChoices] = {
    "3rd email follow up sent": TaskStatusChoices.IN_PROGRESS,
    "arrived at lfb": TaskStatusChoices.IN_PROGRESS,
    "discuss in status": TaskStatusChoices.PENDING,
    "fix problem with product": TaskStatusChoices.IN_PROGRESS,
    "gathering assets & info, intro call/meeting made": TaskStatusChoices.PENDING,
    "in clients hands": TaskStatusChoices.REVIEW,
    "in design": TaskStatusChoices.IN_PROGRESS,
    "in development": TaskStatusChoices.IN_PROGRESS,
    "in production": TaskStatusChoices.IN_PROGRESS,
    "in transit/install": TaskStatusChoices.IN_PROGRESS,
    "intro call/meeting made": TaskStatusChoices.PENDING,
    "intro call/meeting made, gathering assets & info": TaskStatusChoices.PENDING,
    "intro email sent": TaskStatusChoices.PENDING,
    "meeting w/ client": TaskStatusChoices.IN_PROGRESS,
    "need more info": TaskStatusChoices.PENDING,
    "need to start": TaskStatusChoices.PENDING,
    "needs content": TaskStatusChoices.PENDING,
    "needs edits": TaskStatusChoices.REVISIONS_REQUIRED,
    "on hold": TaskStatusChoices.PAUSED,
    "ongoing": TaskStatusChoices.IN_PROGRESS,
    "out for client approval": TaskStatusChoices.REVIEW,
    "posted": TaskStatusChoices.COMPLETED,
    "researching": TaskStatusChoices.PENDING,
    "reviewing": TaskStatusChoices.REVIEW,
    "scheduled": TaskStatusChoices.PENDING,
    "vendor quote requested": TaskStatusChoices.PENDING,
    "waiting on client": TaskStatusChoices.BLOCKED,
    "approved": TaskStatusChoices.COMPLETED,
}


def create_with_custom_timestamp(
    instance,
    created_at_field="created_at",
    updated_at_field="updated_at",
):
    # Temporarily set auto_now_add to False
    created_at_original_field = instance._meta.get_field(created_at_field)
    updated_at_original_field = instance._meta.get_field(updated_at_field)
    original_auto_now_add = created_at_original_field.auto_now_add
    original_auto_now = updated_at_original_field.auto_now

    setattr(created_at_original_field, "auto_now_add", False)
    setattr(updated_at_original_field, "auto_now", False)
    try:
        instance.save()
    finally:
        setattr(created_at_original_field, "auto_now_add", original_auto_now_add)
        setattr(updated_at_original_field, "auto_now", original_auto_now)


def text_to_html_safe(text: str) -> str:
    if text is None:
        return ""
    return mark_safe(html.escape(text).replace("\n", "<br>"))


def to_current_tz(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if timezone.is_naive(value):
        return timezone.make_aware(value, timezone.get_current_timezone())
    return value.astimezone(timezone.get_current_timezone())


def create_tasks(df, status_col="Stage", project=None):
    since = timezone.now() - timedelta(days=30)
    tasks = []
    date_cols = ["Created At", "Last Modified", "Completed At", "Due Date"]

    df[date_cols] = df[date_cols].apply(
        pd.to_datetime,
        errors="coerce",  # invalid strings → NaT
        utc=True,  # very important
    )
    df.replace({pd.NaT: None}, inplace=True)

    def find_parent_task(task_name):
        if parent_task := next(filter(lambda x: x.name == task_name, tasks), None):
            if parent_task.parent:
                return parent_task.parent
            else:
                return parent_task

    def find_blocked_by_task(task_name):
        if blocking_task := next(filter(lambda x: x.name == task_name, tasks), None):
            if blocking_task:
                return blocking_task

    for i in df.to_dict(orient="records"):
        created_at = to_current_tz(i.get("Created At"))
        updated_at = to_current_tz(i.get("Last Modified"))
        completed_at = to_current_tz(i.get("Completed At"))
        due_at = to_current_tz(i.get("Due Date"))
        description = (
            text_to_html_safe(i.get("Notes")) if isinstance(i.get("Notes"), str) else ""
        )
        status = (
            EXCEL_STATUS_TO_TASK_STATUS.get(
                i.get(status_col).lower(), TaskStatusChoices.PENDING
            )
            if i.get(status_col) and isinstance(i.get(status_col), str)
            else TaskStatusChoices.PENDING
        )
        task = Task(
            name=i.get("Name") or "Untitled",
            assignee=user_list.get(i.get("Assignee Email")),
            status=status,
            completed_at=completed_at,
            created_at=created_at or timezone.now(),
            updated_at=updated_at or timezone.now(),
            due_at=due_at,
            project=project,
            description=description,
        )
        if parent_task_name := i.get("Parent task"):
            task.parent = find_parent_task(parent_task_name)
        if blocked_by_task_name := i.get("Blocked By (Dependencies)"):
            blocked_by_task = find_blocked_by_task(blocked_by_task_name)
            if task.parent != blocked_by_task:
                task.depends_on = blocked_by_task
                task.dependent_status = TaskStatusChoices.COMPLETED
        if task.updated_at < since:
            # Mark as archived if not updated recently (30 days). -Andrew, 20 Jan, 2026
            task.status = TaskStatusChoices.ARCHIVED
            task.archived_at = timezone.now()
        tasks.append(task)

    for task in tasks:
        try:
            create_with_custom_timestamp(task)
        except ValidationError:
            task.name = task.name[:255]
            task.description = task.name + "\n" + task.description
            create_with_custom_timestamp(task)


def import_asana_excel(file_path, project=None, client=None):
    df = pd.read_excel(file_path, header=2)
    status_col = ""
    if "Stage" in df.columns:
        status_col = "Stage"
    elif "Status" in df.columns:
        status_col = "Status"
    create_tasks(df=df, status_col=status_col, project=project)

from __future__ import annotations

import argparse
import datetime as dt
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, Task
from user.models import User

logger = logging.getLogger(__name__)

SECTION_STATUS_MAP: dict[str, str] = {
    "incoming": TaskStatusChoices.PENDING,
    "outgoing": TaskStatusChoices.IN_PROGRESS,
    "invoicing": TaskStatusChoices.REVIEW,
}
DEFAULT_PROJECT_NAME = "Asana Import"
EXTERNAL_ID_TEMPLATE = "[Asana Task ID: {external_id}]"


@dataclass
class AsanaTaskRow:
    task_id: str
    name: str
    project_name: str
    section: str | None
    assignee_name: str | None
    assignee_email: str | None
    created_at: dt.datetime | None
    completed_at: dt.datetime | None
    last_modified: dt.datetime | None
    start_at: dt.datetime | None
    due_at: dt.datetime | None
    notes: str | None
    tags: str | None
    parent_task_name: str | None
    parent_task_id: str | None
    blocked_by_name: str | None
    blocked_by_id: str | None


class AsanaTaskImporter:
    def __init__(
        self,
        excel_path: Path,
        *,
        limit: int | None = None,
        dry_run: bool = False,
        project_override: str | None = None,
        project: Project | None = None,
        sheet_name: str | None = None,
    ) -> None:
        self.excel_path = excel_path
        self.limit = limit
        self.dry_run = dry_run
        self.project_override = project_override
        self.project = project
        self.sheet_name = sheet_name
        self.rows: list[AsanaTaskRow] = []
        self.tasks_by_external_id: dict[str, Task] = {}
        self.missing_assignees: set[str] = set()
        self.stats = {
            "projects_created": 0,
            "tasks_created": 0,
            "tasks_updated": 0,
            "parents_linked": 0,
            "dependencies_linked": 0,
        }

    def execute(self) -> dict:
        self.load_rows()
        row_count = len(self.rows)
        if not self.rows:
            logger.warning("No tasks found in %s", self.excel_path)
            return {"dry_run": self.dry_run, "rows": 0, "projects": {}}

        rows_by_project = self._group_rows()
        project_counts = {
            name: len(rows) for name, rows in rows_by_project.items()
        }
        if self.dry_run:
            self.print_preview(rows_by_project)
            return {
                "dry_run": True,
                "rows": row_count,
                "projects": project_counts,
            }
        self.import_rows(rows_by_project)
        summary = {
            "dry_run": False,
            "rows": row_count,
            "projects": project_counts,
            "stats": self.stats.copy(),
            "missing_assignees": sorted(self.missing_assignees),
        }
        self.print_summary(summary)
        return summary

    def load_rows(self) -> None:
        if not self.excel_path.exists():
            raise FileNotFoundError(f"{self.excel_path} does not exist")

        logger.info("Reading %s", self.excel_path)
        if self.sheet_name:
            try:
                df = pd.read_excel(
                    self.excel_path, sheet_name=self.sheet_name, header=2
                )
            except ValueError:
                workbook = pd.ExcelFile(self.excel_path)
                fallback_sheet = workbook.sheet_names[0]
                logger.warning(
                    "Sheet '%s' not found in %s. Falling back to '%s'.",
                    self.sheet_name,
                    self.excel_path,
                    fallback_sheet,
                )
                df = workbook.parse(fallback_sheet, header=2)
        else:
            df = pd.read_excel(self.excel_path, sheet_name=0, header=2)
        df = df[df["Name"].notna()].copy()
        df["Task ID"] = df["Task ID"].astype(str).str.strip()
        df["Name"] = df["Name"].astype(str).str.strip()
        df = df[df["Task ID"] != ""]
        if self.limit:
            df = df.head(self.limit)

        name_to_task_id: dict[str, str] = {}
        for _, record in df.iterrows():
            name = str(record["Name"]).strip()
            if name and name not in name_to_task_id:
                name_to_task_id[name] = str(record["Task ID"]).strip()

        rows: list[AsanaTaskRow] = []
        for _, record in df.iterrows():
            task_id = str(record["Task ID"]).strip()
            name = str(record["Name"]).strip()
            if not (task_id and name):
                continue

            project_name = self.project_override or self._clean_text(record.get("Projects"))
            if not project_name:
                project_name = DEFAULT_PROJECT_NAME

            row = AsanaTaskRow(
                task_id=task_id,
                name=name,
                project_name=project_name,
                section=self._clean_text(record.get("Section/Column")),
                assignee_name=self._clean_text(record.get("Assignee")),
                assignee_email=self._clean_text(record.get("Assignee Email")),
                created_at=self._to_datetime(record.get("Created At")),
                completed_at=self._to_datetime(record.get("Completed At")),
                last_modified=self._to_datetime(record.get("Last Modified")),
                start_at=self._to_datetime(record.get("Start Date")),
                due_at=self._to_datetime(record.get("Due Date")),
                notes=self._clean_text(record.get("Notes")),
                tags=self._clean_text(record.get("Tags")),
                parent_task_name=self._clean_text(record.get("Parent task")),
                parent_task_id=None,
                blocked_by_name=self._clean_text(record.get("Blocked By (Dependencies)")),
                blocked_by_id=None,
            )
            if row.parent_task_name:
                row.parent_task_id = name_to_task_id.get(row.parent_task_name)
            if row.blocked_by_name:
                row.blocked_by_id = name_to_task_id.get(row.blocked_by_name)
            rows.append(row)

        self.rows = rows
        logger.info("Prepared %s rows for import", len(self.rows))

    def import_rows(self, rows_by_project: dict[str, list[AsanaTaskRow]]) -> None:
        with transaction.atomic():
            for project_name, rows in rows_by_project.items():
                if self.project:
                    if project_name != self.project.name:
                        logger.warning(
                            "Skipping project %s because importer is scoped to %s",
                            project_name,
                            self.project.name,
                        )
                        continue
                    project = self.project
                else:
                    project = self.ensure_project(project_name, rows)
                for row in rows:
                    task = self.create_or_update_task(project, row)
                    self.tasks_by_external_id[row.task_id] = task
        self.apply_relationships()

    def ensure_project(
        self, project_name: str, rows: Iterable[AsanaTaskRow]
    ) -> Project:
        rows = list(rows)
        created_dates = sorted([row.created_at for row in rows if row.created_at])
        start_dates = sorted([row.start_at for row in rows if row.start_at])
        due_dates = sorted([row.due_at for row in rows if row.due_at])

        project_defaults = {
            "description": f"Imported from {self.excel_path.name} on {timezone.now():%Y-%m-%d}.",
            "status": (
                ProjectStatusChoices.COMPLETED
                if rows and all(row.completed_at for row in rows)
                else ProjectStatusChoices.IN_PROGRESS
            ),
            "pending_at": created_dates[0] if created_dates else timezone.now(),
            "start_date": self._first_date(created_dates) or self._first_date(start_dates),
            "est_end_date": self._first_date(due_dates),
            "desired_due_date": self._first_date(due_dates),
        }

        project, created = Project.objects.get_or_create(
            name=project_name,
            defaults=project_defaults,
        )
        if created:
            self.stats["projects_created"] += 1
            logger.info("Created project %s", project_name)
        else:
            updates: list[str] = []
            if not project.start_date and project_defaults["start_date"]:
                project.start_date = project_defaults["start_date"]
                updates.append("start_date")
            if not project.est_end_date and project_defaults["est_end_date"]:
                project.est_end_date = project_defaults["est_end_date"]
                updates.append("est_end_date")
            if not project.desired_due_date and project_defaults["desired_due_date"]:
                project.desired_due_date = project_defaults["desired_due_date"]
                updates.append("desired_due_date")
            if updates:
                project.save(update_fields=updates)
        return project

    def create_or_update_task(self, project: Project, row: AsanaTaskRow) -> Task:
        marker = EXTERNAL_ID_TEMPLATE.format(external_id=row.task_id)
        description = self._build_description(row, marker)
        status = self._determine_status(row)
        assignee = self._resolve_assignee(row)

        existing = Task.objects.filter(
            project=project,
            description__icontains=marker,
        ).first()

        if existing:
            updates: list[str] = []
            if existing.status != status:
                existing.status = status
                updates.append("status")
            if row.due_at and existing.due_at != row.due_at:
                existing.due_at = row.due_at
                updates.append("due_at")
            if assignee and existing.assignee_id != assignee.id:
                existing.assignee = assignee
                updates.append("assignee")
            if row.completed_at and existing.completed_at != row.completed_at:
                existing.completed_at = row.completed_at
                updates.append("completed_at")
            if updates:
                existing.save(update_fields=updates)
                self.stats["tasks_updated"] += 1
            return existing

        task = Task(
            project=project,
            name=row.name,
            description=description,
            status=status,
            due_at=row.due_at,
            pending_at=row.created_at or row.start_at,
            completed_at=row.completed_at,
            assignee=assignee,
            priority=self._determine_priority(row),
        )
        task.save()
        self.stats["tasks_created"] += 1
        return task

    def apply_relationships(self) -> None:
        for row in self.rows:
            task = self.tasks_by_external_id.get(row.task_id)
            if not task:
                continue
            updates: list[str] = []
            if row.parent_task_id:
                parent = self.tasks_by_external_id.get(row.parent_task_id)
                if parent and task.parent_id != parent.id:
                    task.parent = parent
                    updates.append("parent")
                    self.stats["parents_linked"] += 1
            if row.blocked_by_id:
                dependency = self.tasks_by_external_id.get(row.blocked_by_id)
                if dependency and task.depends_on_id != dependency.id:
                    task.depends_on = dependency
                    task.dependent_status = TaskStatusChoices.COMPLETED
                    updates.extend(["depends_on", "dependent_status"])
                    self.stats["dependencies_linked"] += 1
            if updates:
                task.save(update_fields=updates)

    def print_preview(self, rows_by_project: dict[str, list[AsanaTaskRow]]) -> None:
        logger.info(
            "Dry run: %s project(s), %s total tasks",
            len(rows_by_project),
            len(self.rows),
        )
        for project_name, rows in rows_by_project.items():
            samples = ", ".join(row.name for row in rows[:3])
            logger.info("  %s -> %s task(s) (sample: %s)", project_name, len(rows), samples)

    def print_summary(self, summary: dict) -> None:
        logger.info(
            "Import complete – projects created: %(projects_created)s, tasks created: %(tasks_created)s, "
            "tasks updated: %(tasks_updated)s, parents linked: %(parents_linked)s, "
            "dependencies linked: %(dependencies_linked)s",
            summary["stats"],
        )
        if summary.get("missing_assignees"):
            logger.warning(
                "Skipped assigning %s task(s) because users were not found for: %s",
                len(summary["missing_assignees"]),
                ", ".join(summary["missing_assignees"]),
            )

    def _group_rows(self) -> dict[str, list[AsanaTaskRow]]:
        grouped: dict[str, list[AsanaTaskRow]] = {}
        for row in self.rows:
            project_key = self.project.name if self.project else row.project_name
            grouped.setdefault(project_key, []).append(row)
        return grouped

    def _build_description(self, row: AsanaTaskRow, marker: str) -> str:
        meta_lines = [
            marker,
            f"Section: {row.section or 'n/a'}",
        ]
        if row.tags:
            meta_lines.append(f"Tags: {row.tags}")
        if row.assignee_name:
            meta_lines.append(f"Original Assignee: {row.assignee_name}")
        if row.assignee_email:
            meta_lines.append(f"Assignee Email: {row.assignee_email}")
        if row.last_modified:
            meta_lines.append(f"Last Modified: {row.last_modified.isoformat()}")
        base = row.notes or ""
        if base:
            base = base.strip()
            if not base.endswith("\n"):
                base += "\n"
        suffix = "\n".join(meta_lines)
        return f"{base}\n---\n{suffix}".strip()

    @staticmethod
    def _determine_status(row: AsanaTaskRow) -> str:
        if row.completed_at:
            return TaskStatusChoices.COMPLETED
        section = (row.section or "").lower()
        return SECTION_STATUS_MAP.get(section, TaskStatusChoices.PENDING)

    @staticmethod
    def _determine_priority(row: AsanaTaskRow) -> int:
        if row.due_at and row.due_at < timezone.now():
            return 2
        if (row.section or "").lower() == "incoming":
            return 2
        return 3

    def _resolve_assignee(self, row: AsanaTaskRow) -> User | None:
        identifier = row.assignee_email or row.assignee_name
        if not identifier:
            return None
        filters = {"email": row.assignee_email} if row.assignee_email else {"name__iexact": row.assignee_name}
        try:
            return User.objects.get(**filters)
        except User.DoesNotExist:
            normalized = identifier.lower()
            if normalized not in self.missing_assignees:
                self.missing_assignees.add(normalized)
                logger.warning("User not found for %s; leaving task unassigned", identifier)
            return None

    @staticmethod
    def _clean_text(value) -> str | None:
        if value is None or pd.isna(value):
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _to_datetime(value) -> dt.datetime | None:
        if value is None or pd.isna(value):
            return None
        if isinstance(value, pd.Timestamp):
            value = value.to_pydatetime()
        if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
            value = dt.datetime.combine(value, dt.time.min)
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
            value = dt.datetime.fromisoformat(value)
        if timezone.is_naive(value):
            value = timezone.make_aware(value)
        return value

    @staticmethod
    def _first_date(values: Iterable[dt.datetime | None]) -> dt.date | None:
        for value in values:
            if value:
                return value.date()
        return None


def parse_args(args: Iterable[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import Asana tasks from an exported workbook.")
    parser.add_argument(
        "--path",
        default=Path(settings.BASE_DIR) / ".temp" / "AsanaTasks.xlsx",
        help="Path to the exported Asana XLSX file.",
    )
    parser.add_argument(
        "--project-name",
        dest="project_name",
        default=None,
        help="Override the destination project name.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit the number of rows imported (useful for smoke tests).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show a summary without writing to the database.",
    )
    parser.add_argument(
        "--sheet-name",
        dest="sheet_name",
        default=None,
        help="Worksheet name to import (defaults to the first sheet).",
    )
    return parser.parse_args(list(args))


def run(*script_args: str) -> None:
    options = parse_args(script_args)
    importer = AsanaTaskImporter(
        excel_path=Path(options.path),
        limit=options.limit,
        dry_run=options.dry_run,
        project_override=options.project_name,
        sheet_name=options.sheet_name,
    )
    importer.execute()

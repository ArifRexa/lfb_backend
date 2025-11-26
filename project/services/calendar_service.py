"""
Calendar service for project calendar view.
Handles filtering, metrics calculation, and timeline building.
"""
from collections import defaultdict
from django.db.models import Q
from django.utils import timezone

from project.constants import ProjectStatusChoices
from project.models import ProjectStatusTracking
from user.constants import UserRoleChoices


class ProjectCalendarService:
    """Service class for handling project calendar operations."""

    def __init__(self, queryset, user, query_params):
        """
        Initialize the calendar service.

        Args:
            queryset: Base Project queryset
            user: Request user
            query_params: Request query parameters
        """
        self.queryset = queryset
        self.user = user
        self.query_params = query_params

    def apply_filters(self):
        """
        Apply all filters to the queryset based on query parameters.

        Returns:
            Filtered queryset
        """
        qs = self.queryset

        # Apply role-based filtering (clients see only their projects)
        if self.user.role == UserRoleChoices.CLIENT:
            qs = qs.filter(client=self.user)

        # Filter by project_id if provided
        project_id = self.query_params.get("project_id")
        if project_id:
            qs = qs.filter(id=project_id)

        # Apply month/year filter
        qs = self._apply_month_year_filter(qs)

        # Apply date range filter
        qs = self._apply_date_range_filter(qs)

        # Filter by status
        status_param = self.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)

        # Search by name or code
        search = self.query_params.get("search")
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(code__icontains=search))

        return qs

    def _apply_month_year_filter(self, qs):
        """Apply month and year filter to queryset."""
        month = self.query_params.get("month")
        year = self.query_params.get("year")

        if month and year:
            try:
                month = int(month)
                year = int(year)

                # Filter projects with ANY of these dates in the specified month/year
                # Check est_end_date, owner_approved_at, or completed_at
                date_filter = Q(est_end_date__month=month, est_end_date__year=year) | \
                              Q(owner_approved_at__month=month, owner_approved_at__year=year) | \
                              Q(completed_at__month=month, completed_at__year=year)
                qs = qs.filter(date_filter)
            except (ValueError, TypeError):
                pass

        return qs

    def _apply_date_range_filter(self, qs):
        """Apply start_date and end_date range filter to queryset."""
        start_date = self.query_params.get("start_date")
        end_date = self.query_params.get("end_date")

        if start_date or end_date:
            date_range_filter = Q()
            if start_date:
                # Check if ANY of the date fields are >= start_date
                date_range_filter |= Q(est_end_date__gte=start_date) | \
                                     Q(owner_approved_at__gte=start_date) | \
                                     Q(completed_at__gte=start_date)
            if end_date:
                # Check if ANY of the date fields are <= end_date
                date_range_filter &= Q(est_end_date__lte=end_date) | \
                                     Q(owner_approved_at__lte=end_date) | \
                                     Q(completed_at__lte=end_date)

            if date_range_filter:
                qs = qs.filter(date_range_filter)

        return qs

    def calculate_metrics(self, qs):
        """
        Calculate summary statistics for the filtered queryset.

        Args:
            qs: Filtered queryset

        Returns:
            Dictionary with metrics (active_projects, total_projects, completed_this_month)
        """
        # Active statuses exclude terminal states
        active_statuses = ~Q(status__in=[
            ProjectStatusChoices.COMPLETED,
            ProjectStatusChoices.CANCELLED,
            ProjectStatusChoices.ARCHIVED
        ])

        # Count active projects in filtered queryset
        active_projects_count = qs.filter(active_statuses).count()

        # Total projects in filtered queryset
        total_projects_count = qs.count()

        # Count completed projects based on query month/year
        month = self.query_params.get("month")
        year = self.query_params.get("year")
        has_month_year_filter = bool(month and year)

        if has_month_year_filter:
            try:
                month = int(month)
                year = int(year)
                completed_projects_count = qs.filter(
                    completed_at__month=month,
                    completed_at__year=year
                ).count()
            except (ValueError, TypeError):
                completed_projects_count = qs.filter(
                    status=ProjectStatusChoices.COMPLETED
                ).count()
        else:
            # If no month/year filter, count all completed projects in queryset
            completed_projects_count = qs.filter(
                status=ProjectStatusChoices.COMPLETED
            ).count()

        return {
            'active_projects': active_projects_count,
            'total_projects': total_projects_count,
            'completed_this_month': completed_projects_count,
        }

    def build_timeline_data(self, projects):
        """
        Build timeline data for projects showing status periods with durations.

        Args:
            projects: List of project instances

        Returns:
            Dictionary mapping project_id to list of status periods
        """
        if not projects:
            return {}

        # Get project IDs
        project_ids = [project.id for project in projects]

        # Fetch status tracking for these projects
        timeline_qs = ProjectStatusTracking.objects.filter(
            project_id__in=project_ids
        ).select_related('project').order_by('project_id', 'created_at')

        # Build timeline data for each project
        timeline_by_project = {}
        for project_id in project_ids:
            project_tracking = timeline_qs.filter(project_id=project_id).order_by('created_at')
            status_periods = self._build_status_periods(list(project_tracking))
            timeline_by_project[project_id] = status_periods

        return timeline_by_project

    def _build_status_periods(self, tracking_list):
        """
        Build status periods from tracking list.

        Args:
            tracking_list: List of ProjectStatusTracking instances

        Returns:
            List of status period dictionaries
        """
        status_periods = []

        for i, tracking in enumerate(tracking_list):
            # Determine when this status started
            started_at = tracking.created_at

            # Determine when this status ended
            # If there's a next status change, use its created_at
            # Otherwise, it's the current status (ended_at = None)
            if i + 1 < len(tracking_list):
                ended_at = tracking_list[i + 1].created_at
                duration_delta = ended_at - started_at
                duration_seconds = int(duration_delta.total_seconds())
                duration_display = self._format_duration(duration_delta, ongoing=False)
            else:
                # Current status - no end time yet
                ended_at = None
                duration_seconds = None
                duration_delta = timezone.now() - started_at
                duration_display = self._format_duration(duration_delta, ongoing=True)

            status_periods.append({
                'status': tracking.new_status,
                'status_display': tracking.get_new_status_display(),
                'started_at': started_at,
                'ended_at': ended_at,
                'duration_seconds': duration_seconds,
                'duration_display': duration_display,
                'comment': tracking.comment,
            })

        return status_periods

    def _format_duration(self, duration_delta, ongoing=False):
        """
        Format a timedelta into a human-readable duration string.

        Args:
            duration_delta: timedelta object
            ongoing: Whether this is an ongoing duration

        Returns:
            Formatted duration string (e.g., "2d 5h 30m" or "< 1m (ongoing)")
        """
        days = duration_delta.days
        hours = duration_delta.seconds // 3600
        minutes = (duration_delta.seconds % 3600) // 60

        duration_parts = []
        if days > 0:
            duration_parts.append(f"{days}d")
        if hours > 0:
            duration_parts.append(f"{hours}h")
        if minutes > 0:
            duration_parts.append(f"{minutes}m")

        if duration_parts:
            duration_str = " ".join(duration_parts)
            return duration_str + (" (ongoing)" if ongoing else "")
        else:
            return "< 1m (ongoing)" if ongoing else "< 1m"

    def get_month_string(self):
        """
        Get formatted month string (YYYY-MM) if month/year params exist.

        Returns:
            Month string or None
        """
        month = self.query_params.get("month")
        year = self.query_params.get("year")

        if month and year:
            try:
                month = int(month)
                year = int(year)
                return f"{year}-{month:02d}"
            except (ValueError, TypeError):
                return None

        return None

    def should_include_timeline(self):
        """
        Check if timeline data should be included based on query params.

        Returns:
            Boolean indicating whether to include timeline
        """
        timeline_param = self.query_params.get("timeline", "").lower()
        return timeline_param in ["true", "1", "yes"]

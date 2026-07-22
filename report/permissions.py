from rest_framework import permissions

from user.constants import UserRoleChoices


class InternalReportPermission(permissions.BasePermission):
    """Restrict sensitive operational reports to LFB management."""

    message = "Team utilization reports are available to LFB management users only."
    allowed_roles = {
        UserRoleChoices.SUPER_ADMIN,
        UserRoleChoices.ADMIN,
        UserRoleChoices.OWNER,
        UserRoleChoices.PROJECT_MANAGER,
    }

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in self.allowed_roles
        )

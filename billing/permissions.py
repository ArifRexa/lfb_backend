"""
Permissions for billing app.
"""
from rest_framework import permissions
from user.constants import UserRoleChoices


class BillPermission(permissions.BasePermission):
    """
    Permission class for Bill operations.

    - Clients can only view (list/retrieve) their own bills (excluding drafts)
    - Clients cannot create, update, or delete bills
    - All other users have full access
    """

    def has_permission(self, request, view):
        """
        Check if user has permission to access the view.
        """
        # Anyone can view bills (filtering happens in get_queryset)
        if request.method in permissions.SAFE_METHODS:
            return True

        # Only non-clients can create/update/delete bills
        return request.user.role != UserRoleChoices.CLIENT

    def has_object_permission(self, request, view, obj):
        """
        Check if user has permission to access a specific bill.
        """
        # Anyone can view bills (filtering happens in get_queryset)
        if request.method in permissions.SAFE_METHODS:
            return True

        # Only non-clients can modify bills
        return request.user.role != UserRoleChoices.CLIENT

"""
Permissions for client app.
"""

from rest_framework import permissions

from user.constants import UserRoleChoices

CLIENT_FACING_ROLES = {
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
}


class ProductSubstitutePermission(permissions.BasePermission):
    """
    Permission class for ProductSubstitute operations.

    - Clients and company roles can only view the chains for their own products
      (the row scoping itself happens through the view's audience_lookups)
    - Only LFB staff can create, update, or delete substitute links
    """

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return getattr(request.user, "role", None) not in CLIENT_FACING_ROLES

    def has_object_permission(self, request, view, obj):
        return self.has_permission(request, view)

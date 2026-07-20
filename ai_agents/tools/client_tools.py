"""
Client Management Tools for AI Agents.

Provides tools for:
- Searching clients by name, email, company
- Getting client details (excluding sensitive data)
- Updating client information (except email/password)
- Getting client's orders and projects
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q, Count

from user.models import User, ClientUser
from user.constants import UserRoleChoices
from ai_agents.tools._scope import client_must, get_acting_user, is_client


# =============================================================================
# CLIENT SEARCH & QUERY TOOLS
# =============================================================================


class SearchClientsInput(BaseModel):
    """Input schema for SearchClientsTool."""

    query: str = Field(
        default="",
        description=(
            "Search query - client name, email, phone, or company name. "
            "Pass empty string to list active clients."
        ),
    )
    limit: int = Field(default=10, description="Maximum results to return (default 10)")
    active_only: bool = Field(
        default=True,
        description="When listing (empty query), only return active clients.",
    )


class SearchClientsTool(BaseTool):
    """
    Search for clients by name, email, phone, or company name.
    Use this to find clients when user provides partial information.
    """

    name: str = "search_clients"
    description: str = """
    Search for clients by name, email, phone, or company name.
    Returns a concise list of matching clients (max 10-20).
    Use query='' (empty) to list active clients — for "list all active clients".
    Use this when user asks to find a client or mentions client info.
    """
    args_schema: Type[BaseModel] = SearchClientsInput

    def _run(self, query: str = "", limit: int = 10, active_only: bool = True) -> Dict[str, Any]:
        return self._search_clients_sync(query, min(limit, 50), active_only)

    async def _arun(self, query: str = "", limit: int = 10, active_only: bool = True) -> Dict[str, Any]:
        return await sync_to_async(self._search_clients_sync)(query, min(limit, 50), active_only)

    def _search_clients_sync(
        self, query: str = "", limit: int = 10, active_only: bool = True
    ) -> Dict[str, Any]:
        """Execute client search."""
        # Search only users with CLIENT role
        queryset = User.objects.filter(role=UserRoleChoices.CLIENT)

        # CLIENT users: they can only "find" themselves. Restricting to
        # id=self keeps the cross-client lookup surface closed.
        acting = get_acting_user()
        if is_client(acting):
            queryset = queryset.filter(id=acting.id)

        q = (query or "").strip()
        if q:
            search_q = (
                Q(name__icontains=q)
                | Q(email__icontains=q)
                | Q(phone__icontains=q)
                | Q(client_profile__company_name__icontains=q)
            )
            queryset = queryset.filter(search_q)
        elif active_only:
            # "List all active clients" — empty query lists active only.
            queryset = queryset.filter(is_active=True)

        # Annotate with counts
        queryset = queryset.annotate(
            project_count=Count("project", distinct=True),
            order_count=Count("customer_orders", distinct=True),
        )

        total = queryset.count()

        clients = []
        for client in queryset.order_by("-created_at")[:limit]:
            # Try to get company name from profile
            company_name = None
            try:
                if hasattr(client, "client_profile") and client.client_profile:
                    company_name = client.client_profile.company_name
            except Exception:
                pass

            clients.append(
                {
                    "id": client.id,
                    "name": client.name,
                    "email": client.email,
                    "phone": client.phone or "N/A",
                    "company": company_name or "N/A",
                    "code": client.code,
                    "project_count": client.project_count,
                    "order_count": client.order_count,
                }
            )

        if not clients:
            label = q or ("active clients" if active_only else "clients")
            return {"message": f"No clients found matching '{label}'", "count": 0}

        result = {
            "query": q,
            "total_matches": total,
            "showing": len(clients),
            "clients": clients,
        }

        # Auto-set focus when exactly one match
        if total == 1:
            c = clients[0]
            result["_context_update"] = {
                "client": {"id": c["id"], "name": c["name"], "code": c.get("code")},
            }

        return result


class GetClientDetailsInput(BaseModel):
    """Input schema for GetClientDetailsTool."""

    client_identifier: str = Field(
        description="Client ID, email, code, or name to look up"
    )


class GetClientDetailsTool(BaseTool):
    """
    Get detailed information about a specific client.
    Excludes sensitive data like password.
    """

    name: str = "get_client_details"
    description: str = """
    Get full details of a specific client by ID, email, code, or name.
    Returns: Client info, profile, recent projects, and orders summary.
    Does NOT return sensitive data (password, etc.)
    """
    args_schema: Type[BaseModel] = GetClientDetailsInput

    def _run(self, client_identifier: str) -> Dict[str, Any]:
        return self._get_client_sync(client_identifier)

    async def _arun(self, client_identifier: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_client_sync)(client_identifier)

    def _get_client_sync(self, client_identifier: str) -> Dict[str, Any]:
        """Execute client lookup."""
        from project.models import Project
        from client.models import Order

        client = None

        # CLIENT users: resolve the identifier strictly against themselves.
        # If the identifier doesn't match self, return "not found" (same
        # message as any other miss — don't confirm the record exists).
        acting = get_acting_user()
        if is_client(acting):
            ident = (client_identifier or "").strip().lower()
            self_matches = any(
                ident and ident == str(v).lower()
                for v in (
                    acting.id,
                    acting.email,
                    acting.code,
                    acting.name,
                )
                if v is not None
            )
            if not self_matches:
                return {"error": f"Client not found with identifier: {client_identifier}"}
            client = acting
            # Fall through to hydrate profile/projects/orders from `client`.

        # Try as ID first (exact)
        if client is None and client_identifier.isdigit():
            client = User.objects.filter(
                id=int(client_identifier), role=UserRoleChoices.CLIENT
            ).first()

        # Try as email (exact, case-insensitive)
        if not client:
            client = User.objects.filter(
                email__iexact=client_identifier, role=UserRoleChoices.CLIENT
            ).first()

        # Try as code (exact, case-insensitive)
        if not client:
            client = User.objects.filter(
                code__iexact=client_identifier, role=UserRoleChoices.CLIENT
            ).first()

        # Try as name (partial match) - with disambiguation
        if not client:
            name_matches = User.objects.filter(
                name__icontains=client_identifier, role=UserRoleChoices.CLIENT
            ).order_by("-created_at")[:5]

            if name_matches.count() == 1:
                client = name_matches.first()
            elif name_matches.count() > 1:
                # Multiple partial matches - return list for disambiguation
                candidates = []
                for c in name_matches:
                    company = None
                    try:
                        if hasattr(c, "client_profile") and c.client_profile:
                            company = c.client_profile.company_name
                    except Exception:
                        pass
                    candidates.append(
                        {
                            "id": c.id,
                            "name": c.name,
                            "email": c.email,
                            "code": c.code,
                            "company": company or "N/A",
                        }
                    )
                return {
                    "multiple_matches": True,
                    "query": client_identifier,
                    "count": len(candidates),
                    "candidates": candidates,
                    "message": (
                        f"Found {len(candidates)} clients matching '{client_identifier}'. "
                        "Please ask the user which client they mean."
                    ),
                }

        if not client:
            return {"error": f"Client not found with identifier: {client_identifier}"}

        # Get profile info
        profile_data = {}
        try:
            if hasattr(client, "client_profile") and client.client_profile:
                profile = client.client_profile
                profile_data = {
                    "company_name": profile.company_name or None,
                    "phones": profile.phones or [],
                    "address": profile.address or None,
                    "website": str(profile.website) if profile.website else None,
                }
        except Exception:
            pass

        # Get project summary
        projects = Project.objects.filter(client=client)
        project_summary = {
            "total": projects.count(),
            "active": projects.exclude(
                status__in=["completed", "cancelled", "archived"]
            ).count(),
            "recent": [
                {"id": p.id, "name": p.name[:40], "code": p.code, "status": p.status}
                for p in projects.order_by("-created_at")[:3]
            ],
        }

        # Get order summary
        orders = Order.objects.filter(client=client)
        order_summary = {
            "total": orders.count(),
            "pending": orders.filter(status="pending").count(),
            "in_progress": orders.filter(status="in_progress").count(),
            "recent": [
                {"id": o.id, "code": o.code, "status": o.status}
                for o in orders.order_by("-created_at")[:3]
            ],
        }

        return {
            "id": client.id,
            "name": client.name,
            "email": client.email,
            "phone": client.phone,
            "code": client.code,
            "address": client.address or None,
            "is_active": client.is_active,
            "created_at": str(client.created_at.date()),
            "profile": profile_data,
            "tax_info": {
                "tax_value": float(client.tax_value),
                "tax_type": client.tax_type,
                "service_markup_value": float(client.service_markup_value),
                "service_markup_type": client.service_markup_type,
            },
            "projects": project_summary,
            "orders": order_summary,
            "_context_update": {
                "client": {"id": client.id, "name": client.name, "code": client.code},
            },
        }


class UpdateClientInput(BaseModel):
    """Input schema for UpdateClientTool."""

    client_id: int = Field(description="ID of the client to update")
    name: Optional[str] = Field(default=None, description="New name for the client")
    phone: Optional[str] = Field(default=None, description="New phone number")
    address: Optional[str] = Field(default=None, description="New address")
    company_name: Optional[str] = Field(
        default=None, description="New company name (updates profile)"
    )
    website: Optional[str] = Field(
        default=None, description="New website URL (updates profile)"
    )


class UpdateClientTool(BaseTool):
    """
    Update client information.
    CANNOT update email or password for security reasons.
    """

    name: str = "update_client"
    description: str = """
    Update client information like name, phone, address, company name, website.
    CANNOT update: email, password (these are security-sensitive).

    Returns: Updated client details.
    """
    args_schema: Type[BaseModel] = UpdateClientInput

    def _run(
        self,
        client_id: int,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        company_name: Optional[str] = None,
        website: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._update_client_sync(
            client_id, name, phone, address, company_name, website
        )

    async def _arun(
        self,
        client_id: int,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        company_name: Optional[str] = None,
        website: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._update_client_sync)(
            client_id, name, phone, address, company_name, website
        )

    def _update_client_sync(
        self,
        client_id: int,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        company_name: Optional[str] = None,
        website: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute client update."""
        from client.models import ClientProfile

        # Editing client records (theirs or others') is an internal operation
        # for MVP. CLIENT self-edit arrives in a later phase via a dedicated
        # profile-update flow.
        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        try:
            client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
        except User.DoesNotExist:
            return {"error": f"Client with ID {client_id} not found"}

        updated_fields = []
        user_save_error = None

        # Update user fields
        if name:
            client.name = name
            updated_fields.append("name")

        if phone:
            client.phone = phone
            updated_fields.append("phone")

        if address:
            client.address = address
            updated_fields.append("address")

        if updated_fields:
            try:
                client.save(update_fields=updated_fields + ["updated_at"])
            except Exception as e:
                user_save_error = str(e)
                # Check if it's a duplicate phone error
                if "phone" in str(e).lower() or "unique" in str(e).lower():
                    user_save_error = f"Phone number '{phone}' is already in use by another client"
                else:
                    user_save_error = f"Failed to update: {user_save_error}"
                # Revert phone change if it caused the error
                if "phone" in updated_fields:
                    client.phone = None
                    updated_fields.remove("phone")

        # Update profile fields
        profile_updated = []
        if company_name or website:
            # Get or create profile
            profile, _ = ClientProfile.objects.get_or_create(user=client)

            if company_name:
                profile.company_name = company_name
                profile_updated.append("company_name")

            if website:
                profile.website = website
                profile_updated.append("website")

            if profile_updated:
                profile.save(update_fields=profile_updated)

        all_updated = updated_fields + profile_updated

        if not all_updated and not user_save_error:
            return {
                "success": False,
                "message": "No fields were provided to update",
                "client_id": client_id,
            }

        result = {
            "success": True,
            "client_id": client_id,
            "updated_fields": all_updated,
            "message": f"Successfully updated: {', '.join(all_updated)}" if all_updated else "No fields updated",
            "client": {
                "id": client.id,
                "name": client.name,
                "email": client.email,
                "phone": client.phone,
            },
        }

        if user_save_error:
            result["warning"] = user_save_error
            result["success"] = False
            result["message"] = user_save_error

        return result


class GetClientOrdersInput(BaseModel):
    """Input schema for GetClientOrdersTool."""

    client_identifier: str = Field(description="Client ID, email, code, or name")
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter by order status: pending, confirmed, in_progress, in_delivery, delivered, billed, paid, cancelled",
    )
    limit: int = Field(default=10, description="Maximum orders to return")


class GetClientOrdersTool(BaseTool):
    """
    Get orders for a specific client.
    Use this when user asks about a client's orders.
    """

    name: str = "get_client_orders"
    description: str = """
    Get all orders for a specific client by ID, email, code, or name.
    Returns: Order list with status summary.
    """
    args_schema: Type[BaseModel] = GetClientOrdersInput

    def _run(
        self,
        client_identifier: str,
        status_filter: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._get_orders_sync(client_identifier, status_filter, min(limit, 20))

    async def _arun(
        self,
        client_identifier: str,
        status_filter: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_orders_sync)(
            client_identifier, status_filter, min(limit, 20)
        )

    def _get_orders_sync(
        self,
        client_identifier: str,
        status_filter: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        """Get client orders."""
        from client.models import Order
        from client.constants import OrderStatusChoices

        # Find client - exact matches first
        client = None

        # CLIENT users: the identifier must resolve to themselves. A mismatch
        # returns "not found" so it doesn't confirm another client exists.
        acting = get_acting_user()
        if is_client(acting):
            ident = (client_identifier or "").strip().lower()
            self_matches = any(
                ident and ident == str(v).lower()
                for v in (acting.id, acting.email, acting.code, acting.name)
                if v is not None
            )
            if not self_matches:
                return {"error": f"Client not found: {client_identifier}"}
            client = acting

        if client is None and client_identifier.isdigit():
            client = User.objects.filter(
                id=int(client_identifier), role=UserRoleChoices.CLIENT
            ).first()

        # Try email or code (exact, case-insensitive)
        if not client:
            client = User.objects.filter(
                Q(email__iexact=client_identifier) | Q(code__iexact=client_identifier),
                role=UserRoleChoices.CLIENT,
            ).first()

        # Try name (partial) - with disambiguation
        if not client:
            name_matches = User.objects.filter(
                name__icontains=client_identifier, role=UserRoleChoices.CLIENT
            ).order_by("-created_at")[:5]

            if name_matches.count() == 1:
                client = name_matches.first()
            elif name_matches.count() > 1:
                candidates = [
                    {"id": c.id, "name": c.name, "code": c.code} for c in name_matches
                ]
                return {
                    "multiple_matches": True,
                    "query": client_identifier,
                    "count": len(candidates),
                    "candidates": candidates,
                    "message": (
                        f"Found {len(candidates)} clients matching '{client_identifier}'. "
                        "Please ask the user which client they mean."
                    ),
                }

        if not client:
            return {"error": f"Client not found: {client_identifier}"}

        # Get orders
        queryset = Order.objects.filter(client=client).select_related("project")

        # Status summary
        status_summary = {}
        for status, label in OrderStatusChoices.choices:
            count = queryset.filter(status=status).count()
            if count > 0:
                status_summary[status] = count

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        orders = []
        for order in queryset.order_by("-created_at")[:limit]:
            orders.append(
                {
                    "id": order.id,
                    "code": order.code,
                    "status": order.status,
                    "client_id": client.id,
                    "project": order.project.name[:30] if order.project else None,
                    "project_code": order.project.code if order.project else None,
                    "item_count": order.items.count(),
                    "created_at": str(order.created_at.date()),
                    "is_ai_generated": order.is_ai_generated,
                }
            )

        return {
            "client": {
                "id": client.id,
                "name": client.name,
            },
            "total_orders": total,
            "status_summary": status_summary,
            "showing": len(orders),
            "orders": orders,
        }


class GetClientStatsInput(BaseModel):
    """Input schema for GetClientStatsTool."""

    pass  # No input needed


class GetClientStatsTool(BaseTool):
    """
    Get overall client statistics.
    Use this to provide a summary of all clients.
    """

    name: str = "get_client_stats"
    description: str = """
    Get overall client statistics - total count, active clients, etc.
    Returns: Concise client overview.
    """
    args_schema: Type[BaseModel] = GetClientStatsInput

    def _run(self) -> Dict[str, Any]:
        return self._get_stats_sync()

    async def _arun(self) -> Dict[str, Any]:
        return await sync_to_async(self._get_stats_sync)()

    def _get_stats_sync(self) -> Dict[str, Any]:
        """Get client statistics."""
        from client.models import Order
        from project.models import Project
        from datetime import timedelta
        from django.utils import timezone

        # Cross-client stats don't apply to a single CLIENT's portal view.
        acting = get_acting_user()
        if is_client(acting):
            return {
                "error": (
                    "Client statistics aren't available from your portal. "
                    "Ask about your own projects or orders instead."
                )
            }

        clients = User.objects.filter(role=UserRoleChoices.CLIENT)

        total = clients.count()
        active = clients.filter(is_active=True).count()

        # Clients with recent activity (last 30 days)
        cutoff = timezone.now() - timedelta(days=30)
        with_recent_projects = (
            Project.objects.filter(created_at__gte=cutoff)
            .values("client_id")
            .distinct()
            .count()
        )

        with_recent_orders = (
            Order.objects.filter(created_at__gte=cutoff)
            .values("client_id")
            .distinct()
            .count()
        )

        # New clients in last 30 days
        new_clients = clients.filter(created_at__gte=cutoff).count()

        return {
            "total_clients": total,
            "active_clients": active,
            "inactive_clients": total - active,
            "new_last_30_days": new_clients,
            "with_recent_projects": with_recent_projects,
            "with_recent_orders": with_recent_orders,
        }


# =============================================================================
# CLIENT CREATION TOOLS
# =============================================================================


class CreateClientInput(BaseModel):
    """Input schema for CreateClientTool."""

    name: str = Field(description="Full name of the client contact person")
    email: str = Field(description="Email address of the client")
    company_name: Optional[str] = Field(
        default=None, description="Company name (if different from email domain)"
    )
    phone: Optional[str] = Field(default=None, description="Phone number if available")
    address: Optional[str] = Field(
        default=None, description="Shipping/billing address if available"
    )
    website: Optional[str] = Field(default=None, description="Website URL if available")


class CreateClientTool(BaseTool):
    """
    Create a new client in the system.
    Use this when extracting orders from transcripts and the client doesn't exist.
    """

    name: str = "create_client"
    description: str = """
    Create a new client in the system.
    Use this when processing order intake and the client doesn't already exist.
    The client will be created with CLIENT role and can place orders.

    Returns: The created client details including ID for use in order creation.
    """
    args_schema: Type[BaseModel] = CreateClientInput

    def _run(
        self,
        name: str,
        email: str,
        company_name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        website: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._create_client_sync(name, email, company_name, phone, address, website)

    async def _arun(
        self,
        name: str,
        email: str,
        company_name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        website: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._create_client_sync)(
            name, email, company_name, phone, address, website
        )

    def _create_client_sync(
        self,
        name: str,
        email: str,
        company_name: Optional[str] = None,
        phone: Optional[str] = None,
        address: Optional[str] = None,
        website: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new client."""
        from django.db import transaction
        from django.contrib.auth.hashers import make_password

        # Onboarding new clients is an internal workflow (sales/account mgmt).
        denied = client_must()
        if denied:
            return {"success": False, "error": denied}
        import uuid

        try:
            # Idempotency: if a client with this email already exists, return
            # it instead of failing or creating a duplicate. Prevents the agent
            # from retry-looping when the LLM skipped the search_clients step.
            existing = User.objects.filter(email__iexact=email).first()
            if existing:
                from client.models import ClientProfile
                profile = ClientProfile.objects.filter(user=existing).first()
                return {
                    "success": True,
                    "already_exists": True,
                    "client_id": existing.id,
                    "client_name": existing.name,
                    "client_email": existing.email,
                    "client_username": existing.username,
                    "company_name": getattr(profile, "company_name", None),
                    "website": getattr(profile, "website", None),
                    "message": (
                        f"Client {existing.name} ({existing.email}) already exists "
                        f"with id={existing.id} — returned existing record."
                    ),
                }

            with transaction.atomic():
                # Generate username from email (before @)
                username = email.split("@")[0] + "_" + str(uuid.uuid4())[:8]

                # Generate a temporary password (user will change later)
                temp_password = make_password(uuid.uuid4().hex)

                # Create the user with CLIENT role
                user = User.objects.create(
                    username=username,
                    name=name,
                    email=email,
                    phone=phone,
                    password=temp_password,  # Required field
                    role=UserRoleChoices.CLIENT,
                )

                # Create client profile if we have any profile info.
                # Profile.address is NOT NULL — fall back to empty string when
                # the caller didn't supply an address.
                if company_name or address or website:
                    from client.models import ClientProfile

                    ClientProfile.objects.create(
                        user=user,
                        company_name=company_name or "",
                        address=address or "",
                        website=website or "",
                    )

                return {
                    "success": True,
                    "client_id": user.id,
                    "client_name": user.name,
                    "client_email": user.email,
                    "client_username": user.username,
                    "company_name": company_name,
                    "website": website,
                    "message": f"Client {user.name} ({user.email}) created successfully",
                }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "message": "Failed to create client",
            }

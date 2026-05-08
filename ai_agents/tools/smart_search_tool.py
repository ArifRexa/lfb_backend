"""
Smart Search Tool - Cross-entity hierarchical search.

Searches across clients, projects, orders, and tasks in a single call.
Returns structured results with relationships and _context_update
when a single match is found.
"""

from typing import Any, Dict, List, Optional, Type

from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q, Count

from user.models import User
from user.constants import UserRoleChoices
from project.models import Project, Task
from client.models import Order
from ai_agents.tools._scope import get_acting_user, is_client, scope_queryset_for_user


class SmartSearchInput(BaseModel):
    """Input schema for SmartSearchTool."""

    query: str = Field(
        description="Search query - can be a name, code, email, or keyword"
    )
    entity_types: Optional[List[str]] = Field(
        default=None,
        description=(
            "Limit search to specific entity types: 'client', 'project', "
            "'order', 'task'. If not specified, searches all types."
        ),
    )
    context_client_id: Optional[int] = Field(
        default=None,
        description="If set, narrow project/order/task results to this client",
    )
    context_project_id: Optional[int] = Field(
        default=None,
        description="If set, narrow task/order results to this project",
    )
    limit: int = Field(
        default=5,
        description="Maximum results per entity type (default 5, max 10)",
    )


class SmartSearchTool(BaseTool):
    """
    Search across clients, projects, orders, and tasks in one call.

    Returns structured results grouped by entity type with relationship data.
    Automatically sets _context_update when a single clear match is found.

    Use this when:
    - User mentions a name/code and you need to identify what they mean
    - You want to find related entities (client -> their projects -> their orders)
    - You need to resolve an ambiguous reference
    """

    name: str = "smart_search"
    description: str = (
        "Search across ALL entity types (clients, projects, orders, tasks) in one call. "
        "Returns grouped results with relationships. Much faster than calling individual "
        "search tools one at a time.\n\n"
        "If the query matches exactly one client/project/order, the focus context is "
        "automatically updated so future queries use that context.\n\n"
        "Supports narrowing by context_client_id or context_project_id for scoped searches."
    )
    args_schema: Type[BaseModel] = SmartSearchInput

    def _run(
        self,
        query: str,
        entity_types: Optional[List[str]] = None,
        context_client_id: Optional[int] = None,
        context_project_id: Optional[int] = None,
        limit: int = 5,
    ) -> Dict[str, Any]:
        return self._smart_search_sync(
            query, entity_types, context_client_id, context_project_id, min(limit, 10)
        )

    async def _arun(
        self,
        query: str,
        entity_types: Optional[List[str]] = None,
        context_client_id: Optional[int] = None,
        context_project_id: Optional[int] = None,
        limit: int = 5,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._smart_search_sync)(
            query, entity_types, context_client_id, context_project_id, min(limit, 10)
        )

    def _smart_search_sync(
        self,
        query: str,
        entity_types: Optional[List[str]],
        context_client_id: Optional[int],
        context_project_id: Optional[int],
        limit: int,
    ) -> Dict[str, Any]:
        search_types = entity_types or ["client", "project", "order", "task"]
        results: Dict[str, List] = {}
        context_update: Dict[str, Dict] = {}

        # --- Search Clients ---
        if "client" in search_types:
            clients = self._search_clients(query, limit)
            if clients:
                results["clients"] = clients
                if len(clients) == 1:
                    c = clients[0]
                    context_update["client"] = {
                        "id": c["id"],
                        "name": c["name"],
                        "code": c.get("code"),
                    }
                    if not context_client_id:
                        context_client_id = c["id"]

        # --- Search Projects ---
        if "project" in search_types:
            projects = self._search_projects(query, context_client_id, limit)
            if projects:
                results["projects"] = projects
                if len(projects) == 1:
                    p = projects[0]
                    context_update["project"] = {
                        "id": p["id"],
                        "name": p["name"],
                        "code": p["code"],
                        "status": p.get("status"),
                        "client_id": p.get("client_id"),
                    }
                    if p.get("client_id") and p.get("client_name"):
                        context_update.setdefault(
                            "client",
                            {
                                "id": p["client_id"],
                                "name": p["client_name"],
                            },
                        )
                    if not context_project_id:
                        context_project_id = p["id"]

        # --- Search Orders ---
        if "order" in search_types:
            orders = self._search_orders(
                query, context_client_id, context_project_id, limit
            )
            if orders:
                results["orders"] = orders
                if len(orders) == 1:
                    o = orders[0]
                    context_update["order"] = {
                        "id": o["id"],
                        "code": o.get("code"),
                        "status": o.get("status"),
                        "client_id": o.get("client_id"),
                        "project_id": o.get("project_id"),
                    }

        # --- Search Tasks ---
        if "task" in search_types:
            tasks = self._search_tasks(query, context_project_id, limit)
            if tasks:
                results["tasks"] = tasks

        # Build response
        total = sum(len(v) for v in results.values())
        response: Dict[str, Any] = {
            "query": query,
            "total_results": total,
            "results": results,
        }

        if context_update:
            response["_context_update"] = context_update

        if total == 0:
            response["message"] = f"No results found for '{query}'"

        # Hint for disambiguation when multiple matches exist in any category
        ambiguous = {k: len(v) for k, v in results.items() if len(v) > 1}
        if ambiguous and not context_update:
            response["disambiguation_needed"] = True
            response["disambiguation_hint"] = (
                "Multiple matches found. Present the options to the user and "
                "ask which one they mean before proceeding."
            )

        return response

    # ------------------------------------------------------------------
    # Individual entity search helpers
    # ------------------------------------------------------------------

    def _search_clients(self, query: str, limit: int) -> List[Dict]:
        """Search for clients."""
        # CLIENT users: the only "client" they can ever see is themselves.
        # We return an empty list so the search result doesn't hint at any
        # other org existing.
        acting = get_acting_user()
        if is_client(acting):
            return []
        qs = (
            User.objects.filter(role=UserRoleChoices.CLIENT)
            .filter(
                Q(name__icontains=query)
                | Q(email__icontains=query)
                | Q(code__icontains=query)
                | Q(phone__icontains=query)
                | Q(client_profile__company_name__icontains=query)
            )
            .annotate(
                project_count=Count("project", distinct=True),
                order_count=Count("customer_orders", distinct=True),
            )
        )

        results = []
        for c in qs.order_by("-created_at")[:limit]:
            company = None
            try:
                if hasattr(c, "client_profile") and c.client_profile:
                    company = c.client_profile.company_name
            except Exception:
                pass
            results.append(
                {
                    "id": c.id,
                    "name": c.name,
                    "email": c.email,
                    "code": c.code,
                    "company": company,
                    "project_count": c.project_count,
                    "order_count": c.order_count,
                }
            )
        return results

    def _search_projects(
        self, query: str, client_id: Optional[int], limit: int
    ) -> List[Dict]:
        qs = Project.objects.select_related("client", "work_type")
        qs = scope_queryset_for_user(qs, client_path="client")

        search_q = (
            Q(name__icontains=query)
            | Q(code__icontains=query)
            | Q(client__name__icontains=query)
        )
        qs = qs.filter(search_q)

        if client_id:
            qs = qs.filter(client_id=client_id)

        results = []
        for p in qs.order_by("-created_at")[:limit]:
            results.append(
                {
                    "id": p.id,
                    "name": p.name[:50],
                    "code": p.code,
                    "status": p.status,
                    "client_id": p.client_id,
                    "client_name": p.client.name[:30] if p.client else None,
                    "task_count": p.tasks.count(),
                }
            )
        return results

    def _search_orders(
        self,
        query: str,
        client_id: Optional[int],
        project_id: Optional[int],
        limit: int,
    ) -> List[Dict]:
        qs = Order.objects.select_related("client", "project")
        qs = scope_queryset_for_user(qs, client_path="client")

        search_q = Q(client__name__icontains=query) | Q(project__name__icontains=query)
        if query.isdigit():
            search_q |= Q(code=int(query)) | Q(id=int(query))

        qs = qs.filter(search_q)
        if client_id:
            qs = qs.filter(client_id=client_id)
        if project_id:
            qs = qs.filter(project_id=project_id)

        results = []
        for o in qs.order_by("-created_at")[:limit]:
            results.append(
                {
                    "id": o.id,
                    "code": o.code,
                    "status": o.status,
                    "client_id": o.client_id,
                    "client_name": o.client.name if o.client else None,
                    "project_id": o.project_id,
                    "project_name": o.project.name[:30] if o.project else None,
                    "item_count": o.items.count(),
                }
            )
        return results

    def _search_tasks(
        self, query: str, project_id: Optional[int], limit: int
    ) -> List[Dict]:
        qs = Task.objects.select_related("project", "assignee").filter(
            parent__isnull=True
        )
        qs = scope_queryset_for_user(qs, client_path="project__client")

        search_q = (
            Q(name__icontains=query)
            | Q(project__name__icontains=query)
            | Q(project__code__icontains=query)
        )
        qs = qs.filter(search_q)
        if project_id:
            qs = qs.filter(project_id=project_id)

        results = []
        for t in qs.order_by("-created_at")[:limit]:
            results.append(
                {
                    "id": t.id,
                    "name": t.name[:60],
                    "status": t.status,
                    "priority": t.priority,
                    "project_code": t.project.code if t.project else None,
                    "project_name": t.project.name[:30] if t.project else None,
                    "assignee": t.assignee.name if t.assignee else None,
                }
            )
        return results

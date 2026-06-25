from django.db.models import BigIntegerField, CharField, Q, Value
from django.db.models.functions import Cast, Coalesce, Concat, LPad
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from billing.models import Invoice
from project.models import Project, Task
from purchase_order.models import Order as PurchaseOrder
from user.constants import UserRoleChoices
from user.models import User


DEFAULT_LIMIT = 20
MAX_LIMIT = 50
MIN_QUERY_LENGTH = 2

CONTENT_TYPE_GROUPS = {
    "project": "projects",
    "task": "tasks",
    "client": "clients",
    "invoice": "invoices",
    "purchase_order": "purchase_orders",
}

CONTENT_TYPE_ALIASES = {
    "project": "project",
    "projects": "project",
    "task": "task",
    "tasks": "task",
    "client": "client",
    "clients": "client",
    "invoice": "invoice",
    "invoices": "invoice",
    "purchase_order": "purchase_order",
    "purchase_orders": "purchase_order",
    "purchase-order": "purchase_order",
    "purchase-orders": "purchase_order",
    "po": "purchase_order",
    "pos": "purchase_order",
}


class GlobalSearchView(APIView):
    def get(self, request):
        query = request.query_params.get("q", "").strip()


        content_types = self.get_content_types(request)
        results = self.empty_results()

        if len(query) < MIN_QUERY_LENGTH:
            return Response({"query": query, "results": results, "total": 0})

        queryset = self.get_union_queryset(query, request.user, content_types)
        if queryset is None:
            return Response({"query": query, "results": results, "total": 0})

        total = 0
        limit = self.get_limit(request)
        for row in queryset.order_by("-created_at", "content_type", "label")[:limit]:
            group = CONTENT_TYPE_GROUPS[row["content_type"]]
            results[group].append(
                {
                    "id": row["object_id"],
                    "type": row["content_type"],
                    "label": row["label"],
                    "subtitle": row["subtitle"],
                    "url": row["url"],
                }
            )
            total += 1

        return Response({"query": query, "results": results, "total": total})

    def get_limit(self, request):
        raw_limit = request.query_params.get("limit", DEFAULT_LIMIT)
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            raise ValidationError({"limit": "Limit must be an integer."})
        return max(1, min(limit, MAX_LIMIT))

    def get_content_types(self, request):
        raw_content_type = request.query_params.get("content_type", "").strip()
        if not raw_content_type:
            return list(CONTENT_TYPE_GROUPS)

        content_types = []
        invalid_content_types = []
        for item in raw_content_type.split(","):
            key = item.strip().lower()
            if not key:
                continue
            content_type = CONTENT_TYPE_ALIASES.get(key)
            if not content_type:
                invalid_content_types.append(item.strip())
                continue
            if content_type not in content_types:
                content_types.append(content_type)

        if invalid_content_types:
            raise ValidationError(
                {
                    "content_type": (
                        "Unsupported content type(s): "
                        f"{', '.join(invalid_content_types)}."
                    )
                }
            )

        return content_types or list(CONTENT_TYPE_GROUPS)

    def empty_results(self):
        return {group: [] for group in CONTENT_TYPE_GROUPS.values()}

    def get_union_queryset(self, query, user, content_types):
        querysets = []
        builders = {
            "project": self.project_queryset,
            "task": self.task_queryset,
            "client": self.client_queryset,
            "invoice": self.invoice_queryset,
            "purchase_order": self.purchase_order_queryset,
        }

        for content_type in content_types:
            queryset = builders[content_type](query, user)
            if queryset is not None:
                querysets.append(queryset)

        if not querysets:
            return None

        union_queryset = querysets[0]
        for queryset in querysets[1:]:
            union_queryset = union_queryset.union(queryset, all=True)
        return union_queryset

    def is_client_user(self, user):
        return getattr(user, "role", None) == UserRoleChoices.CLIENT

    def project_queryset(self, query, user):
        queryset = Project.objects.select_related("client").filter(
            Q(name__icontains=query)
            | Q(code__icontains=query)
            | Q(client__name__icontains=query)
        )
        if self.is_client_user(user):
            queryset = queryset.filter(client=user)

        return self.search_values(
            queryset,
            content_type="project",
            object_id="id",
            label="name",
            subtitle="client__name",
            url_prefix="/api/v1/project/projects/",
        )

    def task_queryset(self, query, user):
        queryset = Task.objects.select_related("project", "project__client").filter(
            Q(name__icontains=query)
            | Q(id__icontains=query)
            | Q(project__name__icontains=query)
            | Q(project__code__icontains=query)
        )
        if self.is_client_user(user):
            queryset = queryset.filter(project__client=user)

        return self.search_values(
            queryset,
            content_type="task",
            object_id="id",
            label="name",
            subtitle="project__name",
            url_prefix="/api/v1/project/tasks/",
        )

    def client_queryset(self, query, user):
        if self.is_client_user(user):
            return None

        queryset = User.objects.filter(role=UserRoleChoices.CLIENT).filter(
            Q(name__icontains=query)
            | Q(email__icontains=query)
            | Q(code__icontains=query)
            | Q(phone__icontains=query)
        )

        return self.search_values(
            queryset,
            content_type="client",
            object_id="id",
            label="name",
            subtitle="email",
            url_prefix="/api/v1/client/clients/",
        )

    def invoice_queryset(self, query, user):
        queryset = Invoice.objects.select_related("client", "project").annotate(
            search_code=Concat(
                Value("INV-"),
                LPad(Cast("id", CharField()), 5, Value("0")),
                output_field=CharField(),
            )
        )
        queryset = queryset.filter(
            Q(search_code__icontains=query)
            | Q(client__name__icontains=query)
            | Q(client__email__icontains=query)
            | Q(project__name__icontains=query)
            | Q(project__code__icontains=query)
        )
        if self.is_client_user(user):
            queryset = queryset.filter(client=user)

        return self.search_values(
            queryset,
            content_type="invoice",
            object_id="id",
            label="search_code",
            subtitle="client__name",
            url_prefix="/api/v1/billing/invoices/",
        )

    def purchase_order_queryset(self, query, user):
        queryset = PurchaseOrder.objects.select_related(
            "vendor",
            "task",
            "task__project",
            "task__project__client",
            "sale_order",
            "sale_order__client",
            "sale_order__project",
        ).annotate(
            code_text=Coalesce(
                Cast("code", CharField()),
                Value(""),
                output_field=CharField(),
            )
        )
        queryset = queryset.filter(
            Q(code_text__icontains=query)
            | Q(vendor__name__icontains=query)
            | Q(tracking_number__icontains=query)
            | Q(task__name__icontains=query)
            | Q(task__project__name__icontains=query)
            | Q(sale_order__project__name__icontains=query)
        )
        if self.is_client_user(user):
            queryset = queryset.filter(
                Q(task__project__client=user)
                | Q(sale_order__client=user)
            )

        return self.search_values(
            queryset,
            content_type="purchase_order",
            object_id="id",
            label="po_label",
            subtitle="vendor__name",
            url_prefix="/api/v1/purchase-order/orders/",
            extra_annotations={
                "po_label": Concat(
                    Value("PO-"),
                    Coalesce(
                        Cast("code", CharField()),
                        Cast("id", CharField()),
                        output_field=CharField(),
                    ),
                    output_field=CharField(),
                )
            },
        )

    def search_values(
        self,
        queryset,
        *,
        content_type,
        object_id,
        label,
        subtitle,
        url_prefix,
        extra_annotations=None,
    ):
        annotations = {
            "content_type": Value(content_type, output_field=CharField()),
            "object_id": Cast(object_id, BigIntegerField()),
            "label": Coalesce(
                Cast(label, CharField()),
                Value(""),
                output_field=CharField(),
            ),
            "subtitle": Coalesce(
                Cast(subtitle, CharField()),
                Value(""),
                output_field=CharField(),
            ),
            "url": Concat(
                Value(url_prefix),
                Cast("id", CharField()),
                Value("/"),
                output_field=CharField(),
            ),
        }
        if extra_annotations:
            queryset = queryset.annotate(**extra_annotations)

        return (
            queryset.order_by()
            .annotate(**annotations)
            .values(
                "content_type",
                "object_id",
                "label",
                "subtitle",
                "url",
                "created_at",
            )
        )

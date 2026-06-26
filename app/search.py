from django.contrib.postgres.search import (
    SearchQuery,
    SearchRank,
    SearchVector,
    TrigramSimilarity,
    TrigramWordSimilarity,
)
from django.db.models import BigIntegerField, CharField, F, Q, TextField, Value
from django.db.models.functions import Cast, Coalesce, Concat, Greatest, LPad
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from billing.models import Invoice
from client.models import Shipment
from project.models import Project, Task
from purchase_order.models import Order as PurchaseOrder
from user.constants import UserRoleChoices
from user.models import User


DEFAULT_LIMIT = 20
MAX_LIMIT = 50
MIN_QUERY_LENGTH = 2
SEARCH_CONFIG = "simple"
SEARCH_TYPE = "websearch"
MIN_RANK = 0.50
MIN_SIMILARITY = 0.60

CONTENT_TYPE_GROUPS = {
    "project": "projects",
    "task": "tasks",
    "client": "clients",
    "invoice": "invoices",
    "purchase_order": "purchase_orders",
    "shipping": "shipping",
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
    "shipping": "shipping",
    "shipment": "shipping",
    "shipments": "shipping",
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
        for row in queryset.order_by(
            "-rank", "-sim", "-created_at", "content_type", "label"
        )[:limit]:
            group = CONTENT_TYPE_GROUPS[row["content_type"]]
            results[group].append(
                {
                    "id": row["object_id"],
                    "type": row["content_type"],
                    "label": row["label"],
                    "subtitle": row["subtitle"],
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
            "shipping": self.shipping_queryset,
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
        queryset = Project.objects.select_related("client")
        if self.is_client_user(user):
            queryset = queryset.filter(client=user)
        queryset = self.apply_ranked_search(
            queryset,
            query,
            [
                ("name", "A"),
                ("code", "B"),
                ("client__name", "C"),
            ],
        )

        return self.search_values(
            queryset,
            content_type="project",
            object_id="id",
            label="name",
            subtitle="client__name",
        )

    def task_queryset(self, query, user):
        queryset = Task.objects.select_related(
            "project",
            "project__client",
            "purchase_order",
            "purchase_order__vendor",
        )
        if self.is_client_user(user):
            queryset = queryset.filter(project__client=user)
        queryset = self.apply_ranked_search(
            queryset,
            query,
            [
                ("name", "A"),
                ("description_text", "B"),
                ("project__name", "C"),
                ("project__code", "C"),
                ("purchase_order__code", "C"),
                ("purchase_order__vendor__name", "D"),
                ("id", "D"),
            ],
        )

        return self.search_values(
            queryset,
            content_type="task",
            object_id="id",
            label="name",
            subtitle="project__name",
        )

    def client_queryset(self, query, user):
        if self.is_client_user(user):
            return None

        queryset = self.apply_ranked_search(
            User.objects.filter(role=UserRoleChoices.CLIENT),
            query,
            [
                ("name", "A"),
                ("email", "B"),
                ("code", "B"),
                ("phone", "C"),
            ],
        )

        return self.search_values(
            queryset,
            content_type="client",
            object_id="id",
            label="name",
            subtitle="email",
        )

    def invoice_queryset(self, query, user):
        queryset = Invoice.objects.select_related("client", "project").annotate(
            search_code=Concat(
                Value("INV-"),
                LPad(Cast("id", CharField()), 5, Value("0")),
                output_field=CharField(),
            )
        )
        if self.is_client_user(user):
            queryset = queryset.filter(client=user)
        queryset = self.apply_ranked_search(
            queryset,
            query,
            [
                ("search_code", "A"),
                ("name", "B"),
                ("client__name", "B"),
                ("client__email", "C"),
                ("project__name", "C"),
                ("project__code", "D"),
            ],
        )

        return self.search_values(
            queryset,
            content_type="invoice",
            object_id="id",
            label="search_code",
            subtitle="client__name",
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
            po_label=Concat(
                Value("PO-"),
                Coalesce(
                    Cast("code", CharField()),
                    Cast("id", CharField()),
                    output_field=CharField(),
                ),
                output_field=CharField(),
            )
        )
        if self.is_client_user(user):
            queryset = queryset.filter(
                Q(task__project__client=user)
                | Q(sale_order__client=user)
            )
        queryset = self.apply_ranked_search(
            queryset,
            query,
            [
                ("po_label", "A"),
                ("vendor__name", "B"),
                ("tracking_number", "C"),
                ("task__name", "C"),
                ("task__project__name", "D"),
                ("sale_order__project__name", "D"),
            ],
        )

        return self.search_values(
            queryset,
            content_type="purchase_order",
            object_id="id",
            label="po_label",
            subtitle="vendor__name",
        )

    def shipping_queryset(self, query, user):
        queryset = Shipment.objects.select_related(
            "client",
            "order",
            "task",
            "task__project",
            "task__project__client",
        ).annotate(
            shipping_label=Concat(
                Value("SHP-"),
                Coalesce(
                    Cast("code", CharField()),
                    LPad(Cast("id", CharField()), 3, Value("0")),
                    output_field=CharField(),
                ),
                output_field=CharField(),
            )
        )
        if self.is_client_user(user):
            queryset = queryset.filter(
                Q(client=user)
                | Q(order__client=user)
                | Q(task__project__client=user)
            )
        queryset = self.apply_ranked_search(
            queryset,
            query,
            [
                ("shipping_label", "A"),
                ("tracking_number", "A"),
                ("shipstation_shipment_id", "B"),
                ("recipient", "B"),
                ("client__name", "C"),
                ("order__code", "C"),
                ("task__name", "D"),
                ("task__project__name", "D"),
                ("status", "D"),
                ("ship_via", "D"),
            ],
        )

        return self.search_values(
            queryset,
            content_type="shipping",
            object_id="id",
            label="shipping_label",
            subtitle="tracking_number",
        )

    def apply_ranked_search(self, queryset, query, weighted_fields):
        search_query = SearchQuery(
            query,
            search_type=SEARCH_TYPE,
            config=SEARCH_CONFIG,
        )
        aliases = {
            f"search_text_{index}": Coalesce(
                Cast(field, TextField()),
                Value(""),
                output_field=TextField(),
            )
            for index, (field, _weight) in enumerate(weighted_fields)
        }
        queryset = queryset.alias(**aliases)

        search_vector = None
        similarity_expressions = []
        contains_filter = Q()
        for index, (_field, weight) in enumerate(weighted_fields):
            alias = f"search_text_{index}"
            vector = SearchVector(alias, weight=weight, config=SEARCH_CONFIG)
            search_vector = vector if search_vector is None else search_vector + vector
            similarity_expressions.extend(
                [
                    TrigramSimilarity(alias, query),
                    TrigramWordSimilarity(query, alias),
                ]
            )
            contains_filter |= Q(**{f"{alias}__icontains": query})

        return (
            queryset.annotate(
                search=search_vector,
                rank=SearchRank(F("search"), search_query, normalization=2),
                sim=Greatest(*similarity_expressions),
            )
            .filter(
                Q(rank__gte=MIN_RANK)
                | Q(sim__gte=MIN_SIMILARITY)
                | contains_filter
            )
        )

    def search_values(
        self,
        queryset,
        *,
        content_type,
        object_id,
        label,
        subtitle,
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
            "rank": F("rank"),
            "sim": F("sim"),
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
                "created_at",
                "rank",
                "sim",
            )
        )

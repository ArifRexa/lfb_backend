from django.db.models import (
    CharField,
    DecimalField,
    F,
    FloatField,
    Func,
    IntegerField,
    Sum,
    Value,
)
from django.db.models.expressions import Expression
from django.db.models.sql.datastructures import BaseTable


class FormatDurationHMSFromEpoch(Func):
    """Format total seconds as 'H:MM:SS.cc' (e.g. '2465:32:15.23').

    The expression is wrapped in a subselect so it appears only once in SQL.
    Reusing %(expressions)s multiple times in a Func template duplicates correlated
    subqueries and breaks query parameter binding.
    """

    output_field = CharField()

    template = (
        "(SELECT "
        "FLOOR(ep / 3600)::bigint::text || ':' || "
        "LPAD((FLOOR(MOD(ep::numeric, 3600) / 60))::bigint::text, 2, '0') || ':' || "
        "TO_CHAR(MOD(ep::numeric, 60), 'FM00.00') "
        "FROM (SELECT COALESCE(%(expressions)s, 0) AS ep) AS _duration_epoch)"
    )


class JSONArrayKeySum(Func):
    """Per-row sum of `key` across a JSONB array of objects."""

    output_field_mapping = {
        IntegerField: "int",
        FloatField: "float",
        DecimalField: "decimal",
    }
    output_field_type = None

    def __init__(self, json_field, key: str, output_field=IntegerField(), **extra):
        self.output_field_type = self.output_field_mapping.get(output_field.__class__)
        super().__init__(json_field, Value(key), output_field=output_field, **extra)

    def as_postgresql(self, compiler, connection, **extra_context):
        json_sql, json_params = compiler.compile(self.source_expressions[0])
        key_sql, key_params = compiler.compile(self.source_expressions[1])
        sql = (
            "(SELECT COALESCE(SUM((elem->>"
            + key_sql
            + ")::"
            + self.output_field_type
            + "), 0) "
            "FROM jsonb_array_elements(COALESCE("
            + json_sql
            + ", '[]'::jsonb)) AS elem)"
        )
        return sql, (*key_params, *json_params)


class JsonbArrayElementsJoin(BaseTable):
    """CROSS JOIN LATERAL jsonb_array_elements(...) AS <alias>.

    ``join_type`` stays None so Query.join() does not rewrite it to INNER/LOUTER.
    """

    nullable = False

    def __init__(self, parent_alias, json_field="items", alias="item"):
        super().__init__(alias, alias)
        self.parent_alias = parent_alias
        self.json_field = json_field

    def as_sql(self, compiler, connection):
        qn = connection.ops.quote_name
        parent = compiler.quote_name_unless_alias(self.parent_alias)
        alias = compiler.quote_name_unless_alias(self.table_alias)
        sql = (
            "CROSS JOIN LATERAL jsonb_array_elements("
            f"COALESCE({parent}.{qn(self.json_field)}, '[]'::jsonb)"
            f") AS {alias}"
        )
        return sql, []

    def relabeled_clone(self, change_map):
        return self.__class__(
            change_map.get(self.parent_alias, self.parent_alias),
            json_field=self.json_field,
            alias=change_map.get(self.table_alias, self.table_alias),
        )

    @property
    def identity(self):
        return (
            self.__class__,
            self.table_name,
            self.table_alias,
            self.parent_alias,
            self.json_field,
        )


class LateralJsonbKey(Expression):
    """Read ``alias->>'key'`` from a LATERAL jsonb_array_elements join."""

    def __init__(
        self,
        join_alias,
        key,
        output_field,
        *,
        cast=None,
        coalesce=None,
    ):
        super().__init__(output_field=output_field)
        self.join_alias = join_alias
        self.key = key
        self.cast = cast
        self.coalesce = coalesce

    def as_sql(self, compiler, connection):
        compiler.query.ref_alias(self.join_alias)
        alias = compiler.quote_name_unless_alias(self.join_alias)
        key = self.key.replace("'", "''")
        sql = f"({alias}->>'{key}')"
        if self.cast:
            sql = f"({sql})::{self.cast}"
        if self.coalesce is not None:
            sql = f"COALESCE({sql}, {int(self.coalesce)})"
        return sql, []

    def relabeled_clone(self, change_map):
        clone = self.copy()
        clone.join_alias = change_map.get(self.join_alias, self.join_alias)
        return clone


def explode_jsonb_array(queryset, field_name="items", alias="item"):
    """CROSS JOIN LATERAL jsonb_array_elements on a JSONB array field.

    Annotates ``item_product_id``, ``item_product_name``,
    ``item_quantity_sold``, and ``item_quantity_suggested``.
    """
    qs = queryset._clone()
    parent_alias = qs.query.get_initial_alias()
    join = JsonbArrayElementsJoin(parent_alias, field_name, alias)
    actual_alias = qs.query.join(join)
    qs.query.ref_alias(actual_alias)
    qty = DecimalField(max_digits=16, decimal_places=3)
    return qs.annotate(
        item_product_id=LateralJsonbKey(
            actual_alias, "product_id", IntegerField(), cast="int"
        ),
        item_product_name=LateralJsonbKey(
            actual_alias, "product_name", CharField()
        ),
        item_quantity_sold=LateralJsonbKey(
            actual_alias,
            "quantity_sold",
            qty,
            cast="decimal",
            coalesce=0,
        ),
        item_quantity_suggested=LateralJsonbKey(
            actual_alias,
            "quantity_suggested",
            qty,
            cast="decimal",
            coalesce=0,
        ),
    )

from django.db.models import CharField, F, Func, IntegerField, Sum, Value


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


class JSONArrayKeySum(Func, output_field=IntegerField()):
    """Per-row sum of `key` across a JSONB array of objects."""

    def __init__(self, json_field, key: str, **extra):
        super().__init__(json_field, Value(key), **extra)

    def as_postgresql(self, compiler, connection, **extra_context):
        json_sql, json_params = compiler.compile(self.source_expressions[0])
        key_sql, key_params = compiler.compile(self.source_expressions[1])
        sql = (
            "(SELECT COALESCE(SUM((elem->>" + key_sql + ")::int), 0) "
            "FROM jsonb_array_elements(COALESCE("
            + json_sql
            + ", '[]'::jsonb)) AS elem)"
        )
        return sql, (*key_params, *json_params)

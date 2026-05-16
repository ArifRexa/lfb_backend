from django.db.models import Func, CharField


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

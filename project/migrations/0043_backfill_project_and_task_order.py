from django.db import migrations, models


BATCH_SIZE = 1000


def _compact_order_values(model, db_alias):
    queryset = (
        model._base_manager.using(db_alias)
        .alias(
            _zero_order_last=models.Case(
                models.When(order=0, then=models.Value(1)),
                default=models.Value(0),
                output_field=models.IntegerField(),
            )
        )
        .order_by("_zero_order_last", "order", "id")
    )

    batch = []
    for index, instance in enumerate(queryset.iterator(chunk_size=BATCH_SIZE), start=1):
        if instance.order != index:
            instance.order = index
            batch.append(instance)

        if len(batch) >= BATCH_SIZE:
            model._base_manager.using(db_alias).bulk_update(
                batch, ["order"], batch_size=BATCH_SIZE
            )
            batch.clear()

    if batch:
        model._base_manager.using(db_alias).bulk_update(
            batch, ["order"], batch_size=BATCH_SIZE
        )


def backfill_order(apps, schema_editor):
    Project = apps.get_model("project", "Project")
    Task = apps.get_model("project", "Task")
    db_alias = schema_editor.connection.alias

    _compact_order_values(Project, db_alias)
    _compact_order_values(Task, db_alias)


class Migration(migrations.Migration):

    dependencies = [
        ('project', '0042_project_order_task_order'),
    ]

    operations = [
        migrations.AlterField(
            model_name='project',
            name='order',
            field=models.PositiveIntegerField(default=0, help_text='Order of the project in the list'),
        ),
        migrations.AlterField(
            model_name='task',
            name='order',
            field=models.PositiveIntegerField(default=0, help_text='Order of the task in the list'),
        ),
        migrations.RunPython(
            backfill_order,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
from django.db import migrations


def drop_task_vertical_column(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_name = 'project_task'
              AND column_name = 'vertical'
            """
        )
        if cursor.fetchone():
            schema_editor.execute(
                "ALTER TABLE project_task DROP COLUMN vertical"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("project", "0043_backfill_project_and_task_order"),
    ]

    operations = [
        migrations.RunPython(drop_task_vertical_column, migrations.RunPython.noop),
    ]

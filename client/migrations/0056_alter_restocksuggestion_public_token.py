from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0055_alter_restocksuggestion_date"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="restocksuggestion",
            name="public_token",
        ),
    ]

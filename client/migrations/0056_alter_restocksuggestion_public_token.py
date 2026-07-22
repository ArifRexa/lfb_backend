from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0055_restocksuggestion_public_token"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="restocksuggestion",
            name="public_token",
        ),
    ]

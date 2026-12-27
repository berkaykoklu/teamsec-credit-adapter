from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("adapter", "0004_retryable"),
    ]

    operations = [
        migrations.AddField(
            model_name="syncrun",
            name="examples",
            field=models.JSONField(default=list),
        ),
    ]

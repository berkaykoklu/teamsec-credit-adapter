from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("adapter", "0006_column_mapping")]
    operations = [migrations.AddField("syncrun", "column_names", models.JSONField(default=dict))]

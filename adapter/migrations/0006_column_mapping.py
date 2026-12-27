import django.db.models.deletion
from django.db import migrations, models

SECURE = """
ALTER TABLE adapter_columnmapping ENABLE ROW LEVEL SECURITY;
ALTER TABLE adapter_columnmapping FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON adapter_columnmapping
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
GRANT SELECT, INSERT, UPDATE, DELETE ON adapter_columnmapping TO teamsec_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO teamsec_app;
"""


class Migration(migrations.Migration):
    dependencies = [("adapter", "0005_examples")]
    operations = [
        migrations.CreateModel(
            name="ColumnMapping",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "loan_type",
                    models.CharField(choices=[("RETAIL", "Retail"), ("COMMERCIAL", "Commercial")], max_length=10),
                ),
                ("dataset", models.CharField(max_length=10)),
                ("signature", models.CharField(max_length=64)),
                ("source", models.CharField(max_length=200)),
                ("target", models.CharField(blank=True, max_length=40)),
                (
                    "status",
                    models.CharField(
                        choices=[("ACCEPTED", "Accepted"), ("PENDING", "Pending"), ("REJECTED", "Rejected")],
                        max_length=10,
                    ),
                ),
                ("reasons", models.JSONField(default=list)),
                ("samples", models.JSONField(default=list)),
                ("model", models.CharField(blank=True, max_length=60)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("decided_by", models.CharField(blank=True, max_length=150)),
                (
                    "tenant",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="adapter.tenant"),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "loan_type", "dataset", "signature", "source"),
                        name="one_mapping_per_column",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("status", "ACCEPTED")),
                        fields=("tenant", "loan_type", "dataset", "signature", "target"),
                        name="one_column_per_target",
                    ),
                ],
            },
        ),
        migrations.RunSQL(SECURE, migrations.RunSQL.noop),
    ]

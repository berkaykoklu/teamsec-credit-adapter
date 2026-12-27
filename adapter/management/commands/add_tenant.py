"""Adds a bank: the tenant row and its warehouse partitions."""

from django.core.management.base import BaseCommand
from django.db import connections, transaction

from adapter.models import Tenant


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("tenant_id")
        parser.add_argument("name")

    def handle(self, *, tenant_id, name, **_):
        with transaction.atomic("owner"), connections["owner"].cursor() as cur:
            cur.execute("SELECT warehouse.add_tenant(%s)", [tenant_id])
            Tenant.objects.using("owner").update_or_create(id=tenant_id, defaults={"name": name})
        self.stdout.write(f"{tenant_id} is ready")

"""Adds BANK001, BANK002, BANK003 and one user for each bank."""

import os

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from adapter.models import TenantUser


class Command(BaseCommand):
    help = __doc__

    def handle(self, **_):
        password = os.environ.get("DEMO_PASSWORD")
        if not password:
            raise CommandError("set DEMO_PASSWORD")
        for n in (1, 2, 3):
            tenant = f"BANK00{n}"
            call_command("add_tenant", tenant, f"Demo Bank {n}", stdout=self.stdout)
            with transaction.atomic("owner"):
                user, _created = User.objects.using("owner").get_or_create(username=tenant.lower())
                user.set_password(password)
                user.save(using="owner")
                TenantUser.objects.using("owner").update_or_create(user=user, defaults={"tenant_id": tenant})

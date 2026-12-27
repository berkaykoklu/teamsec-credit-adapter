"""Runs waiting syncs and checks the banks for new data."""

import logging
import signal
import threading
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from adapter import sync
from adapter.bank_client import BankClient, BankError
from adapter.models import LoanType, SyncRun, Tenant
from adapter.tenancy import tenant_scope

log = logging.getLogger("adapter.worker")
RETRY_AFTER = timedelta(minutes=5)


class Poller:
    """Asks each bank for its version and queues a sync for new data."""

    def __init__(self):
        self._last_seen: dict[tuple[str, str], str] = {}

    def check(self, tenant_id: str, loan_type: str) -> bool:
        try:
            with BankClient(tenant_id) as bank:
                found = bank.version(loan_type)
        except BankError as e:
            log.warning("poll %s %s: %s", tenant_id, loan_type, e)
            return False
        if found is None:
            return False
        # A bank sends two files one after the other. Wait until two checks give
        # the same version, so that new credits do not meet old payments.
        stable = self._last_seen.get((tenant_id, loan_type)) == found.version
        self._last_seen[tenant_id, loan_type] = found.version
        if not stable or not self._is_new(tenant_id, loan_type, found.version):
            return False
        sync.request_sync(tenant_id, loan_type, trigger="poll")
        return True

    @staticmethod
    def _is_new(tenant_id: str, loan_type: str, version: str) -> bool:
        with tenant_scope(tenant_id):
            last = SyncRun.objects.filter(loan_type=loan_type).order_by("-created_at").first()
        if last is None:
            return True
        if last.status in sync.OPEN:
            return False
        if last.status == SyncRun.Status.FAILED:
            return last.finished_at < timezone.now() - RETRY_AFTER
        if last.status == SyncRun.Status.REJECTED:
            # A rejected version is not tried again. The bank must send a new file.
            return last.source_version != version
        return sync.loaded_version(tenant_id, loan_type) != version


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=10, help="seconds between two checks of the banks")

    def handle(self, *, interval, **_):
        stop = threading.Event()
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: stop.set())
        poller, next_poll = Poller(), 0.0
        log.info("worker started, interval %s s", interval)
        while not stop.is_set():
            try:
                poll = time.monotonic() >= next_poll
                if poll:
                    next_poll = time.monotonic() + interval
                for tenant_id in Tenant.objects.order_by("id").values_list("id", flat=True):
                    for loan_type in LoanType.values:
                        if stop.is_set():
                            return
                        if poll:
                            poller.check(tenant_id, loan_type)
                        sync.run_next(tenant_id, loan_type)
            except Exception:
                log.exception("worker loop error")
                close_old_connections()
            stop.wait(1)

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
    """Asks each bank for its version and queues a sync for new data.

    A bank sends two files one after the other. New credits must not meet old
    payments, so the poller waits:
    - both files are new: until two checks give the same version
    - only one file is new: `one_file_wait` seconds, because the other file can still come
    """

    def __init__(self, one_file_wait: float = 120, clock=time.monotonic):
        self.one_file_wait = one_file_wait
        self._clock = clock
        self._first_seen: dict[tuple[str, str], tuple[str, float]] = {}

    def check(self, tenant_id: str, loan_type: str) -> bool:
        try:
            with BankClient(tenant_id) as bank:
                found = bank.version(loan_type)
        except BankError as e:
            log.warning("poll %s %s: %s", tenant_id, loan_type, e)
            return False
        if found is None:
            return False
        key, now = (tenant_id, loan_type), self._clock()
        version, since = self._first_seen.get(key, ("", now))
        if version != found.version:
            self._first_seen[key] = (found.version, now)
            return False
        loaded = sync.loaded_version(tenant_id, loan_type)
        if self._one_file_changed(loaded, found.version) and now - since < self.one_file_wait:
            return False
        if not self._is_new(tenant_id, loan_type, found.version, loaded):
            return False
        sync.request_sync(tenant_id, loan_type, trigger="poll")
        return True

    @staticmethod
    def _one_file_changed(old: str | None, new: str) -> bool:
        pairs = list(zip((old or "").split("-"), new.split("-"), strict=False))
        return len(pairs) == 2 and sum(a != b for a, b in pairs) == 1

    @staticmethod
    def _is_new(tenant_id: str, loan_type: str, version: str, loaded: str | None) -> bool:
        with tenant_scope(tenant_id):
            last = SyncRun.objects.defer("examples").filter(loan_type=loan_type).order_by("-created_at").first()
        if last is None:
            return True
        if last.status in sync.OPEN:
            return False
        if last.status == SyncRun.Status.FAILED or last.retryable:
            return last.finished_at < timezone.now() - RETRY_AFTER
        if last.status == SyncRun.Status.REJECTED:
            # A rejected version is not tried again. The bank must send a new file.
            return last.source_version != version
        return loaded != version


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=10, help="seconds between two checks of the banks")
        parser.add_argument("--one-file-wait", type=float, default=120, help="seconds to wait for the second file")

    def handle(self, *, interval, one_file_wait, **_):
        stop = threading.Event()
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: stop.set())
        poller, next_poll = Poller(one_file_wait), 0.0
        log.info("worker started, interval %s s", interval)
        while not stop.is_set():
            poll = time.monotonic() >= next_poll
            if poll:
                next_poll = time.monotonic() + interval
            run_once(poller, poll, stop.is_set)
            stop.wait(1)


def run_once(poller: Poller, poll: bool = True, stopped=lambda: False) -> None:
    """One round over all banks. A problem of one bank does not stop the other banks."""
    try:
        tenants = list(Tenant.objects.order_by("id").values_list("id", flat=True))
    except Exception:
        log.exception("the database is not available")
        close_old_connections()
        return
    for tenant_id in tenants:
        for loan_type in LoanType.values:
            if stopped():
                return
            try:
                if poll:
                    poller.check(tenant_id, loan_type)
                sync.run_next(tenant_id, loan_type)
            except Exception:
                log.exception("worker error for %s %s", tenant_id, loan_type)
                close_old_connections()

"""Sync queue and the sync itself: fetch, validate, normalise, replace."""

import json
import logging
import tempfile
from pathlib import Path

import credit_core
from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from adapter import columns, llm, warehouse
from adapter.bank_client import BankClient, BankError
from adapter.models import DatasetProfile, SyncIssue, SyncRun
from adapter.tenancy import tenant_scope

log = logging.getLogger(__name__)
Status = SyncRun.Status
DATASETS = ("credits", "payments")
OPEN = (Status.QUEUED, Status.RUNNING)


def request_sync(tenant_id: str, loan_type: str, trigger: str = "manual", force: bool = False) -> tuple[SyncRun, bool]:
    """Adds a run to the queue. If one is waiting already, that run is returned."""
    with tenant_scope(tenant_id):
        try:
            with transaction.atomic():
                run = SyncRun.objects.create(tenant_id=tenant_id, loan_type=loan_type, trigger=trigger, force=force)
            return run, True
        except IntegrityError:
            waiting = SyncRun.objects.filter(loan_type=loan_type, status=Status.QUEUED).first()
            if waiting:
                if force and not waiting.force:
                    waiting.force = True
                    waiting.save(update_fields=["force"])
                return waiting, False
            raise


def _lock(name: str, key: str) -> bool:
    with connection.cursor() as cur:
        cur.execute(f"SELECT {name}(hashtextextended(%s, 0))", [key])
        return cur.fetchone()[0]


def run_next(tenant_id: str, loan_type: str, classifier: llm.Classifier | None = None) -> SyncRun | None:
    """Runs the oldest waiting sync of (tenant, loan type).

    The session lock lets several workers run at the same time, but only one per
    (tenant, loan type). PostgreSQL frees the lock if a worker dies.
    """
    key = f"sync:{tenant_id}:{loan_type}"
    if not _lock("pg_try_advisory_lock", key):
        return None
    try:
        with tenant_scope(tenant_id):
            runs = SyncRun.objects.filter(loan_type=loan_type)
            # We have the lock, so a RUNNING row is from a worker that stopped.
            runs.filter(status=Status.RUNNING).update(
                status=Status.FAILED, message="the worker stopped", finished_at=timezone.now()
            )
            run = runs.filter(status=Status.QUEUED).order_by("created_at").first()
            if run is None:
                return None
            run.status, run.started_at = Status.RUNNING, timezone.now()
            run.save()
        _execute(run, classifier or llm.default_classifier())
        return run
    finally:
        _lock("pg_advisory_unlock", key)


def _execute(run: SyncRun, classifier) -> None:
    try:
        with BankClient(run.tenant_id) as bank, tempfile.TemporaryDirectory(dir=settings.WORK_DIR) as tmp:
            _sync(run, bank, Path(tmp), classifier)
    except (BankError, warehouse.LoadError) as e:
        _finish(run, Status.FAILED, str(e))
    except Exception as e:
        log.exception("sync %s failed", run.id)
        # The details stay in the log. The user sees only the type.
        _finish(run, Status.FAILED, f"internal error: {type(e).__name__}")
    log.info("sync %s %s %s: %s %s", run.id, run.tenant_id, run.loan_type, run.status, run.message)


def _sync(run: SyncRun, bank: BankClient, tmp: Path, classifier) -> None:
    source = bank.version(run.loan_type)
    if source is None:
        raise BankError("the bank does not have a credit file and a payment file")
    run.source_version = source.version
    if not run.force and source.version == loaded_version(run.tenant_id, run.loan_type):
        return _finish(run, Status.SKIPPED, "the warehouse has this version")

    raw = {d: tmp / f"{d}.ndjson.gz" for d in DATASETS}
    clean = {d: tmp / f"{d}.copy" for d in DATASETS}
    for d in DATASETS:
        bank.download(run.loan_type, d, raw[d])
    # Credits and payments must be from the same version.
    after = bank.version(run.loan_type)
    if after is None or after.version != source.version:
        raise BankError("the bank data changed during the download, sync again")

    def process(files: dict[str, Path]) -> dict:
        mapping = llm.known_mapping(run.tenant_id)
        cap = settings.ISSUE_SAMPLE_CAP
        return json.loads(
            credit_core.process(
                run.loan_type,
                *(files[d] for d in DATASETS),
                *(clean[d] for d in DATASETS),
                mapping,
                cap,
                settings.PLAIN_RATE_IS_PERCENT.get(run.tenant_id),
            )
        )

    waiting = 0
    try:
        waiting = columns.standardize(run, raw, process, classifier)
    except llm.ModelNotAvailable:
        run.retryable = True  # the worker tries this version again later
    report = process(raw)
    if llm.is_safe_to_ask(report):
        try:
            if llm.resolve(run.tenant_id, report["unknown_categories"], classifier):
                report = process(raw)
        except llm.ModelNotAvailable:
            run.retryable = True

    received = {"credits": report["credit_rows"], "payments": report["payment_rows"]}
    if received != source.rows:
        detail = ", ".join(f"{d} {received[d]} of {source.rows[d]} rows" for d in DATASETS)
        raise BankError(f"incomplete download: {detail}")

    for name in (
        "credit_rows",
        "payment_rows",
        "error_count",
        "warning_count",
        "corrected_count",
        "summary",
        "formats",
        "examples",
    ):
        setattr(run, name, report[name])
    with tenant_scope(run.tenant_id):
        SyncIssue.objects.bulk_create(
            SyncIssue(
                run=run,
                tenant_id=run.tenant_id,
                record_key=i.pop("key"),
                raw_value=i.pop("raw"),
                corrected_value=i.pop("corrected"),
                **i,
            )
            for i in report["samples"]
        )
    if report["error_count"]:
        message = f"{report['error_count']} validation errors, the old data stays"
        if waiting:
            message += f". {waiting} column names wait for your approval"
        return _finish(run, Status.REJECTED, message)
    warehouse.replace(run, clean, report)


def _finish(run: SyncRun, status: str, message: str) -> None:
    run.status, run.message, run.finished_at = status, message[:500], timezone.now()
    with tenant_scope(run.tenant_id):
        run.save()


def loaded_version(tenant_id: str, loan_type: str) -> str | None:
    """The version that is in the warehouse now."""
    with tenant_scope(tenant_id):
        loaded = DatasetProfile.objects.filter(loan_type=loan_type)
        return loaded.values_list("run__source_version", flat=True).first()

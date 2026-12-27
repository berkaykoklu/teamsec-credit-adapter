"""Control tables. The loan data is in the `warehouse` schema (migration 0002)."""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class LoanType(models.TextChoices):
    RETAIL = "RETAIL"
    COMMERCIAL = "COMMERCIAL"


class Tenant(models.Model):
    id = models.CharField(primary_key=True, max_length=20)
    name = models.CharField(max_length=100)


class TenantUser(models.Model):
    """A user belongs to exactly one bank."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, models.CASCADE, primary_key=True, related_name="membership")
    tenant = models.ForeignKey(Tenant, models.CASCADE)


class SyncRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "QUEUED"
        RUNNING = "RUNNING"
        SUCCEEDED = "SUCCEEDED"
        REJECTED = "REJECTED"  # validation errors, the old data stays
        FAILED = "FAILED"  # technical error, the old data stays
        SKIPPED = "SKIPPED"  # the warehouse already has this version

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    tenant = models.ForeignKey(Tenant, models.CASCADE)
    loan_type = models.CharField(max_length=10, choices=LoanType)
    trigger = models.CharField(max_length=10, default="manual")
    force = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status, default=Status.QUEUED)
    source_version = models.CharField(max_length=64, blank=True)
    retryable = models.BooleanField(default=False)  # rejected only because the LLM was not available
    message = models.CharField(max_length=500, blank=True)
    credit_rows = models.IntegerField(default=0)
    payment_rows = models.IntegerField(default=0)
    error_count = models.IntegerField(default=0)
    warning_count = models.IntegerField(default=0)
    corrected_count = models.IntegerField(default=0)
    summary = models.JSONField(default=list)
    formats = models.JSONField(default=dict)
    examples = models.JSONField(default=list)  # source rows for a few issues of each rule
    column_names = models.JSONField(default=dict)  # {dataset: {our name: name in the file}}, only renamed columns
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["tenant", "loan_type", "-created_at"])]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "loan_type"], condition=Q(status="QUEUED"), name="one_queued_run")
        ]


class SyncIssue(models.Model):
    """A sample of the validation issues. The full counts are in SyncRun.summary."""

    run = models.ForeignKey(SyncRun, models.CASCADE, related_name="issues")
    tenant = models.ForeignKey(Tenant, models.CASCADE)
    severity = models.CharField(max_length=10)
    rule = models.CharField(max_length=40)
    dataset = models.CharField(max_length=10)
    field = models.CharField(max_length=40, blank=True)
    row = models.BigIntegerField()
    record_key = models.CharField(max_length=200, blank=True)
    raw_value = models.CharField(max_length=200, null=True)
    corrected_value = models.CharField(max_length=200, null=True)


class DatasetProfile(models.Model):
    """Statistics of the data that is in the warehouse now."""

    tenant = models.ForeignKey(Tenant, models.CASCADE)
    loan_type = models.CharField(max_length=10, choices=LoanType)
    run = models.ForeignKey(SyncRun, models.PROTECT)
    credit_rows = models.IntegerField()
    payment_rows = models.IntegerField()
    profile = models.JSONField()
    loaded_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "loan_type"], name="one_profile")]


class CategoryMapping(models.Model):
    """Audit log and cache of the LLM mapping."""

    class Status(models.TextChoices):
        ACCEPTED = "ACCEPTED"
        REJECTED = "REJECTED"  # the model gave no valid code
        BLOCKED = "BLOCKED"  # not a category word, so it was not sent

    tenant = models.ForeignKey(Tenant, models.CASCADE)
    source_key = models.CharField(max_length=200)
    source_value = models.CharField(max_length=200)
    code = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=10, choices=Status)
    model = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "source_key"], name="one_mapping_per_value")]


class ColumnMapping(models.Model):
    """One unknown column of one file structure. It is the cache, the audit log and the approval list."""

    class Status(models.TextChoices):
        ACCEPTED = "ACCEPTED"
        PENDING = "PENDING"  # a check failed, the user decides
        REJECTED = "REJECTED"  # refused by the user, or the model found no target

    tenant = models.ForeignKey(Tenant, models.CASCADE)
    loan_type = models.CharField(max_length=10, choices=LoanType)
    dataset = models.CharField(max_length=10)
    signature = models.CharField(max_length=64)  # hash of the column names of the file
    source = models.CharField(max_length=200)
    target = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=10, choices=Status)
    reasons = models.JSONField(default=list)
    samples = models.JSONField(default=list)
    model = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.CharField(max_length=150, blank=True)  # empty: the checks decided

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "loan_type", "dataset", "signature", "source"], name="one_mapping_per_column"
            ),
            models.UniqueConstraint(
                fields=["tenant", "loan_type", "dataset", "signature", "target"],
                condition=Q(status="ACCEPTED"),
                name="one_column_per_target",
            ),
        ]

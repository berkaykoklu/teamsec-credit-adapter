"""Atomic replacement and reading of the warehouse data."""

import json
from pathlib import Path

import credit_core
from django.utils import timezone
from psycopg import sql

from adapter.models import DatasetProfile, SyncRun
from adapter.tenancy import tenant_scope

TABLES = {"credits": "credit", "payments": "payment"}
KEYS = {"credits": ["loan_account_number"], "payments": ["loan_account_number", "installment_number"]}


class LoadError(Exception):
    pass


def columns(loan_type: str, dataset: str) -> list[str]:
    """`bank_row` has the values as the bank sent them. The other columns are normalised.

    Its keys are our names. `SyncRun.column_names` has the name in the file if it was different.
    """
    return [*credit_core.columns("PAYMENT" if dataset == "payments" else loan_type), "bank_row"]


def replace(run: SyncRun, files: dict[str, Path], report: dict) -> None:
    """Replaces the data of (tenant, loan type) in one transaction.

    Readers see the old data until the commit and the new data after it.
    Any error rolls back everything, so the old data stays.
    """
    rows = {"credits": report["credit_rows"], "payments": report["payment_rows"]}
    with tenant_scope(run.tenant_id) as cur:
        for dataset, table in TABLES.items():
            names = columns(run.loan_type, dataset)
            ids = {
                "stage": sql.Identifier(f"stage_{table}"),
                "target": sql.Identifier("warehouse", table),
                "cols": sql.SQL(", ").join(map(sql.Identifier, names)),
            }
            # PostgreSQL refuses COPY FROM on a table with row-level security.
            # The rows go to a temporary table first, then through the policy with INSERT.
            cur.execute(
                sql.SQL("CREATE TEMP TABLE {stage} ON COMMIT DROP AS SELECT {cols} FROM {target} WITH NO DATA").format(
                    **ids
                )
            )
            with (
                cur.copy(sql.SQL("COPY {stage} ({cols}) FROM STDIN").format(**ids)) as copy,
                files[dataset].open("rb") as f,
            ):
                while chunk := f.read(1 << 20):
                    copy.write(chunk)
            key = [run.tenant_id, run.loan_type]
            cur.execute(sql.SQL("DELETE FROM {target} WHERE tenant_id = %s AND loan_type = %s").format(**ids), key)
            cur.execute(
                sql.SQL(
                    "INSERT INTO {target} (tenant_id, loan_type, {cols}) SELECT %s, %s, {cols} FROM {stage}"
                ).format(**ids),
                key,
            )
            if cur.rowcount != rows[dataset]:
                raise LoadError(f"{dataset}: expected {rows[dataset]} rows, loaded {cur.rowcount}")
        DatasetProfile.objects.update_or_create(
            tenant_id=run.tenant_id,
            loan_type=run.loan_type,
            defaults={
                "run": run,
                "credit_rows": rows["credits"],
                "payment_rows": rows["payments"],
                "profile": report["profile"],
                "loaded_at": timezone.now(),
            },
        )
        run.status = SyncRun.Status.SUCCEEDED
        run.finished_at = timezone.now()
        run.save()


def _dicts(cur) -> list[dict]:
    names = [c.name for c in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def read_page(
    tenant_id: str, loan_type: str, dataset: str, limit: int, after: list | None, loan: str | None
) -> list[dict]:
    """Keyset pagination: the last page is as fast as the first page."""
    names = columns(loan_type, dataset)
    keys = sql.SQL(", ").join(map(sql.Identifier, KEYS[dataset]))
    where, params = [sql.SQL("tenant_id = %s AND loan_type = %s")], [tenant_id, loan_type]
    if loan:
        where.append(sql.SQL("loan_account_number = %s"))
        params.append(loan)
    if after:
        marks = sql.SQL(", ").join([sql.Placeholder()] * len(after))
        where.append(sql.SQL("({}) > ({})").format(keys, marks))
        params += after
    query = sql.SQL("SELECT {} FROM {} WHERE {} ORDER BY {} LIMIT %s").format(
        sql.SQL(", ").join(map(sql.Identifier, names)),
        sql.Identifier("warehouse", TABLES[dataset]),
        sql.SQL(" AND ").join(where),
        keys,
    )
    with tenant_scope(tenant_id) as cur:
        cur.execute(query, [*params, limit])
        rows = _dicts(cur)
    for row in rows:
        row["bank_row"] = json.loads(row["bank_row"])  # Django returns jsonb as text for plain SQL
    return rows


def summary(tenant_id: str, loan_type: str) -> dict:
    """Portfolio figures for the charts."""
    key = [tenant_id, loan_type]
    area = "customer_province_code" if loan_type == "RETAIL" else "customer_region_code"
    with tenant_scope(tenant_id) as cur:
        cur.execute(
            """SELECT count(*) AS loans, count(DISTINCT customer_id) AS customers,
                      coalesce(sum(original_loan_amount), 0) AS original,
                      coalesce(sum(outstanding_principal_balance), 0) AS balance,
                      sum(nominal_interest_rate * outstanding_principal_balance)
                          / nullif(sum(outstanding_principal_balance), 0) AS weighted_rate,
                      coalesce(sum(outstanding_principal_balance) FILTER (WHERE days_past_due > 30), 0)
                          AS balance_30_plus
               FROM warehouse.credit WHERE tenant_id = %s AND loan_type = %s""",
            key,
        )
        totals = _dicts(cur)[0]
        cur.execute(
            """SELECT b.label, count(c.*) AS loans, coalesce(sum(c.outstanding_principal_balance), 0) AS balance
               FROM (VALUES (1, '0', 0, 0), (2, '1-30', 1, 30), (3, '31-60', 31, 60), (4, '61-90', 61, 90),
                            (5, '90+', 91, 1000000)) AS b(n, label, low, high)
               LEFT JOIN warehouse.credit c ON c.days_past_due BETWEEN b.low AND b.high
                    AND c.tenant_id = %s AND c.loan_type = %s
               GROUP BY b.n, b.label ORDER BY b.n""",
            key,
        )
        delinquency = _dicts(cur)
        cur.execute(
            """SELECT to_char(scheduled_payment_date, 'YYYY-MM') AS month,
                      sum(principal_component) AS principal, sum(interest_component) AS interest
               FROM warehouse.payment
               WHERE tenant_id = %s AND loan_type = %s AND installment_status <> 'CLOSED'
               GROUP BY 1 ORDER BY 1""",
            key,
        )
        cash_flow = _dicts(cur)
        cur.execute(
            sql.SQL(
                """SELECT {area} AS label, count(*) AS loans, sum(outstanding_principal_balance) AS balance
                   FROM warehouse.credit WHERE tenant_id = %s AND loan_type = %s
                   GROUP BY 1 ORDER BY 3 DESC LIMIT 10"""
            ).format(area=sql.Identifier(area)),
            key,
        )
        areas = _dicts(cur)
    return {"totals": totals, "delinquency": delinquency, "cash_flow": cash_flow, "areas": areas}

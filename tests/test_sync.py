import json
import threading
from datetime import timedelta

import httpx
import psycopg
import pytest
from django.conf import settings
from django.db import connection, connections
from django.utils import timezone

from adapter import sync, warehouse
from adapter.bank_client import BankClient
from adapter.management.commands.run_worker import Poller
from adapter.models import SyncRun
from adapter.tenancy import tenant_scope
from tests import data


def test_different_notations_give_equal_data(api):
    api.load(1, credit={"loan_start_date": "20240115", "nominal_interest_rate": "18.5", "loan_status_code": "K"})
    first = api.loans()[0]
    run = api.load(
        1,
        credit={
            "loan_start_date": "15.01.2024",
            "nominal_interest_rate": "1850 bps",
            "kkdf_rate": "%15",
            "loan_status_code": "Kapalı",
            "original_loan_amount": "1.000,00 TL",
        },
    )
    assert run["status"] == "SUCCEEDED"
    second = api.loans()[0]
    assert second.pop("bank_row") != first.pop("bank_row")
    assert second == first
    assert first["loan_start_date"] == "2024-01-15"
    assert float(first["nominal_interest_rate"]) == 0.185
    assert first["loan_status_code"] == "CLOSED"


def test_payment_of_an_unknown_loan_is_rejected(api):
    api.upload("RETAIL", "credits", data.credits(3))
    api.upload("RETAIL", "payments", data.payments(4))
    run = api.sync()
    assert run["status"] == "REJECTED"
    assert [(s["rule"], s["count"]) for s in run["summary"]] == [("ORPHAN_PAYMENT", 2)]


def test_correction_is_in_the_warehouse_and_in_the_report(api):
    run = api.load(1, credit={"total_installment_count": "0"})
    assert (run["status"], run["corrected_count"]) == ("SUCCEEDED", 1)
    assert run["issues"][0]["corrected_value"] == "total=2 open=1 paid=1"
    loan = api.loans()[0]
    assert loan["total_installment_count"] == 0  # the bank value
    assert loan["fixed_total_installment_count"] == 2


def test_bank_values_are_kept_for_every_row(api):
    sent = {"loan_start_date": "15.01.2024", "nominal_interest_rate": "%18,5", "loan_status_code": "Kapalı"}
    api.load(2, credit=sent)
    loan = api.loans()[0]
    assert (loan["loan_start_date"], loan["loan_status_code"]) == ("2024-01-15", "CLOSED")
    assert {k: loan["bank_row"][k] for k in sent} == sent
    assert api.loans(dataset="payments")[0]["bank_row"]["actual_payment_date"] == "20250201"


def test_same_version_is_skipped_and_force_loads_again(api):
    api.load(5)
    assert api.sync()["status"] == "SKIPPED"
    assert api.sync(force=True)["status"] == "SUCCEEDED"


def test_error_in_the_load_rolls_back_everything(api, monkeypatch):
    api.load(10)

    def broken(*args, **kwargs):
        raise psycopg.OperationalError("disk full on host db-internal-7")

    # The credits are replaced already when the profile is written.
    monkeypatch.setattr(warehouse.DatasetProfile.objects, "update_or_create", broken)
    run = api.load(20)
    assert run["status"] == "FAILED"
    assert "db-internal-7" not in run["message"]
    assert len(api.loans()) == 10 and len(api.loans(dataset="payments")) == 20


def test_reader_sees_the_old_data_during_the_load(api, monkeypatch):
    api.load(10)
    seen = []
    original = warehouse.DatasetProfile.objects.update_or_create

    def read_from_other_connection(*args, **kwargs):
        def read():
            seen.append(len(api.loans()))
            connection.close()

        t = threading.Thread(target=read)
        t.start()
        t.join(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(warehouse.DatasetProfile.objects, "update_or_create", read_from_other_connection)
    assert api.load(20)["status"] == "SUCCEEDED"
    assert seen == [10]
    assert len(api.loans()) == 20


def test_bank_is_not_available(api, monkeypatch):
    api.load(5)
    monkeypatch.setattr(settings, "BANK_URL", "http://127.0.0.1:9")
    run = api.sync()
    assert run["status"] == "FAILED" and "not available" in run["message"]
    assert len(api.loans()) == 5


def test_only_one_file_at_the_bank(api):
    api.upload("RETAIL", "credits", data.credits(5))
    assert api.sync()["status"] == "FAILED"


def test_change_during_the_download_is_detected(api, monkeypatch):
    api.load(5)
    api.upload("RETAIL", "credits", data.credits(6))
    api.upload("RETAIL", "payments", data.payments(6))
    download = BankClient.download

    def slow(self, loan_type, dataset, target):
        download(self, loan_type, dataset, target)
        if dataset == "credits":
            api.upload("RETAIL", "credits", data.credits(7))

    monkeypatch.setattr(BankClient, "download", slow)
    run = api.sync()
    assert run["status"] == "FAILED" and "changed during the download" in run["message"]
    assert len(api.loans()) == 5


def test_cut_download_is_detected(api, monkeypatch):
    api.load(5)
    api.upload("RETAIL", "credits", data.credits(500))
    api.upload("RETAIL", "payments", data.payments(500))
    download = BankClient.download

    def cut(self, loan_type, dataset, target):
        download(self, loan_type, dataset, target)
        target.write_bytes(target.read_bytes()[:-200])

    monkeypatch.setattr(BankClient, "download", cut)
    assert api.sync()["status"] == "FAILED"
    assert len(api.loans()) == 5


def test_two_requests_make_one_waiting_run(api):
    first = api.post("sync", {"loan_type": "RETAIL"})
    second = api.post("sync", {"loan_type": "RETAIL"})
    assert (first.status_code, second.status_code) == (202, 200)
    assert first.json()["id"] == second.json()["id"]


def test_second_worker_does_not_run_the_same_sync(api):
    api.post("sync", {"loan_type": "RETAIL"})
    with connections["owner"].cursor() as other:
        other.execute("SELECT pg_advisory_lock(hashtextextended('sync:BANK001:RETAIL', 0))")
        assert sync.run_next("BANK001", "RETAIL") is None
        other.execute("SELECT pg_advisory_unlock_all()")
    assert sync.run_next("BANK001", "RETAIL") is not None


def test_run_of_a_dead_worker_is_closed(api):
    with tenant_scope("BANK001"):
        dead = SyncRun.objects.create(tenant_id="BANK001", loan_type="RETAIL", status="RUNNING")
    sync.run_next("BANK001", "RETAIL")
    assert api.get(f"sync/{dead.id}").json()["status"] == "FAILED"


def test_poller_waits_for_a_stable_version_and_syncs_once(api):
    poller = Poller()
    assert not poller.check("BANK001", "RETAIL")  # no data
    api.upload("RETAIL", "credits", data.credits(5))
    assert not poller.check("BANK001", "RETAIL")  # one file only
    api.upload("RETAIL", "payments", data.payments(5))
    assert not poller.check("BANK001", "RETAIL")  # first time with this version
    assert poller.check("BANK001", "RETAIL")
    assert not poller.check("BANK001", "RETAIL")  # waiting already
    assert sync.run_next("BANK001", "RETAIL").status == "SUCCEEDED"
    assert not poller.check("BANK001", "RETAIL")  # nothing new
    api.upload("RETAIL", "credits", data.credits(5, days_past_due="9"), update=True)
    poller.check("BANK001", "RETAIL")
    assert poller.check("BANK001", "RETAIL")


def test_poller_does_not_repeat_a_rejected_version(api):
    api.load(5, credit={"days_past_due": "x"})
    poller = Poller()
    poller.check("BANK001", "RETAIL")
    assert not poller.check("BANK001", "RETAIL")


def test_poller_loads_again_when_the_warehouse_is_empty(api):
    """A migration can empty the warehouse. The bank version is the same, but the data is not there."""
    api.load(5)
    with connections["owner"].cursor() as cur:
        cur.execute("TRUNCATE warehouse.credit, warehouse.payment, adapter_datasetprofile")
    poller = Poller()
    poller.check("BANK001", "RETAIL")
    assert poller.check("BANK001", "RETAIL")
    assert sync.run_next("BANK001", "RETAIL").status == "SUCCEEDED"


def test_poller_repeats_a_technical_error_later(api):
    api.load(5)
    with tenant_scope("BANK001"):
        run = SyncRun.objects.create(
            tenant_id="BANK001", loan_type="RETAIL", status="FAILED", finished_at=timezone.now()
        )
    poller = Poller()
    poller.check("BANK001", "RETAIL")
    assert not poller.check("BANK001", "RETAIL")
    with tenant_scope("BANK001"):
        SyncRun.objects.filter(id=run.id).update(finished_at=timezone.now() - timedelta(minutes=6))
    assert poller.check("BANK001", "RETAIL")


def test_profile_is_equal_to_postgresql(api):
    csv = data.credits(50).decode().splitlines()
    lines = [csv[0]] + [r.replace(";1000;", f";{1000 + i * i * 7};") for i, r in enumerate(csv[1:])]
    api.upload("RETAIL", "credits", "\n".join(lines).encode())
    api.upload("RETAIL", "payments", data.payments(50))
    assert api.sync()["status"] == "SUCCEEDED"
    fields = {f["field"]: f for f in api.get("profiling", loan_type="RETAIL").json()["credits"]}
    with tenant_scope("BANK001") as cur:
        cur.execute(
            """SELECT min(original_loan_amount), max(original_loan_amount), avg(original_loan_amount),
                      stddev(original_loan_amount), count(DISTINCT customer_id) FROM warehouse.credit"""
        )
        *numbers, customers = cur.fetchone()
    mine = fields["original_loan_amount"]
    assert [mine[k] for k in ("min", "max", "avg", "stddev")] == pytest.approx([float(n) for n in numbers])
    assert fields["customer_id"]["unique"] == customers == 7
    assert fields["external_rating"]["null_ratio"] == 1.0
    assert fields["insurance_included"]["most_frequent"] == "false"


def test_pages_have_no_gap_and_no_repeat(api):
    api.load(25)
    seen, after = [], ""
    while after is not None:
        r = api.get("data", loan_type="RETAIL", dataset="payments", limit=7, after=after).json()
        seen += [(i["loan_account_number"], i["installment_number"]) for i in r["items"]]
        after = r["next_after"]
    assert len(seen) == len(set(seen)) == 50 == r["total"]


@pytest.mark.parametrize(
    "query",
    [
        {"loan_type": "CAR"},
        {},
        {"loan_type": "RETAIL", "limit": "0"},
        {"loan_type": "RETAIL", "limit": "abc"},
        {"loan_type": "RETAIL", "dataset": "users"},
        {"loan_type": "RETAIL", "after": "'; DROP TABLE x"},
        {"loan_type": "RETAIL", "after": json.dumps([1])},
        {"loan_type": "RETAIL", "after": json.dumps(["a\0b"])},
    ],
)
def test_wrong_parameters_give_400(api, query):
    assert api.get("data", **query).status_code == 400


def test_summary_adds_up(api):
    api.load(10, credit={"days_past_due": "45"})
    s = api.get("summary", loan_type="RETAIL").json()
    assert s["totals"]["loans"] == 10 and float(s["totals"]["balance"]) == 5000
    assert {b["label"]: b["loans"] for b in s["delinquency"]} == {"0": 0, "1-30": 0, "31-60": 10, "61-90": 0, "90+": 0}
    assert [(m["month"], float(m["principal"])) for m in s["cash_flow"]] == [("2025-03", 5000.0)]


# ---------- bank service ----------


def bank(method, path, key="change-me-key-1", **kwargs):
    return httpx.request(
        method, settings.BANK_URL + path, headers={"X-API-Key": key} | kwargs.pop("headers", {}), **kwargs
    )


def test_bank_key_opens_one_bank_only():
    assert bank("GET", "/banks/BANK001/RETAIL").status_code == 200
    assert bank("GET", "/banks/BANK002/RETAIL").status_code == 401
    assert bank("GET", "/banks/BANK001/RETAIL", key="").status_code == 401


def test_bank_returns_valid_json(api):
    api.upload("RETAIL", "credits", data.credits(3, customer_id='a"b\\c ğ'))
    rows = bank("GET", "/banks/BANK001/RETAIL/credits").json()
    assert len(rows) == 3 and rows[0]["customer_id"] == 'a"b\\c ğ'


def test_bank_update_changes_and_adds_rows(api):
    api.upload("RETAIL", "credits", data.credits(5))
    delta = b"loan_account_number;days_past_due\nL00001;12\nL00009;3\n"
    assert api.upload("RETAIL", "credits", delta, update=True)["rows"] == 6
    rows = {r["loan_account_number"]: r for r in bank("GET", "/banks/BANK001/RETAIL/credits").json()}
    assert rows["L00001"]["days_past_due"] == "12" and rows["L00001"]["original_loan_amount"] == "1000"
    assert rows["L00000"]["days_past_due"] == "0" and rows["L00009"]["days_past_due"] == "3"


def test_bank_refuses_a_file_without_the_key_column():
    assert bank("PUT", "/banks/BANK001/RETAIL/credits", content=b"a;b\n1;2\n").status_code == 400


def test_row_with_too_many_values_is_an_error(api):
    broken = data.credits(2).decode().replace("DISTRICT_1", "DISTRICT;1", 1).encode()
    api.upload("RETAIL", "credits", broken)
    api.upload("RETAIL", "payments", data.payments(2))
    run = api.sync()
    assert run["status"] == "REJECTED"
    assert "INVALID_ROW" in {s["rule"] for s in run["summary"]}


def test_turkish_windows_file(api):
    api.upload(
        "RETAIL", "credits", data.credits(1, loan_status_code="Kapalı", customer_id="Şişli").decode().encode("cp1254")
    )
    api.upload("RETAIL", "payments", data.payments(1))
    assert api.sync()["status"] == "SUCCEEDED"
    assert api.loans()[0]["customer_id"] == "Şişli"

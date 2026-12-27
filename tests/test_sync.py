import json
import re
import socket
import threading
from datetime import timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from django.conf import settings
from django.db import connection, connections
from django.utils import timezone

from adapter import sync, warehouse
from adapter.bank_client import BankClient, Version
from adapter.management.commands.run_worker import Poller, run_once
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


def test_poller_waits_longer_if_only_one_file_is_new(api):
    """New credits must not be loaded with old payments while the second file is on its way."""
    api.load(5)
    now = 0.0
    poller = Poller(one_file_wait=120, clock=lambda: now)
    api.upload("RETAIL", "credits", data.credits(5, days_past_due="9"))
    results = []
    for now in (0, 10, 119, 121):  # noqa: B007 - the clock reads it
        results.append(poller.check("BANK001", "RETAIL"))
    assert results == [False, False, False, True]
    sync.run_next("BANK001", "RETAIL")
    # Both files are new: no long wait.
    api.upload("RETAIL", "credits", data.credits(6))
    api.upload("RETAIL", "payments", data.payments(6))
    assert [poller.check("BANK001", "RETAIL") for _ in range(2)] == [False, True]


@pytest.mark.parametrize(
    "answer", [{"version": "abc"}, [], {}, {"version": "a", "datasets": {"credits": {"rows": "x"}}}]
)
def test_bad_answer_of_one_bank_does_not_stop_the_others(banks, monkeypatch, answer):
    for b in banks[1:]:
        b.upload("RETAIL", "credits", data.credits(3))
        b.upload("RETAIL", "payments", data.payments(3))
    original = BankClient._json
    monkeypatch.setattr(
        BankClient, "_json", staticmethod(lambda r: answer if "/BANK001/" in str(r.url) else original(r))
    )
    poller = Poller()
    run_once(poller)
    run_once(poller)
    assert [len(b.loans()) for b in banks] == [0, 3, 3]


def test_unexpected_error_of_one_bank_does_not_stop_the_others(banks, monkeypatch):
    for b in banks[:2]:
        b.post("sync", {"loan_type": "RETAIL"})
    original = sync.run_next

    def broken(tenant_id, loan_type):
        if tenant_id == "BANK001":
            raise RuntimeError
        return original(tenant_id, loan_type)

    monkeypatch.setattr(sync, "run_next", broken)
    run_once(Poller(), poll=False)
    assert banks[1].get("sync").json()["items"][0]["status"] == "FAILED"  # it ran: the bank has no file


def test_stopped_upload_is_not_stored(api, live_server):
    """The connection closes after half of the file, exactly at the end of a line."""
    api.load(50)
    body = data.credits(100)
    half = body[: body.index(b"\n", len(body) // 2) + 1]
    host, port = live_server
    with socket.create_connection((host, port)) as s:
        s.sendall(
            f"PUT /api/upload?loan_type=RETAIL&dataset=credits HTTP/1.1\r\nHost: testserver\r\n"
            f"Authorization: {api.headers['Authorization']}\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            + half
        )
        s.shutdown(socket.SHUT_WR)
        assert b" 400 " in s.recv(1000).split(b"\r\n")[0]
    assert bank("GET", "/banks/BANK001/RETAIL").json()["datasets"]["credits"]["rows"] == 50
    assert api.sync()["status"] == "SKIPPED"


def test_upload_without_a_length_is_refused(api):
    r = api.http.generic(
        "PUT", "/api/upload?loan_type=RETAIL&dataset=credits", b"", headers=api.headers | {"Content-Length": "x"}
    )
    assert r.status_code == 411


def test_missing_payments_keep_the_old_data(api):
    api.load(10)
    api.upload("RETAIL", "payments", data.payments(5))
    run = api.sync()
    assert run["status"] == "REJECTED"
    assert [(s["rule"], s["count"]) for s in run["summary"]] == [("NO_PAYMENT_PLAN", 5)]
    assert len(api.loans(dataset="payments")) == 20


def test_file_of_the_other_loan_type_is_rejected(api):
    api.load(10, "RETAIL")
    api.upload("RETAIL", "credits", data.credits(10, "COMMERCIAL"))
    run = api.sync()
    assert run["status"] == "REJECTED"
    assert {s["rule"] for s in run["summary"] if s["severity"] == "ERROR"} == {"MISSING_COLUMN"}


def test_configured_rate_unit(api, monkeypatch):
    lines = data.credits(2).decode().replace(";50;", ";0.85;", 1).encode()
    api.upload("RETAIL", "credits", lines)
    api.upload("RETAIL", "payments", data.payments(2))
    assert "RATE_UNIT_MIXED" in {s["rule"] for s in api.sync()["summary"]}
    monkeypatch.setattr(settings, "PLAIN_RATE_IS_PERCENT", {"BANK001": True})
    assert api.sync()["status"] == "SUCCEEDED"
    assert sorted(float(x["nominal_interest_rate"]) for x in api.loans()) == [0.0085, 0.5]


def test_row_count_is_compared_with_the_bank(api, monkeypatch):
    """The download is a valid file, but it is shorter than the bank says."""
    api.load(5)
    api.upload("RETAIL", "credits", data.credits(6))
    api.upload("RETAIL", "payments", data.payments(6))
    original = BankClient.version

    def one_more(self, loan_type):
        v = original(self, loan_type)
        return Version(v.version, v.rows | {"payments": 13})

    monkeypatch.setattr(BankClient, "version", one_more)
    run = api.sync()
    assert run["status"] == "FAILED" and "payments 12 of 13 rows" in run["message"]
    assert len(api.loans()) == 5


def test_loaded_row_count_is_checked(api, monkeypatch):
    api.load(5)
    original = warehouse.replace

    def wrong_count(run, files, report):
        original(run, files, report | {"payment_rows": report["payment_rows"] + 1})

    monkeypatch.setattr(warehouse, "replace", wrong_count)
    assert api.load(6)["status"] == "FAILED"
    assert len(api.loans()) == 5


def test_force_also_works_if_a_run_is_waiting(api):
    api.load(5)
    api.post("sync", {"loan_type": "RETAIL"})
    api.post("sync", {"loan_type": "RETAIL", "force": True})
    assert sync.run_next("BANK001", "RETAIL").status == "SUCCEEDED"


def test_search_finds_one_loan(api):
    api.load(5)
    found = api.get("data", loan_type="RETAIL", loan_account_number="L00003").json()["items"]
    assert [i["loan_account_number"] for i in found] == ["L00003"]
    assert (
        len(api.get("data", loan_type="RETAIL", dataset="payments", loan_account_number="L00003").json()["items"]) == 2
    )


def test_sync_list_can_show_one_loan_type(api):
    api.load(1, "RETAIL")
    api.load(1, "COMMERCIAL", "K")
    assert [r["loan_type"] for r in api.get("sync", loan_type="RETAIL").json()["items"]] == ["RETAIL"]


@pytest.mark.parametrize("bad", ["a\0b", "a\ud800"])
def test_characters_that_postgresql_cannot_store_give_400(api, bad):
    login = api.http.post("/api/auth/token", json.dumps({"username": bad, "password": "x"}), "application/json")
    assert login.status_code == 400
    assert api.get("data", loan_type="RETAIL", after=json.dumps([bad])).status_code == 400
    if "\0" in bad:
        assert api.get("data", loan_type="RETAIL", loan_account_number=bad).status_code == 400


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
    totals = {k: float(v) for k, v in s["totals"].items()}
    assert totals == {
        "loans": 10,
        "customers": 7,
        "original": 10000,
        "balance": 5000,
        "weighted_rate": 0.5,
        "balance_30_plus": 5000,
    }
    assert [(a["label"], a["loans"], float(a["balance"])) for a in s["areas"]] == [("PROVINCE_1", 10, 5000.0)]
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


def test_bank_update_with_spaces_in_the_header(api):
    api.upload("RETAIL", "credits", data.credits(3).replace(b";customer_id;", b"; customer_id ;", 1))
    delta = b" loan_account_number; customer_id\nL00001;NEW\n"
    assert api.upload("RETAIL", "credits", delta, update=True)["rows"] == 3
    rows = bank("GET", "/banks/BANK001/RETAIL/credits").json()
    assert [r["customer_id"] for r in rows] == ["C0", "NEW", "C2"]
    assert all(r["original_loan_amount"] == "1000" for r in rows)


def test_bank_update_does_not_hide_a_damaged_row(api):
    api.upload("RETAIL", "credits", data.credits(2).replace(b"DISTRICT_1", b"DISTRICT;1", 1))
    api.upload("RETAIL", "credits", b"loan_account_number;days_past_due\nL00001;7\n", update=True)
    rows = bank("GET", "/banks/BANK001/RETAIL/credits").json()
    assert "_extra" in rows[0] and rows[1]["days_past_due"] == "7"
    wrong = bank("PATCH", "/banks/BANK001/RETAIL/credits", content=b"loan_account_number;days_past_due\nL00001;7;8\n")
    assert wrong.status_code == 400


def test_bank_refuses_a_large_file(monkeypatch):
    monkeypatch.setattr("external_bank.app.MAX_UPLOAD", 100)
    assert bank("PUT", "/banks/BANK001/RETAIL/credits", content=data.credits(5)).status_code == 413


def test_bank_refuses_damaged_utf8():
    body = data.credits(2, customer_id="Işık").replace("ş".encode(), b"\xff", 1)
    assert bank("PUT", "/banks/BANK001/RETAIL/credits", content=body).status_code == 400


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


def test_examples_show_the_rows_of_the_bank_file(api):
    api.load(2)
    run = api.load(2, credit={"outstanding_principal_balance": "1500", "first_payment_date": "20250202"})
    assert run["status"] == "SUCCEEDED"
    balance = next(e for e in run["examples"] if e["rule"] == "BALANCE_ABOVE_ORIGINAL")
    assert [(r["dataset"], r["line"]) for r in balance["rows"]] == [("credits", 2)]
    assert balance["rows"][0]["values"]["original_loan_amount"] == "1000"
    first = next(e for e in run["examples"] if e["rule"] == "FIRST_PAYMENT_NOT_IN_PLAN")
    assert [r["dataset"] for r in first["rows"]] == ["credits", "payments", "payments"]
    assert "examples" not in api.get("sync").json()["items"][0]  # the list stays small


def test_rejected_file_has_examples(api):
    run = api.load(2, credit={"loan_start_date": "20251345"})
    assert run["status"] == "REJECTED"
    assert run["examples"][0]["rows"][0]["values"]["loan_start_date"] == "20251345"


def test_example_has_the_line_of_the_csv(api):
    """A blank line and a line break in a value move the rows in the file."""
    lines = data.credits(3, customer_district_code="x").decode().splitlines()
    lines[1] = lines[1].replace(";x;", ';"a b";')
    lines[2] = lines[2].replace(";x;", ';"a\nb";')
    lines[3] = lines[3].replace("20250101", "20251345")
    body = "\n".join([lines[0], "", *lines[1:]])
    api.upload("RETAIL", "credits", body.encode())
    api.upload("RETAIL", "payments", data.payments(3))
    example = next(e for e in api.sync()["examples"] if e["rule"] == "INVALID_DATE")
    line = example["rows"][0]["line"]
    assert "20251345" in body.split("\n")[line - 1]


def test_every_rule_has_a_label_and_an_explanation():
    root = Path(__file__).parent.parent
    engine = (root / "adapter/rust_core/src/engine.rs").read_text().split("mod tests")[0]
    rules = set(re.findall(r'"([A-Z]+(?:_[A-Z]+)+)"', engine)) | {"ROUNDED"}
    app, explained = ((root / "api/static" / f).read_text() for f in ("app.js", "rules.js"))
    assert len(rules) > 25
    assert {r for r in rules if f"{r}: " not in app or f"{r}: {{" not in explained} == set()

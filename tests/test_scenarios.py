"""The four scenarios of the task document, through the HTTP API."""

from tests import data


def ids(rows):
    return {r["loan_account_number"] for r in rows}


def test_1_three_tenants_do_not_see_each_other(banks):
    for n, bank in enumerate(banks, 1):
        assert bank.load(n * 10, prefix=f"{bank.bank}-")["status"] == "SUCCEEDED"
    for n, bank in enumerate(banks, 1):
        found = ids(bank.loans())
        assert len(found) == n * 10
        assert all(i.startswith(f"{bank.bank}-") for i in found)


def test_2_retail_and_commercial_are_separate(api):
    assert api.load(10, "RETAIL", "R")["status"] == "SUCCEEDED"
    assert api.load(20, "COMMERCIAL", "K")["status"] == "SUCCEEDED"
    assert {i[0] for i in ids(api.loans("RETAIL"))} == {"R"} and len(api.loans("RETAIL")) == 10
    assert {i[0] for i in ids(api.loans("COMMERCIAL"))} == {"K"} and len(api.loans("COMMERCIAL")) == 20


def test_3_new_data_replaces_old_data(api):
    api.load(1000)
    assert len(api.loans()) == 1000
    api.load(2000)
    assert len(api.loans()) == 2000
    assert len(api.loans(dataset="payments")) == 4000
    api.load(500)
    assert len(api.loans()) == 500


def test_4_invalid_data_keeps_the_old_data(api):
    api.load(100)
    before = api.loans(), api.loans(dataset="payments"), api.get("profiling", loan_type="RETAIL").json()
    api.upload("RETAIL", "credits", data.credits(200, original_loan_amount="not a number"))
    run = api.sync()
    assert run["status"] == "REJECTED"
    # 200 wrong amounts. The payments of the old file still have their loans.
    assert run["error_count"] == 200
    assert run["issues"][0]["rule"] == "INVALID_NUMBER"
    assert run["issues"][0]["raw_value"] == "not a number"
    assert before == (api.loans(), api.loans(dataset="payments"), api.get("profiling", loan_type="RETAIL").json())

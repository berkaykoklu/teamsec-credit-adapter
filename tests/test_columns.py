"""Column mapping with a fake model: the model suggests, the checks decide. No test uses the network."""

import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from django.db import connection

from adapter.columns import SAFE_NAME, name_is_clear, schema_of
from adapter.llm import AnthropicClassifier, OpenAIClassifier
from adapter.sync import run_next
from tests import data


class Fake:
    name = "fake-model"

    def __init__(self, pairs=None, error=None):
        self.pairs, self.error, self.asked = pairs or {}, error, []

    def classify(self, value):
        return "UNKNOWN"

    def match_columns(self, source, target):
        self.asked.append((source, target))
        if self.error:
            raise self.error
        return self.pairs


def load(api, names, model, loan_type="RETAIL", dataset="credits", **change):
    """Loads 3 loans. `names` has the new name of each column in the file of the bank."""
    files = {
        "credits": data.credits(3, loan_type, **(change if dataset == "credits" else {})),
        "payments": data.payments(3, **(change if dataset == "payments" else {})),
    }
    header, rows = files[dataset].decode().split("\r\n", 1)
    header = ";".join(names.get(c, c) for c in header.split(";"))
    files[dataset] = f"{header}\r\n{rows}".encode()
    for name, body in files.items():
        api.upload(loan_type, name, body)
    return api.sync(loan_type, model)


def mappings(api):
    return {m["source"]: m for m in api.get("column-mappings").json()["items"]}


def decide(api, source, accept, **more):
    return api.post(f"column-mappings/{mappings(api)[source]['id']}", {"accept": accept} | more)


RIGHT = [
    ("credits", "kalan_taksit", "outstanding_installment_count"),
    ("credits", "Ödenen Taksit Sayısı", "paid_installment_count"),
    ("credits", "toplam_taksit", "total_installment_count"),
    ("credits", "VADE_TARİHİ", "final_maturity_date"),
    ("credits", "krediBaslangicTarihi", "loan_start_date"),
    ("credits", "kalan_anapara", "outstanding_principal_balance"),
    ("credits", "faiz_orani", "nominal_interest_rate"),
    ("credits", "kkdf_tutari", "kkdf_amount"),
    ("payments", "planlanan_odeme_tarihi", "scheduled_payment_date"),
    ("payments", "taksit_durumu", "installment_status"),
]


@pytest.mark.parametrize(("dataset", "source", "target"), RIGHT)
def test_right_mapping_is_accepted(api, dataset, source, target):
    run = load(api, {target: source}, Fake({source: target}), dataset=dataset)
    assert (run["status"], run["warning_count"]) == ("SUCCEEDED", 0), run["message"]
    assert mappings(api)[source]["status"] == "ACCEPTED"
    assert api.loans(dataset=dataset)[0][target] is not None


# (dataset, name in the file, wrong or uncertain suggestion, values in the file, reason)
WRONG = [
    ("credits", "kalan_taksit", "paid_installment_count", None, "NAME_NOT_CLEAR"),
    ("credits", "odenen_taksit", "outstanding_installment_count", None, "NAME_NOT_CLEAR"),
    ("credits", "faiz_orani", "total_interest_amount", None, "NAME_NOT_CLEAR"),
    ("credits", "kkdf_orani", "bsmv_rate", None, "NAME_NOT_CLEAR"),
    ("credits", "baslangic_tarihi", "first_payment_date", None, "NAME_NOT_CLEAR"),
    ("credits", "taksit_sayisi", "total_installment_count", None, "NAME_NOT_CLEAR"),  # total, open or paid?
    ("payments", "anapara_bakiyesi", "principal_component", None, "NAME_NOT_CLEAR"),  # a balance, not a part
    # The name is right, but the values are not.
    ("credits", "vade_tarihi", "final_maturity_date", "98940", "INVALID_DATE"),
    ("credits", "kalan_taksit", "outstanding_installment_count", "13210.55", "INVALID_NUMBER"),
    ("credits", "kredi_durumu", "loan_status_code", "Ahmet", "UNKNOWN_CATEGORY"),
]


@pytest.mark.parametrize(("dataset", "source", "target", "value", "reason"), WRONG)
def test_wrong_mapping_waits_for_the_user(api, dataset, source, target, value, reason):
    api.load(1)
    change = {target: value} if value else {}
    run = load(api, {target: source}, Fake({source: target}), dataset=dataset, **change)
    assert run["status"] == "REJECTED"
    assert "MISSING_COLUMN" in [s["rule"] for s in run["summary"]]
    assert "1 column names wait for your approval" in run["message"]
    m = mappings(api)[source]
    assert (m["status"], m["target"]) == ("PENDING", target)
    assert reason in m["reasons"]
    assert len(api.loans()) == 1  # the old data stays


def test_same_structure_does_not_ask_again(api):
    model = Fake({"faiz_orani": "nominal_interest_rate"})
    names = {"nominal_interest_rate": "faiz_orani"}
    load(api, names, model)
    assert load(api, names, model, original_loan_amount="2000")["status"] == "SUCCEEDED"
    assert len(model.asked) == 1
    # A new column is a new structure.
    load(api, names | {"customer_id": "musteri_no"}, model)
    assert len(model.asked) == 2


def test_column_without_a_target_is_stored_too(api):
    model = Fake()
    for _ in range(2):
        assert load(api, {"kkdf_rate": "xyz"}, model)["status"] == "REJECTED"
        api.sync(classifier=model, force=True)
    assert len(model.asked) == 1
    assert mappings(api)["xyz"]["status"] == "REJECTED"


def test_approval_loads_the_file_without_a_new_question(api):
    model = Fake({"taksit_sayisi": "total_installment_count"})
    load(api, {"total_installment_count": "taksit_sayisi"}, model)
    assert mappings(api)["taksit_sayisi"]["samples"] == ["2"]
    assert decide(api, "taksit_sayisi", True).json()["open_decisions"] == 0
    assert run_next("BANK001", "RETAIL", model).status == "SUCCEEDED"  # the decision started this sync
    assert api.loans()[0]["total_installment_count"] == 2
    assert mappings(api)["taksit_sayisi"]["decided_by"] == "bank001"
    assert len(model.asked) == 1


def test_refused_mapping_is_not_used(api):
    model = Fake({"kalan_taksit": "paid_installment_count"})
    load(api, {"paid_installment_count": "kalan_taksit"}, model)
    decide(api, "kalan_taksit", False)
    assert run_next("BANK001", "RETAIL", model).status == "REJECTED"
    assert api.loans() == []


def test_user_corrects_a_wrong_suggestion(api):
    model = Fake({"kalan_taksit": "paid_installment_count"})
    load(api, {"outstanding_installment_count": "kalan_taksit"}, model)
    assert decide(api, "kalan_taksit", True, target="tenant_id").status_code == 400
    assert decide(api, "kalan_taksit", True, target="outstanding_installment_count").status_code == 200
    assert run_next("BANK001", "RETAIL", model).status == "SUCCEEDED"


def test_user_gives_a_target_when_the_model_found_none(api):
    load(api, {"kkdf_rate": "xyz"}, Fake())
    assert decide(api, "xyz", True).status_code == 400
    assert decide(api, "xyz", True, target="kkdf_rate").status_code == 200
    assert run_next("BANK001", "RETAIL", None).status == "SUCCEEDED"


def test_user_can_refuse_an_accepted_mapping(api):
    load(api, {"kkdf_rate": "kkdf_orani"}, Fake({"kkdf_orani": "kkdf_rate"}))
    assert decide(api, "kkdf_orani", False).status_code == 200
    assert run_next("BANK001", "RETAIL", None).status == "REJECTED"


def test_target_that_is_in_the_file_already_is_not_used(api):
    load(api, {"kkdf_rate": "xyz"}, Fake())
    decide(api, "xyz", True, target="bsmv_rate")
    run = run_next("BANK001", "RETAIL", None)
    assert (run.status, run.column_names) == ("REJECTED", {})


def test_two_decisions_at_the_same_time_start_the_sync(api):
    names = {"kkdf_rate": "xyz", "bsmv_rate": "abc"}
    load(api, names, Fake({"xyz": "kkdf_rate", "abc": "bsmv_rate"}))

    def accept(source):
        try:
            return decide(api, source, True)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(accept, ["xyz", "abc"]))
    assert sorted(a.json()["open_decisions"] for a in answers) == [0, 1]
    assert run_next("BANK001", "RETAIL", None).status == "SUCCEEDED"


def test_the_name_in_the_file_is_kept(api):
    names = {"nominal_interest_rate": "faiz_orani"}
    run = load(api, names, Fake({"faiz_orani": "nominal_interest_rate"}))
    assert run["column_names"] == {"credits": names}
    page = api.get("data", loan_type="RETAIL").json()
    assert page["column_names"] == names
    assert "nominal_interest_rate" in page["items"][0]["bank_row"]


def test_balance_is_not_an_installment_part():
    schema = schema_of("RETAIL", "payments")
    for part in ("principal", "interest", "kkdf", "bsmv"):
        assert not name_is_clear(f"{part}_bakiyesi", f"{part}_component", schema)
        assert name_is_clear(f"kalan_{part}_bakiyesi", f"remaining_{part}", schema)


def test_two_columns_cannot_have_the_same_target(api):
    names = {"kkdf_rate": "kkdf_orani", "bsmv_rate": "KKDF orani"}
    load(api, names, Fake({"kkdf_orani": "kkdf_rate", "KKDF orani": "kkdf_rate"}))
    assert {tuple(m["reasons"]) for m in mappings(api).values()} == {("TARGET_NOT_UNIQUE",)}
    assert decide(api, "kkdf_orani", True).status_code == 200
    assert decide(api, "KKDF orani", True).status_code == 409


def test_answer_outside_the_lists_is_not_used(api):
    load(api, {"kkdf_rate": "kkdf_orani"}, Fake({"kkdf_orani": "tenant_id", "customer_id": "kkdf_rate"}))
    assert [(m["source"], m["target"]) for m in mappings(api).values()] == [("kkdf_orani", "")]


def test_model_outage_is_not_stored(api):
    names = {"kkdf_rate": "kkdf_orani"}
    run = load(api, names, Fake(error=httpx.ConnectError("no network")))
    assert (run["status"], run["retryable"]) == ("REJECTED", True)
    assert mappings(api) == {}
    assert api.sync(classifier=Fake({"kkdf_orani": "kkdf_rate"}))["status"] == "SUCCEEDED"


def test_another_bank_cannot_decide(banks):
    load(banks[0], {"kkdf_rate": "xyz"}, Fake({"xyz": "kkdf_rate"}))
    mapping_id = mappings(banks[0])["xyz"]["id"]
    assert banks[1].post(f"column-mappings/{mapping_id}", {"accept": True}).status_code == 404
    assert banks[0].post(f"column-mappings/{mapping_id}", {"accept": "yes"}).status_code == 400
    assert mappings(banks[0])["xyz"]["status"] == "PENDING"


def test_value_that_looks_like_a_key_is_not_changed(api):
    text = 'a,"faiz_orani":b'
    model = Fake({"faiz_orani": "nominal_interest_rate"})
    load(api, {"nominal_interest_rate": "faiz_orani"}, model, customer_district_code=text)
    assert api.loans()[0]["customer_district_code"] == text


@pytest.mark.parametrize("name", ["12345678901", "Ahmet 5551234567", "a" * 61, "x\ny", 'a","b'])
def test_customer_data_in_the_header_is_not_sent(name):
    assert not SAFE_NAME.fullmatch(name)


@pytest.mark.parametrize("provider", [AnthropicClassifier, OpenAIClassifier])
def test_request_contains_only_column_names(provider):
    answer = {"matches": [{"source": "faiz_orani", "target": "nominal_interest_rate"}]}
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        text = {"type": "output_text", "text": json.dumps(answer)}
        content = [{"type": "tool_use", "input": answer}]
        return httpx.Response(200, json={"content": content, "output": [{"type": "message", "content": [text]}]})

    c = provider("key", "model")
    c._http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://example.invalid")
    assert c.match_columns(["faiz_orani"], ["nominal_interest_rate"]) == {"faiz_orani": "nominal_interest_rate"}
    user = (sent[0].get("messages") or sent[0]["input"][1:])[0]["content"]
    assert json.loads(user) == {"source": ["faiz_orani"], "target": ["nominal_interest_rate"]}

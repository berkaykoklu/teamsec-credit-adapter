"""Tenant isolation, checked in the API and directly in the database."""

import time

import jwt
import psycopg
import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection, transaction

from adapter.models import SyncRun
from adapter.tenancy import TenantScopeError, tenant_scope
from api.views import TokenView
from tests import data

TABLES = [
    "warehouse.credit",
    "warehouse.payment",
    "adapter_syncrun",
    "adapter_datasetprofile",
    "adapter_syncissue",
    "adapter_categorymapping",
    "adapter_columnmapping",
]


class Closed:
    name = "fake"

    def classify(self, value):
        return "CLOSED"

    def match_columns(self, source, target):
        return {"faiz_orani": "nominal_interest_rate"}


@pytest.fixture
def two(banks):
    for b in banks[:2]:
        # A mapping and a correction, so that every tenant table has rows of both banks.
        change = {"loan_status_code": "KPL", "total_installment_count": "9"}
        credits = data.credits(5, prefix=b.bank, **change).replace(b"nominal_interest_rate", b"faiz_orani")
        b.upload("RETAIL", "credits", credits)
        b.upload("RETAIL", "payments", data.payments(5, b.bank))
        assert b.sync(classifier=Closed())["status"] == "SUCCEEDED"
    return banks[:2]


@pytest.mark.parametrize("path", ["data", "profiling", "summary", "sync", "category-mappings", "column-mappings"])
def test_other_tenant_in_the_query_gives_403(two, path):
    r = two[0].get(path, tenant_id="BANK002", loan_type="RETAIL")
    assert r.status_code == 403
    assert "BANK002" not in r.content.decode()


def test_other_tenant_in_the_body_gives_403(two):
    assert two[0].post("sync", {"tenant_id": "BANK002", "loan_type": "RETAIL"}).status_code == 403


def test_tenant_parameter_is_optional_and_comes_from_the_token(two):
    rows = two[0].get("data", loan_type="RETAIL").json()
    assert rows["tenant_id"] == "BANK001"
    assert all(i["loan_account_number"].startswith("BANK001") for i in rows["items"])


def test_run_of_other_tenant_is_not_found(two):
    run = two[1].get("sync").json()["items"][0]["id"]
    assert two[1].get(f"sync/{run}").status_code == 200
    assert two[0].get(f"sync/{run}").status_code == 404


@pytest.mark.parametrize("table", TABLES)
def test_a_query_without_a_filter_shows_only_one_tenant(two, table):
    """The code forgets the WHERE. The database still hides the other bank."""
    with tenant_scope("BANK001") as cur:
        cur.execute(f"SELECT DISTINCT tenant_id FROM {table}")
        assert cur.fetchall() == [("BANK001",)]


@pytest.mark.parametrize("table", TABLES)
def test_without_a_scope_no_row_is_visible(two, table):
    with connection.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {table}")
        assert cur.fetchone() == (0,)


def test_writing_for_another_tenant_is_refused(two):
    with pytest.raises(Exception, match="row-level security"), tenant_scope("BANK001"):
        SyncRun.objects.create(tenant_id="BANK002", loan_type="RETAIL")
    with tenant_scope("BANK001") as cur:
        cur.execute("DELETE FROM warehouse.credit")
    assert len(two[1].loans()) == 5


def test_partition_cannot_be_read_directly(two):
    """The policy is on the parent table, so a direct read must fail."""
    with pytest.raises(Exception, match="permission denied"), transaction.atomic(), connection.cursor() as cur:
        cur.execute("SELECT * FROM warehouse.credit_bank002_retail")


def test_app_role_is_not_privileged():
    with connection.cursor() as cur:
        cur.execute("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        assert cur.fetchone() == ("teamsec_app", False, False)
        with pytest.raises(Exception, match="must be owner") as e:
            cur.execute("ALTER TABLE warehouse.credit DISABLE ROW LEVEL SECURITY")
        assert isinstance(e.value.__cause__, psycopg.errors.InsufficientPrivilege)


def test_scope_does_not_stay_on_the_connection(two):
    with tenant_scope("BANK001"):
        pass
    with connection.cursor() as cur:
        cur.execute("SELECT current_setting('app.tenant_id', true)")
        assert not cur.fetchone()[0]


def test_nested_scope_of_another_tenant_is_refused():
    with tenant_scope("BANK001"), pytest.raises(TenantScopeError), tenant_scope("BANK002"):
        pass


def token(**change):
    now = int(time.time())
    claims = {"iss": "teamsec-adapter", "sub": "1", "tenant_id": "BANK001", "exp": now + 60} | change
    return {k: v for k, v in claims.items() if v is not None}


@pytest.mark.parametrize(
    ("claims", "secret", "alg"),
    [
        (token(), "x" * 40, "HS256"),
        (token(exp=1), None, "HS256"),
        (token(exp=None), None, "HS256"),
        (token(iss="other"), None, "HS256"),
        (token(tenant_id="BANK002"), None, "HS256"),  # user 1 is in BANK001
        (token(), "", "none"),
    ],
    ids=["wrong secret", "expired", "no expiry", "wrong issuer", "changed tenant", "alg none"],
)
def test_bad_tokens_are_refused(api, claims, secret, alg):
    bad = jwt.encode(claims, settings.JWT_SECRET if secret is None else secret, alg)
    r = api.http.get("/api/data?loan_type=RETAIL", headers={"Authorization": f"Bearer {bad}"})
    assert r.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "data?loan_type=RETAIL"),
        ("get", "profiling?loan_type=RETAIL"),
        ("get", "summary?loan_type=RETAIL"),
        ("get", "sync"),
        ("post", "sync"),
        ("get", "category-mappings"),
        ("put", "upload?loan_type=RETAIL&dataset=credits"),
    ],
)
def test_every_endpoint_needs_a_token(api, method, path):
    assert getattr(api.http, method)(f"/api/{path}").status_code == 401


def test_disabled_user_loses_access_immediately(api):
    users = User.objects.using("owner").filter(username="bank001")
    users.update(is_active=False)
    try:
        assert api.get("sync").status_code == 401
    finally:
        users.update(is_active=True)
    assert api.get("sync").status_code == 200


def test_login_is_limited_also_with_a_false_proxy_header(api, monkeypatch):
    monkeypatch.setattr(TokenView.throttle_classes[0], "THROTTLE_RATES", {"login": "3/min"})
    cache.clear()
    codes = [
        api.http.post(
            "/api/auth/token",
            {"username": "x", "password": "x"},
            "application/json",
            headers={"X-Forwarded-For": f"10.0.0.{i}"},
        ).status_code
        for i in range(5)
    ]
    cache.clear()
    assert codes == [401, 401, 401, 429, 429]


def test_page_allows_only_our_own_scripts(api):
    csp = api.http.get("/").headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "script-src 'self';" in csp and "unsafe" not in csp


def test_wrong_password_and_unknown_user_give_the_same_answer(api):
    answers = [
        api.http.post("/api/auth/token", {"username": u, "password": "wrong"}, "application/json")
        for u in ("bank001", "nobody")
    ]
    assert [a.status_code for a in answers] == [401, 401]
    assert answers[0].content == answers[1].content

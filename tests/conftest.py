"""The tests use a real PostgreSQL and a real bank server on a local port.

Row-level security, COPY and transactions are the core of this project.
A mock of the database cannot prove that they work.
"""

import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from wsgiref.simple_server import make_server

for line in (Path(__file__).parent.parent / ".env.example").read_text().splitlines():
    if line and not line.startswith("#"):
        os.environ.setdefault(*line.split("=", 1))
_bank_dir = tempfile.TemporaryDirectory(prefix="bank-")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    _port = s.getsockname()[1]
os.environ |= {
    # Fixed values, so that the tests do not depend on the .env file of the developer.
    "BANK_API_KEYS": "BANK001=change-me-key-1,BANK002=change-me-key-2,BANK003=change-me-key-3",
    "BANK_RATE_UNITS": "",
    "DB_NAME": os.environ.get("TEST_DB_NAME", "teamsec_test"),
    "BANK_DATA_DIR": _bank_dir.name,
    "BANK_URL": f"http://127.0.0.1:{_port}",
    "ANTHROPIC_API_KEY": "",
    "OPENAI_API_KEY": "",
    "LOGIN_RATE": "1000/min",
    "DJANGO_ALLOWED_HOSTS": "testserver",
    "DJANGO_SETTINGS_MODULE": "config.settings",
}

import django  # noqa: E402

django.setup()

import pytest  # noqa: E402
import uvicorn  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.core.wsgi import get_wsgi_application  # noqa: E402
from django.db import connection, connections  # noqa: E402
from django.test import Client  # noqa: E402

from adapter import sync  # noqa: E402
from external_bank.app import app as bank_app  # noqa: E402
from tests import data  # noqa: E402

BANKS = ("BANK001", "BANK002", "BANK003")


@pytest.fixture(scope="session", autouse=True)
def database():
    assert connection.settings_dict["NAME"].endswith("_test")
    with connections["owner"].cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS warehouse CASCADE; DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        cur.execute("GRANT USAGE ON SCHEMA public TO teamsec_app")
    call_command("migrate", database="owner", verbosity=0)
    call_command("seed_demo", stdout=open(os.devnull, "w"))


@pytest.fixture(scope="session", autouse=True)
def bank_server():
    server = uvicorn.Server(uvicorn.Config(bank_app, port=_port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield
    server.should_exit = True
    thread.join(5)


@pytest.fixture(autouse=True)
def clean():
    with connections["owner"].cursor() as cur:
        cur.execute(
            "TRUNCATE warehouse.credit, warehouse.payment, adapter_syncrun, adapter_syncissue, "
            "adapter_datasetprofile, adapter_categorymapping, adapter_columnmapping CASCADE"
        )
    for path in sorted(Path(_bank_dir.name).rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()


@pytest.fixture(scope="session")
def live_server():
    """The WSGI application behind a real socket, to test broken connections."""
    server = make_server("127.0.0.1", 0, get_wsgi_application())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address
    server.shutdown()


class Api:
    """An API client that is signed in as one bank."""

    def __init__(self, bank: str):
        self.bank, self.http = bank, Client()
        body = {"username": bank.lower(), "password": os.environ["DEMO_PASSWORD"]}
        r = self.http.post("/api/auth/token", body, "application/json")
        assert r.status_code == 200, r.content
        self.headers = {"Authorization": f"Bearer {r.json()['token']}"}

    def get(self, path: str, **query):
        return self.http.get(f"/api/{path}", query, headers=self.headers)

    def post(self, path: str, body: dict):
        return self.http.post(f"/api/{path}", body, "application/json", headers=self.headers)

    def upload(self, loan_type: str, dataset: str, body: bytes, update: bool = False):
        send = self.http.patch if update else self.http.put
        r = send(f"/api/upload?loan_type={loan_type}&dataset={dataset}", body, "text/csv", headers=self.headers)
        assert r.status_code == 200, r.content
        return r.json()

    def load(self, n: int, loan_type: str = "RETAIL", prefix: str = "L", credit=None, payment=None, classifier=None):
        """Uploads n loans, asks for a sync, and does the work of the worker."""
        self.upload(loan_type, "credits", data.credits(n, loan_type, prefix, **(credit or {})))
        self.upload(loan_type, "payments", data.payments(n, prefix, **(payment or {})))
        return self.sync(loan_type, classifier)

    def sync(self, loan_type: str = "RETAIL", classifier=None, **body) -> dict:
        r = self.post("sync", {"tenant_id": self.bank, "loan_type": loan_type, **body})
        assert r.status_code == 202, r.content
        sync.run_next(self.bank, loan_type, classifier)
        return self.get(f"sync/{r.json()['id']}").json()

    def loans(self, loan_type: str = "RETAIL", dataset: str = "credits") -> list[dict]:
        items, after = [], ""
        while after is not None:
            r = self.get("data", tenant_id=self.bank, loan_type=loan_type, dataset=dataset, limit=1000, after=after)
            assert r.status_code == 200, r.content
            items += r.json()["items"]
            after = r.json()["next_after"]
        return items


@pytest.fixture
def banks() -> list[Api]:
    return [Api(b) for b in BANKS]


@pytest.fixture
def api(banks) -> Api:
    return banks[0]

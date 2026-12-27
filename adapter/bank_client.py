"""HTTP client for the bank web service."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import httpx
from django.conf import settings


class BankError(Exception):
    """The bank is not available or gave an unexpected answer."""


@dataclass(frozen=True)
class Version:
    version: str
    rows: dict[str, int]


class BankClient:
    def __init__(self, tenant_id: str):
        key = settings.BANK_API_KEYS.get(tenant_id)
        if not key:
            raise BankError(f"there is no bank API key for {tenant_id}")
        self._base = f"/banks/{tenant_id}"
        self._http = httpx.Client(
            base_url=settings.BANK_URL,
            headers={"X-API-Key": key},
            timeout=httpx.Timeout(120, connect=5),
            transport=httpx.HTTPTransport(retries=2),
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def version(self, loan_type: str) -> Version | None:
        """Returns None if the bank does not have both files yet."""
        body = self._json(self._send("GET", f"{self._base}/{loan_type}"))
        try:
            if body["version"] is None:
                return None
            rows = {name: int(body["datasets"][name]["rows"]) for name in ("credits", "payments")}
            return Version(str(body["version"])[:64], rows)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise BankError("the bank gave an unexpected version answer") from e

    def download(self, loan_type: str, dataset: str, target: Path) -> None:
        """Writes the compressed answer to the disk. Rust reads the gzip file directly."""
        headers = {"Accept": "application/x-ndjson", "Accept-Encoding": "gzip"}
        try:
            with self._http.stream("GET", f"{self._base}/{loan_type}/{dataset}", headers=headers) as r:
                if r.status_code != 200:
                    raise BankError(f"the bank answered {r.status_code} for {dataset}")
                with target.open("wb") as f:
                    for chunk in r.iter_raw(1 << 18):
                        f.write(chunk)
        except httpx.HTTPError as e:
            raise BankError(f"download of {dataset} failed: {type(e).__name__}") from e

    def upload(self, loan_type: str, dataset: str, body: Iterable[bytes], update: bool) -> tuple[int, dict]:
        r = self._send("PATCH" if update else "PUT", f"{self._base}/{loan_type}/{dataset}", content=body)
        return r.status_code, self._json(r)

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            r = self._http.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise BankError(f"the bank is not available: {type(e).__name__}") from e
        if r.status_code == 401 or r.status_code >= 500:
            raise BankError(f"the bank answered {r.status_code}")
        return r

    @staticmethod
    def _json(r: httpx.Response) -> dict:
        try:
            return r.json()
        except ValueError as e:
            raise BankError("the bank did not return JSON") from e

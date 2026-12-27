"""Simulated bank. It stores one CSV per (bank, loan type, dataset) and returns it as JSON.

The bank does not clean the data. All values leave this service as the text in the CSV.
"""

import csv
import hashlib
import json
import os
import re
import secrets
import threading
import zlib
from collections import defaultdict
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

DATA_DIR = Path(os.environ.get("BANK_DATA_DIR", "data/bank"))
# BANK001=key1,BANK002=key2
API_KEYS = dict(p.split("=", 1) for p in os.environ.get("BANK_API_KEYS", "").split(",") if p)
MAX_UPLOAD = int(os.environ.get("BANK_MAX_UPLOAD_MB", "300")) * 1024 * 1024
CHUNK = 256 * 1024

app = FastAPI(title="External bank (simulation)")
_locks: defaultdict[tuple[str, str], threading.Lock] = defaultdict(threading.Lock)


class LoanType(StrEnum):
    RETAIL = "RETAIL"
    COMMERCIAL = "COMMERCIAL"


class Dataset(StrEnum):
    credits = "credits"
    payments = "payments"


KEYS = {
    Dataset.credits: ("loan_account_number",),
    Dataset.payments: ("loan_account_number", "installment_number"),
}


def bank(bank_id: str, x_api_key: str = Header(default="")) -> str:
    expected = API_KEYS.get(bank_id, "")
    if not expected or not secrets.compare_digest(expected.encode(), x_api_key.encode()):
        # The same answer for an unknown bank and for a wrong key.
        raise HTTPException(401, "invalid API key")
    return bank_id


def folder(bank_id: str, loan_type: LoanType) -> Path:
    path = DATA_DIR / bank_id / loan_type.value
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_meta(base: Path) -> dict:
    try:
        return json.loads((base / "meta.json").read_text())
    except FileNotFoundError:
        return {}


def inspect(path: Path) -> dict:
    """Finds the encoding, the delimiter and the row count without loading the file."""
    for encoding in ("utf-8-sig", "cp1254"):
        if encoding == "cp1254" and has_utf8_letters(path):
            # One damaged byte must not turn a UTF-8 file into wrong letters.
            raise HTTPException(400, "the UTF-8 text is damaged")
        try:
            with path.open(encoding=encoding, newline="") as f:
                header_line = f.readline()
                delimiter = max(";,\t|", key=header_line.count)
                f.seek(0)
                reader = csv.reader(f, delimiter=delimiter)
                header = [h.strip() for h in next(reader, [])]
                rows = sum(1 for row in reader if row)
        except UnicodeDecodeError:
            continue
        except csv.Error as e:
            raise HTTPException(400, f"invalid CSV: {e}") from None
        if len(set(header)) != len(header):
            raise HTTPException(400, "the header has duplicate column names")
        return {"encoding": encoding, "delimiter": delimiter, "header": header, "rows": rows}
    raise HTTPException(400, "unknown text encoding")


def has_utf8_letters(path: Path) -> bool:
    """True if the file has Turkish letters in UTF-8 (two bytes, the first is C3, C4 or C5)."""
    with path.open("rb") as f:
        return any(re.search(rb"[\xc3-\xc5][\x80-\xbf]", line) for line in f)


def store(base: Path, dataset: Dataset, tmp: Path) -> dict:
    """Publishes `tmp` as the current file. Readers of the old file are not interrupted."""
    info = inspect(tmp)
    missing = [k for k in KEYS[dataset] if k not in info["header"]]
    if missing:
        raise HTTPException(400, f"missing columns: {', '.join(missing)}")
    with tmp.open("rb") as f:
        info["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    info["file"] = f"{dataset.value}-{info['sha256'][:16]}.csv"
    info["updated_at"] = datetime.now(UTC).isoformat()
    meta = read_meta(base)
    old = meta.get(dataset.value, {}).get("file")
    tmp.replace(base / info["file"])
    meta[dataset.value] = info
    new_meta = base / "meta.json.tmp"
    new_meta.write_text(json.dumps(meta))
    new_meta.replace(base / "meta.json")
    if old and old != info["file"]:
        (base / old).unlink(missing_ok=True)
    return {"dataset": dataset.value, "rows": info["rows"], **version_of(meta)}


def version_of(meta: dict) -> dict:
    """The version is `<credits hash>-<payments hash>`. Equal content gives an equal version."""
    parts = [meta.get(d.value) for d in Dataset]
    if not all(parts):
        return {"version": None}
    return {"version": "-".join(p["sha256"][:24] for p in parts)}


async def receive(request: Request, base: Path) -> Path:
    tmp = base / f"upload-{secrets.token_hex(8)}.tmp"
    size = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "the file is too large")
                f.write(chunk)
        if not size:
            raise HTTPException(400, "the file is empty")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


@app.put("/banks/{bank_id}/{loan_type}/{dataset}")
async def upload(loan_type: LoanType, dataset: Dataset, request: Request, bank_id: str = Depends(bank)):
    """Replaces the file. The request body is the CSV."""
    base = folder(bank_id, loan_type)
    tmp = await receive(request, base)

    def work():
        with _locks[bank_id, loan_type]:
            return store(base, dataset, tmp)

    try:
        return await run_in_threadpool(work)
    finally:
        tmp.unlink(missing_ok=True)


@app.patch("/banks/{bank_id}/{loan_type}/{dataset}")
async def update(loan_type: LoanType, dataset: Dataset, request: Request, bank_id: str = Depends(bank)):
    """Updates rows with the same key and adds new rows. The request body is a partial CSV."""
    base = folder(bank_id, loan_type)
    tmp = await receive(request, base)
    merged = tmp.with_suffix(".merged")

    def work():
        with _locks[bank_id, loan_type]:
            merge(base, dataset, tmp, merged)
            return store(base, dataset, merged)

    try:
        return await run_in_threadpool(work)
    finally:
        tmp.unlink(missing_ok=True)
        merged.unlink(missing_ok=True)


def merge(base: Path, dataset: Dataset, delta: Path, out: Path) -> None:
    current = read_meta(base).get(dataset.value)
    if not current:
        raise HTTPException(409, "there is no file to update")
    info = inspect(delta)
    unknown = set(info["header"]) - set(current["header"])
    missing = set(KEYS[dataset]) - set(info["header"])
    if unknown or missing:
        raise HTTPException(400, f"the columns do not match: {', '.join(sorted(unknown | missing))}")

    header = current["header"]
    index = {name: n for n, name in enumerate(header)}

    def rows(path, meta):
        with path.open(encoding=meta["encoding"], newline="") as f:
            reader = csv.reader(f, delimiter=meta["delimiter"])
            next(reader)
            yield from (row for row in reader if row)

    # Only the update is in memory. The current file is read row by row.
    changes = {}
    for n, row in enumerate(rows(delta, info), 1):
        if len(row) != len(info["header"]):
            raise HTTPException(400, f"row {n} has {len(row)} values, the header has {len(info['header'])}")
        change = {index[name]: value for name, value in zip(info["header"], row, strict=True)}
        changes[tuple(change[index[k]].strip() for k in KEYS[dataset])] = change

    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=current["delimiter"])
        w.writerow(header)
        for row in rows(base / current["file"], current):
            # A damaged row stays as it is. The adapter must see it and report it.
            if len(row) == len(header):
                for n, value in changes.pop(tuple(row[index[k]].strip() for k in KEYS[dataset]), {}).items():
                    row[n] = value
            w.writerow(row)
        for change in changes.values():
            w.writerow([change.get(n, "") for n in range(len(header))])


@app.get("/banks/{bank_id}/{loan_type}")
def version(loan_type: LoanType, bank_id: str = Depends(bank)):
    """A small answer for polling."""
    meta = read_meta(folder(bank_id, loan_type))
    datasets = {
        d.value: {"rows": meta[d.value]["rows"], "updated_at": meta[d.value]["updated_at"]}
        for d in Dataset
        if d.value in meta
    }
    return {"bank_id": bank_id, "loan_type": loan_type, **version_of(meta), "datasets": datasets}


@app.get("/banks/{bank_id}/{loan_type}/{dataset}")
def download(
    loan_type: LoanType,
    dataset: Dataset,
    bank_id: str = Depends(bank),
    accept: str = Header(default=""),
    accept_encoding: str = Header(default=""),
):
    """Returns a JSON array, or one JSON object per line for `Accept: application/x-ndjson`."""
    base = folder(bank_id, loan_type)
    info = read_meta(base).get(dataset.value)
    if not info:
        raise HTTPException(404, "no data")
    ndjson = "application/x-ndjson" in accept
    # Open the file before the answer starts, so a new upload cannot remove it.
    source = (base / info["file"]).open(encoding=info["encoding"], newline="")
    body = to_json(source, info, ndjson)
    headers = {}
    if re.search(r"\bgzip\b", accept_encoding):
        body = gzip_stream(body)
        headers["Content-Encoding"] = "gzip"
    media = "application/x-ndjson" if ndjson else "application/json"
    return StreamingResponse(body, media_type=media, headers=headers)


def to_json(source, info: dict, ndjson: bool):
    with source:
        reader = csv.reader(source, delimiter=info["delimiter"])
        next(reader, None)
        # Prepared keys: `{"a": %s, "b": %s}` is much faster than json.dumps(dict).
        names = [json.dumps(h) for h in info["header"]]
        encode = json.encoder.encode_basestring_ascii
        parts, size = [], 0
        first = True
        rows, end = 0, reader.line_num
        if not ndjson:
            parts.append("[")
        for row in reader:
            start, end = end + 1, reader.line_num
            if not row:
                continue
            rows += 1
            line = "{" + ",".join([f"{n}:{encode(v)}" for n, v in zip(names, row, strict=False)])
            if len(row) > len(names):
                # The row is damaged. Show it to the client, do not cut it silently.
                line += ',"_extra":' + json.dumps(row[len(names) :])
            if start != rows + 1:
                # Blank lines or line breaks in a value: the client cannot calculate the CSV line.
                line += f',"_line":{start}'
            line += "}"
            if ndjson:
                line += "\n"
            elif not first:
                line = ",\n" + line
            first = False
            parts.append(line)
            size += len(line)
            if size >= CHUNK:
                yield "".join(parts).encode()
                parts, size = [], 0
        if not ndjson:
            parts.append("]")
        yield "".join(parts).encode()


def gzip_stream(chunks):
    z = zlib.compressobj(1, zlib.DEFLATED, 31)
    for chunk in chunks:
        if out := z.compress(chunk):
            yield out
    yield z.flush()

"""Columns with other names. The model only suggests, fixed rules decide.

A suggestion is accepted without a user only if both checks pass:
- name: the words of both names have the same meaning, and no other column has that meaning
- values: the Rust engine reads the column under the new name without a problem
Every other suggestion waits for the user. The result is stored per file structure,
so the model is asked one time for each structure.
"""

import gzip
import hashlib
import json
import re
from collections import Counter
from itertools import islice
from pathlib import Path

import credit_core

from adapter import llm
from adapter.models import ColumnMapping, SyncRun
from adapter.tenancy import tenant_scope

Status = ColumnMapping.Status
KEY = "loan_account_number"
HEAD_ROWS = 50
MAX_COLUMNS = 60
# A column name is short and has no long number. This stops customer data in a file without a header.
SAFE_NAME = re.compile(r"(?!.*\d{4})[^\W\d][\w .\-/()%]{0,59}")

# ponytail: a small word list. A word that is not here sends the column to the user, never to a wrong place.
# Add a word when users approve the same name again and again.
SYNONYMS = {
    word: meaning
    for meaning, words in {
        "loan": "kredi credit",
        "first": "ilk original",
        "outstanding": "kalan remaining",
        "paid": "odenen odenmis",
        "total": "toplam",
        "installment": "taksit",
        "count": "sayisi adet adedi",
        "number": "no numarasi id",
        "principal": "anapara",
        "balance": "bakiye bakiyesi",
        "interest": "faiz faizi",
        "rate": "oran orani",
        "amount": "tutar tutari",
        "date": "tarih tarihi",
        "maturity": "vade",
        "start": "baslangic",
        "closing": "kapanis",
        "scheduled": "planlanan",
        "actual": "gerceklesen",
        "payment": "odeme",
        "status": "durum durumu",
        "type": "tip tipi",
        "code": "kod kodu",
        "customer": "musteri",
        "region": "bolge",
        "province": "il",
        "district": "ilce",
        "sector": "sektor",
        "class": "sinifi",
        "rating": "derecesi",
        "internal": "ic",
        "external": "dis",
    }.items()
    for word in words.split()
}
# These words do not separate two columns of the schema.
FILLER = {"loan", "count", "code", "nominal", "final", "component"}


def meaning(name: str) -> frozenset[str]:
    spaced = re.sub(r"(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])", " ", name)  # kalanTaksit
    words = re.split(r"[\W_]+", credit_core.category_key(spaced))
    found = frozenset(SYNONYMS.get(w, w) for w in words if w) - FILLER
    # "kalan anapara" is a balance. "anapara bakiyesi" is not the principal part of an installment.
    return found - {"balance"} if "outstanding" in found else found


def schema_of(loan_type: str, dataset: str) -> list[str]:
    """The columns that a bank sends. We calculate the `fixed_` columns."""
    names = credit_core.columns("PAYMENT" if dataset == "payments" else loan_type)
    return [c for c in names if not c.startswith("fixed_")]


def name_is_clear(source: str, target: str, schema: list[str]) -> bool:
    return [c for c in schema if meaning(c) == meaning(source)] == [target]


def _open(path: Path):
    with path.open("rb") as f:
        zipped = f.read(2) == b"\x1f\x8b"
    return gzip.open(path) if zipped else path.open("rb")


def _head(path: Path) -> list[dict]:
    rows = []
    with _open(path) as f:
        for line in islice(f, HEAD_ROWS):
            try:
                row = json.loads(line)
            except ValueError:
                continue  # the engine reports a damaged row
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _rename(path: Path, names: dict[str, str]) -> Path:
    """Changes only the keys. A quote inside a JSON text is escaped, so a value never looks like a key."""
    keys = {
        json.dumps(old, ensure_ascii=ascii_only).encode(): json.dumps(new).encode()
        for old, new in names.items()
        for ascii_only in (True, False)
    }
    pattern = re.compile(rb"([{,]\s*)(" + b"|".join(map(re.escape, keys)) + rb")(?=\s*:)")
    out = path.with_name(f"{path.name}.renamed")
    with _open(path) as src, gzip.open(out, "wb", compresslevel=1) as dst:
        for line in src:
            dst.write(pattern.sub(lambda m: m[1] + keys[m[2]], line))
    return out


def _value_problems(report: dict, dataset: str, target: str) -> list[str]:
    """Any error is a problem. A warning is a problem if more than half of the rows have it."""
    half = report["credit_rows" if dataset == "credits" else "payment_rows"] / 2
    return [
        s["rule"]
        for s in report["summary"]
        if (s["dataset"], s["field"]) == (dataset, target) and (s["severity"] == "ERROR" or s["count"] > half)
    ]


def standardize(run: SyncRun, raw: dict[str, Path], process, classifier: llm.Classifier | None) -> int:
    """Gives the columns in `raw` their standard names. Returns the number of columns that wait for the user."""
    waiting = 0
    for dataset, path in list(raw.items()):
        head = _head(path)
        names = {k for row in head for k in row} - {"_extra", "_line"}
        schema = schema_of(run.loan_type, dataset)
        unknown, missing = sorted(names - set(schema)), [c for c in schema if c not in names]
        if not unknown or not missing or KEY not in names:
            continue

        signature = hashlib.sha256(json.dumps(sorted(names)).encode()).hexdigest()
        structure = {"loan_type": run.loan_type, "dataset": dataset, "signature": signature}
        with tenant_scope(run.tenant_id):
            known = list(ColumnMapping.objects.filter(**structure))
        if not known and classifier and len(unknown) <= MAX_COLUMNS:
            safe = [c for c in unknown if SAFE_NAME.fullmatch(c)]
            found = _ask(classifier, safe, missing) if safe else {}
            uses = Counter(found.values())
            single = {s: t for s, t in found.items() if uses[t] == 1}
            report = process(raw | {dataset: _rename(path, single)}) if single else None
            for source in safe:
                target = found.get(source, "")
                reasons = []
                if target and not name_is_clear(source, target, schema):
                    reasons.append("NAME_NOT_CLEAR")
                if source in single:
                    reasons += _value_problems(report, dataset, target)
                elif target:
                    reasons.append("TARGET_NOT_UNIQUE")
                status = Status.REJECTED if not target else Status.PENDING if reasons else Status.ACCEPTED
                values = (str(r[source]).replace("\0", "")[:60] for r in head if r.get(source))
                samples = list(dict.fromkeys(values))[:3]
                known.append(
                    ColumnMapping(
                        tenant_id=run.tenant_id,
                        source=source,
                        target=target,
                        status=status,
                        reasons=reasons,
                        samples=samples,
                        model=classifier.name,
                        **structure,
                    )
                )
            with tenant_scope(run.tenant_id):
                ColumnMapping.objects.bulk_create(known)

        accepted = {m.source: m.target for m in known if m.status == Status.ACCEPTED and m.target in missing}
        if accepted:
            raw[dataset] = _rename(path, accepted)
            run.column_names[dataset] = {target: source for source, target in accepted.items()}
        waiting += sum(m.status == Status.PENDING for m in known)
    return waiting


def _ask(classifier: llm.Classifier, unknown: list[str], missing: list[str]) -> dict[str, str]:
    """The model can give any text, so only names from the two lists are used."""
    try:
        pairs = classifier.match_columns(unknown, missing)
    except Exception as e:  # any provider error has the same result: no mapping, and nothing is stored
        llm.log.warning("LLM column mapping is not available: %s", type(e).__name__)
        raise llm.ModelNotAvailable from e
    return {s: t for s, t in pairs.items() if s in unknown and t in missing}

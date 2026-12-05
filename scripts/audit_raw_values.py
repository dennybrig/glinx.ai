#!/usr/bin/env python3
"""EDD-013/014 security audit: do raw sensitive values leak into the
database bytes, WAL/journal, or any report artefact?

Method:
  1. Extract synthetic sensitive values from the synthetic corpus using
     the detector's OWN patterns (eddie.sensitive.PATTERNS) - these are
     the originals that must never appear unprotected.
  2. POSITIVE CONTROLS prove the audit can find such strings when they
     ARE present: (a) in the corpus files themselves, (b) in a
     deliberately-raw control SQLite DB whose rows are then deleted
     (simulating the legacy situation where deleted rows persist in
     pages).
  3. Audit targets: every byte of the target DB files (plus any WAL /
     journal), and every report artefact.
  4. Output: aggregate counts only. Raw values are NEVER printed.

Exit codes: 0 = PASS, 2 = FINDINGS (raw values present), 1 = audit
control failure (result not trustworthy).

Usage:
  .venv/bin/python scripts/audit_raw_values.py --db PATH [--db PATH...]
      [--corpus synthetic] [--reports PATH ...]
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eddie.sensitive import PATTERNS  # noqa: E402

# identity values that must exist ONLY as keyed pseudonyms
PSEUDO_KINDS = ("email", "curp_mx", "rfc_mx", "ssn_us")


def extract_corpus_values(corpus: Path) -> dict[str, set[str]]:
    vals: dict[str, set[str]] = {k: set() for k in PSEUDO_KINDS}
    vals["credit_card_digits"] = set()
    vals["other"] = {"S3cretSintetica", "prueba.eddie@example.invalid",
                     "juan.prueba@example.invalid"}
    for f in corpus.rglob("*"):
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="latin-1", errors="replace")
        except OSError:
            continue
        for k in PSEUDO_KINDS:
            for m in PATTERNS[k].findall(text):
                v = m if isinstance(m, str) else m[0]
                if len(v) <= 64:
                    vals[k].add(v.upper() if k != "email" else v.lower())
        for m in PATTERNS["credit_card"].findall(text):
            digits = re.sub(r"[ -]", "", m if isinstance(m, str) else m[0])
            if 15 <= len(digits) <= 16:
                vals["credit_card_digits"].add(digits)
    return {k: v for k, v in vals.items() if v}


def scan_text(text: str, targets: dict[str, set[str]],
              flat_digits: str | None = None) -> dict[str, int]:
    hits: dict[str, int] = {}
    for kind, values in targets.items():
        if kind == "credit_card_digits":
            hay = flat_digits if flat_digits is not None else \
                re.sub(r"\D", "", text)
            found = sum(1 for v in values if v in hay)
        else:
            found = sum(1 for v in values if v in text)
        if found:
            hits[kind] = found
    return hits


def audit_blob(blob: bytes, targets: dict[str, set[str]]) -> dict[str, int]:
    text = blob.decode("latin-1", errors="replace")
    flat = re.sub(r"\D", "", text)
    return scan_text(text, targets, flat_digits=flat)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", action="append", required=True)
    ap.add_argument("--corpus", default="synthetic")
    ap.add_argument("--reports", action="append", default=[])
    args = ap.parse_args()

    targets = extract_corpus_values(ROOT / args.corpus)
    print("audit corpus values extracted (aggregate): "
          + ", ".join(f"{k}={len(v)}" for k, v in sorted(targets.items())))
    if not any(k in targets for k in PSEUDO_KINDS):
        print("VERDICT: FAIL (no corpus values extracted)")
        return 1

    # ---- positive controls ----
    ctl_corpus = {}
    for f in (ROOT / args.corpus).rglob("*"):
        if f.is_file():
            try:
                for k, v in audit_blob(f.read_bytes(), targets).items():
                    ctl_corpus[k] = ctl_corpus.get(k, 0) + v
            except OSError:
                pass
    tmp = Path(tempfile.mkstemp(suffix=".db")[1])
    con = sqlite3.connect(tmp)
    con.execute("CREATE TABLE t(v TEXT)")
    allvals = [v for vs in targets.values() for v in vs][:400]
    con.executemany("INSERT INTO t VALUES(?)", [(v,) for v in allvals])
    con.commit()
    # delete ~half the rows but keep the table non-empty (a full-table
    # DELETE truncates pages; a partial DELETE leaves freed bytes that
    # still contain the deleted values - the legacy-DB situation)
    con.execute("DELETE FROM t WHERE rowid % 2 = 0")
    con.commit()
    con.close()
    ctl_db = audit_blob(tmp.read_bytes(), targets)
    tmp.unlink(missing_ok=True)
    print(f"POSITIVE CONTROL corpus files: {ctl_corpus} (must be non-empty)")
    print(f"POSITIVE CONTROL deleted-rows DB: {ctl_db} (must be non-empty: "
          f"deleted rows DO persist in pages)")
    if not ctl_corpus or not ctl_db:
        print("VERDICT: FAIL (positive controls failed - audit not "
              "trustworthy)")
        return 1

    verdict = "PASS"
    # ---- audit DB files (all bytes) + WAL/journal ----
    for dbp in args.db:
        p = Path(dbp)
        if not p.exists():
            print(f"AUDIT {p.name}: MISSING")
            verdict = "FINDINGS"
            continue
        hits = dict(audit_blob(p.read_bytes(), targets))
        extra = ""
        for suf in ("-wal", "-journal", "-shm"):
            q = Path(str(p) + suf)
            if q.exists():
                for k, v in audit_blob(q.read_bytes(), targets).items():
                    hits[k] = hits.get(k, 0) + v
                extra += f" [+{suf.lstrip('-')}]"
        print(f"AUDIT {p.name}{extra}: raw-value hits={hits or '{}'}")
        if hits:
            verdict = "FINDINGS"

    # ---- audit report artefacts ----
    for rep in args.reports:
        rp = Path(rep)
        files = [rp] if rp.is_file() else sorted(rp.rglob("*"))
        n_files, agg = 0, {}
        for f in files:
            if not f.is_file():
                continue
            n_files += 1
            try:
                for k, v in audit_blob(f.read_bytes(), targets).items():
                    agg[k] = agg.get(k, 0) + v
            except OSError:
                pass
        print(f"AUDIT reports[{rp.name}]: files={n_files} hits={agg or '{}'}")
        if agg:
            verdict = "FINDINGS"

    print(f"VERDICT: {verdict}")
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    sys.exit(main())

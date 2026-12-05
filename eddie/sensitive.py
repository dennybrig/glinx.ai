"""Sensitive-information detection on sampled content (masked output only).

Scans a bounded window of each file for pattern hits (emails, Mexican
RFC/CURP, phones, card numbers with Luhn check, credential assignments).
Only TYPES, COUNTS and MASKED examples are persisted - never raw values.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .config import ScanOptions
from .db import DataStore
from .util import mask

PATTERNS: dict[str, re.Pattern] = {
    "email": re.compile(r"[A-Za-z0-9._%+-]{3,}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "phone_mx": re.compile(r"(?:(?:\+?52)[\s.-]?)?(?:1[\s.-]?)?\(?(\d{2,3})\)?[\s.-]?(\d{3,4})[\s.-]?\d{4}(?!\d)"),
    "rfc_mx": re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b"),
    "curp_mx": re.compile(r"\b[A-Z]{4}\d{6}[HM][A-Z]{5}[A-Z0-9]\d\b"),
    "credit_card": re.compile(r"\b(?:\d[ -]?){13,18}\d\b"),
    "ssn_us": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "secret_assignment": re.compile(
        r"(?i)\b(?:password|passwd|contrase[nñ]a|clave|secret|api[_-]?key|token)"
        r"\s*[:=]\s*[^\s,;\"']{4,40}"),
}

WINDOW_CAP = 512 * 1024  # bytes sampled per file
MAX_FILES = 100_000


def _luhn_ok(num: str) -> bool:
    digits = re.sub(r"\D", "", num)
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def scan_text(text: str) -> dict:
    out: dict[str, dict] = {}
    for name, rx in PATTERNS.items():
        hits = rx.findall(text)
        if not hits:
            continue
        samples = []
        for h in hits[:3]:
            s = h if isinstance(h, str) else "".join(x for x in h if x)
            samples.append(mask(str(s)))
        if name == "credit_card":
            valid = [h for h in hits if _luhn_ok(h if isinstance(h, str) else "")]
            if not valid:
                continue
            samples = [mask(v) for v in valid[:3]]
            hits = valid
        out[name] = {"count": len(hits), "examples_masked": samples}
    return out


def sensitive_scan(store: DataStore, scan_id: int, opt: ScanOptions,
                   progress=None) -> dict:
    progress = progress or (lambda m: print(m, file=sys.stderr))
    scan = store.get_scan(scan_id)
    if scan is None:
        raise ValueError(f"unknown scan {scan_id}")
    root = Path(scan["source_root"])
    n_files = n_flagged = 0
    totals: dict[str, int] = {}
    for frow in store.files_for_scan(scan_id, status="ok"):
        if frow["kind"] != "file":
            continue
        p = root / frow["rel_path"]
        try:
            if not p.is_file():
                continue
            with open(p, "rb") as f:
                raw = f.read(WINDOW_CAP)
        except OSError:
            continue
        from .util import decode_bytes
        text, _ = decode_bytes(raw)
        if not text.strip():
            continue
        hits = scan_text(text)
        n_files += 1
        if hits:
            store.add_sensitive(int(frow["id"]), hits)
            n_flagged += 1
            for k, v in hits.items():
                totals[k] = totals.get(k, 0) + v["count"]
        if n_files >= MAX_FILES:
            progress("[eddie] sensitive scan reached file cap; stopping")
            break
    store.conn.commit()
    progress(f"[eddie] sensitive scan: {n_flagged}/{n_files} files with hits "
             f"(masked storage only)")
    return {"files_scanned": n_files, "files_flagged": n_flagged,
            "totals_by_type": totals}

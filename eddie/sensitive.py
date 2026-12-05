"""Unified sensitive-information detection AND protection (EDD-013/014/015).

ONE policy table drives both detection and protection:

    type            protection
    ------------    -----------------------------------------
    email           keyed pseudonym (EDD-014, identity.py)
    phone_mx        keyed pseudonym
    rfc_mx          keyed pseudonym
    curp_mx         keyed pseudonym
    ssn_us          keyed pseudonym
    credit_card     FULL REDACTION (never retained, even as key)
    password        FULL REDACTION
    api_key         FULL REDACTION
    auth_token      FULL REDACTION
    secret_assign.  FULL REDACTION (value part)

Protection is applied at every boundary BEFORE data can reach persistent
storage, reports, logs, exception messages, entity records or agent
output: `scrub_text` / `scrub_payload` (recursive: dict keys, values,
nested containers, numeric identifiers with field context) and
`protect_identity` for entity values.

Limitations (deliberate, documented - NOT an exhaustive DLP):
  * pattern-based: formats outside PATTERNS (IBAN, SSN without dashes,
    foreign IDs, encrypted payloads, values split across columns or
    encodings, image content) are NOT detected -> false negatives;
  * context-free high-entropy detection (unlabeled secrets) is limited
    to well-known prefixes;
  * phone/RFC digit-shape heuristics can match order numbers; those are
    pseudonymized (linkable but not readable) - see SECURITY.md.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .config import ScanOptions
from .db import DataStore
from .identity import get_provider, normalize as _normalize
from .safefile import SafeAccessError, SafeRoot

PROTECTION_VERSION = "0.1.3-p3"

# --------------------------------------------------------------- detection
PATTERNS: dict[str, re.Pattern] = {
    "email": re.compile(r"[A-Za-z0-9._%+-]{3,}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "phone_mx": re.compile(
        r"(?:(?:\+?52)[\s.-]?)?(?:1[\s.-]?)?\(?(\d{2,3})\)?[\s.-]?(\d{3,4})"
        r"[\s.-]?\d{4}(?!\d)"),
    "rfc_mx": re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b"),
    "curp_mx": re.compile(r"\b[A-Z]{4}\d{6}[HM][A-Z]{5}[A-Z0-9]\d\b"),
    "credit_card": re.compile(r"\b(?:\d[ -]?){13,18}\d\b"),
    "ssn_us": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "password": re.compile(
        r"(?i)\b(password|passwd|pwd|contrase[nñ]a)\b(\s*[:=]\s*)"
        r"([\"']?)([^\s\"',;}\]]{4,})"),
    "api_key": re.compile(
        r"(?i)(?:"
        r"\b(?:sk|pk|rk|proj)-[A-Za-z0-9_\-]{14,}"        # OpenAI-style
        r"|\bAKIA[0-9A-Z]{16}"                             # AWS access key
        r"|\bAIza[0-9A-Za-z_\-]{35}"                       # Google API key
        r"|\bgh[pousr]_[A-Za-z0-9]{20,}"                   # GitHub token
        r"|\bxox[baprs]-[A-Za-z0-9\-]{10,}"                # Slack token
        r"|\bglpat-[A-Za-z0-9_\-]{18,}"                    # GitLab PAT
        r")"),
    "auth_token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
    "secret_assignment": re.compile(
        r"(?i)\b(secret|secret[_-]?key|private[_-]?key|access[_-]?token"
        r"|auth[_-]?token|api[_-]?key|apikey|clave|contrase[nñ]a"
        r"|user[_-]?name|usuario)\b(\s*[:=]\s*)([\"']?)"
        r"([^\s\"',;}\]]{4,})\3?"),
}

# credential embedded in a connection string (scheme://user:secret@host).
# Not a 11th detection type: reported as secret_assignment, protected by
# full redaction of the secret segment (EDD-013 connection strings).
_CONN_RE = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@\"']+):([^\s/@\"']{4,})(@)")

PSEUDONYM_TYPES = {"email", "phone_mx", "rfc_mx", "curp_mx", "ssn_us"}
REDACT_TYPES = {"credit_card", "password", "api_key", "auth_token",
                "secret_assignment"}
PROTECT_MODE = {t: ("pseudonym" if t in PSEUDONYM_TYPES else "redact")
                for t in PSEUDONYM_TYPES | REDACT_TYPES}

# field-name context that marks numerics/strings as phone identifiers
PHONE_FIELDS = {"tel", "telefono", "teléfono", "celular", "movil", "phone",
                "phone_mx", "cell", "whatsapp", "fax"}
CRED_FIELDS = {"password", "passwd", "pwd", "secret", "token", "api_key",
               "apikey", "access_token", "auth_token", "private_key",
               "contrasena", "contraseña", "clave"}

WINDOW_CAP = 512 * 1024  # bytes sampled per file
MAX_FILES = 100_000


def _luhn_ok(num: str) -> bool:
    digits = re.sub(r"\D", "", str(num))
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


# ------------------------------------------------------------ protection
def _pseudo_token(itype: str, value: str) -> str:
    return get_provider().pseudo(itype, value)


def _redacted(itype: str) -> str:
    return f"[REDACTED:{itype}]"


def _rep_secret(kind):
    def rep(m: re.Match) -> str:
        # keep the field name + separator, drop the value
        q = m.group(3) or ""
        return f"{m.group(1)}{m.group(2)}{q}{_redacted(kind)}{q}"
    return rep


_SCRUB_STEPS: list[tuple[re.Pattern, object]] = [
    # ordered: redaction first (before their digits/words feed other
    # patterns), then pseudonyms, strongest identifiers first
    (PATTERNS["api_key"], lambda m: _redacted("api_key")),
    (PATTERNS["auth_token"], lambda m: _redacted("auth_token")),
    (_CONN_RE, lambda m: f"{m.group(1)}:{_redacted('password')}{m.group(3)}"),
    (PATTERNS["password"], _rep_secret("password")),
    (PATTERNS["secret_assignment"], _rep_secret("secret_assignment")),
    (PATTERNS["credit_card"],
     lambda m: _redacted("credit_card")
     if _luhn_ok(m.group(0)) else m.group(0)),
    (PATTERNS["ssn_us"], lambda m: _pseudo_token("ssn_us", m.group(0))),
    (PATTERNS["curp_mx"], lambda m: _pseudo_token("curp_mx", m.group(0))),
    (PATTERNS["rfc_mx"], lambda m: _pseudo_token("rfc_mx", m.group(0))),
    (PATTERNS["email"], lambda m: _pseudo_token("email", m.group(0))),
    (PATTERNS["phone_mx"], lambda m: _pseudo_token("phone_mx", m.group(0))),
]


def scrub_text(text: str) -> str:
    """Apply the unified protection policy to an arbitrary string.

    Identity types -> keyed pseudonym token (stable across files/runs
    with the same key/scope). Credential and card types -> full
    redaction. Deterministic and idempotent for already-protected
    tokens. NOT exhaustive: see module docstring and SECURITY.md.
    """
    if not text:
        return text
    for rx, rep in _SCRUB_STEPS:
        text = rx.sub(rep, text)
    return text


def _protect_numeric(key_hint: str | None, num) -> object:
    """Numeric values: redact cards (Luhn) and pseudonymize phones ONLY
    where field context marks them as identifiers. Ordinary quantities,
    dates, dimensions and prices pass through untouched (EDD-015)."""
    if isinstance(num, bool):
        return num
    s = str(int(num)) if isinstance(num, int) else str(num)
    digits = re.sub(r"\D", "", s)
    if 13 <= len(digits) <= 19 and _luhn_ok(digits):
        return _redacted("credit_card")
    if key_hint and key_hint.strip().lower() in PHONE_FIELDS \
            and len(digits) in (10, 11, 12):
        return _pseudo_token("phone_mx", digits)
    return num


def scrub_payload(obj, _key: str | None = None, _stats: dict | None = None):
    """Recursively protect a JSON-serializable structure (EDD-015):
    dict KEYS and VALUES, nested containers, tuples, and numeric
    identifiers with field context. Collisions caused by key protection
    are merged with an explicit suffix - never silently dropped."""
    if _stats is None:
        _stats = {"key_collisions": 0, "values_scrubbed": 0,
                  "numbers_protected": 0}
    if isinstance(obj, str):
        out = scrub_text(obj)
        if out != obj:
            _stats["values_scrubbed"] += 1
        return out
    if isinstance(obj, dict):
        result: dict = {}
        for k, v in obj.items():
            hint = k if isinstance(k, str) else _key
            nk = scrub_text(k) if isinstance(k, str) else k
            if isinstance(nk, int) and not isinstance(nk, bool):
                pn = _protect_numeric(hint, nk)
                if pn != nk:
                    _stats["numbers_protected"] += 1
                    nk = pn
            if nk in result:  # collision after key protection
                _stats["key_collisions"] += 1
                base, i = str(nk), 2
                while f"{base}#conflict{i}" in result:
                    i += 1
                nk = f"{base}#conflict{i}"
            # credential field context: scalar values are redacted even
            # without an inline keyword (structured configuration, EDD-013)
            if isinstance(k, str) and k.strip().lower() in CRED_FIELDS \
                    and isinstance(v, (str, int, float)) \
                    and not isinstance(v, bool):
                result[nk] = _redacted("password")
                _stats["values_scrubbed"] += 1
                continue
            result[nk] = scrub_payload(v, hint, _stats)
        if _stats["key_collisions"]:
            result["__scrub_key_collisions__"] = _stats["key_collisions"]
        return result
    if isinstance(obj, (list, tuple)):
        return [scrub_payload(v, _key, _stats) for v in obj]
    if isinstance(obj, (int, float)):
        pn = _protect_numeric(_key, obj)
        if pn != obj:
            _stats["numbers_protected"] += 1
        return pn
    return obj


# ------------------------------------------------ entity identity (EDD-018)
def classify_identity(value: str, column: str | None = None,
                      etype: str | None = None) -> str | None:
    """Identifier type of a complete value, or None (business identifier).
    Phone detection requires phone-like field/column context to avoid
    mangling order numbers (documented trade-off)."""
    v = (value or "").strip()
    if not v:
        return None
    # credential column context: any value under a credential field is a
    # credential assignment (EDD-013 structured configuration)
    if (column or "").strip().lower() in CRED_FIELDS:
        return "password"
    if PATTERNS["curp_mx"].fullmatch(v):
        return "curp_mx"
    if PATTERNS["ssn_us"].fullmatch(v):
        return "ssn_us"
    if PATTERNS["email"].fullmatch(v) or (etype or "").lower() == "email" \
            and "@" in v:
        return "email"
    digits = re.sub(r"\D", "", v)
    if 13 <= len(digits) <= 19 and _luhn_ok(digits):
        return "credit_card"
    if PATTERNS["rfc_mx"].fullmatch(v):
        return "rfc_mx"
    col = (column or "").strip().lower()
    if (col in PHONE_FIELDS or (etype or "").lower() in
            ("phone", "phone_mx", "tel")) \
            and len(digits) in (10, 11, 12) \
            and re.fullmatch(r"[\d\s()+.~-]+", v):
        return "phone_mx"
    return None


def protect_identity(value: str, column: str | None = None,
                     etype: str | None = None) -> tuple[str, str, str]:
    """-> (id_kind, stored_value, display) for the entities table.
    stored_value is the AUTHORITATIVE identity key (never a display
    mask); display is a lossy human label for reports only."""
    itype = classify_identity(value, column, etype)
    if itype is None:
        return "plain", value, value
    if itype in REDACT_TYPES:  # card: full redaction, no identity key
        return "redacted", _redacted(itype), _redacted(itype)
    display = mask_display(itype, value)
    return "pseudo", _pseudo_token(itype, value), display


def mask_display(itype: str, value: str) -> str:
    """Human-readable, lossy label. NEVER an identity key."""
    v = str(value)
    if itype == "email":
        local, _, domain = v.partition("@")
        return f"{local[:1]}***@{domain}" if domain else f"{v[:1]}***"
    if itype == "phone_mx":
        d = re.sub(r"\D", "", v)
        return f"***{d[-2:]}" if len(d) >= 4 else "***"
    if itype == "rfc_mx":
        return f"{v[:3]}***"
    if itype == "curp_mx":
        return f"{v[:4]}***"
    if itype == "ssn_us":
        return "***-**-" + re.sub(r"\D", "", v)[-2:]
    return f"[REDACTED:{itype}]"


# --------------------------------------------------------------- scanning
def scan_text(text: str) -> dict:
    """Detect sensitive types in text. Persisted examples are protected
    (pseudonym tokens or [REDACTED]) - never raw values."""
    out: dict[str, dict] = {}

    def add(name: str, count: int, samples: list[str]):
        out[name] = {"count": count,
                     "examples_masked": samples,      # legacy key
                     "examples_protected": samples,
                     "protection": PROTECT_MODE.get(name, "none")}

    for name in ("api_key", "auth_token", "password", "secret_assignment"):
        hits = PATTERNS[name].findall(text)
        if hits:
            add(name, len(hits), [_redacted(name)])
    conn_hits = _CONN_RE.findall(text)
    if conn_hits:
        prev = out.get("secret_assignment")
        if prev:
            prev["count"] += len(conn_hits)
        else:
            add("secret_assignment", len(conn_hits),
                [_redacted("secret_assignment")])
    cc = [h for h in PATTERNS["credit_card"].findall(text)
          if _luhn_ok(h if isinstance(h, str) else "")]
    if cc:
        add("credit_card", len(cc), [_redacted("credit_card")])
    for name in ("ssn_us", "curp_mx", "rfc_mx"):
        hits = PATTERNS[name].findall(text)
        if hits:
            add(name, len(hits),
                [_pseudo_token(name, h) for h in hits[:3]])
    emails = PATTERNS["email"].findall(text)
    if emails:
        add("email", len(emails),
            [_pseudo_token("email", e) for e in emails[:3]])
    phones = PATTERNS["phone_mx"].findall(text)
    if phones:
        toks = set()
        for h in phones[:3]:
            s = h if isinstance(h, str) else "".join(x for x in h if x)
            toks.add(_pseudo_token("phone_mx", s))
        add("phone_mx", len(phones), sorted(toks))
    return out


def sensitive_scan(store: DataStore, scan_id: int, opt: ScanOptions,
                   progress=None, policy_hash: str | None = None) -> dict:
    """Sensitive stage with generation-based atomic replacement
    (EDD-017/022): the newly scanned finding set and the pointer flip
    commit in ONE transaction, so findings that disappeared from a
    modified file are no longer current - and a failed run never
    publishes a partial set. Files that could not be read are reported
    as UNASSESSED (never as 'no findings')."""
    progress = progress or (lambda m: print(m, file=sys.stderr))
    scan = store.get_scan(scan_id)
    if scan is None:
        raise ValueError(f"unknown scan {scan_id}")
    safe = SafeRoot(scan["source_root"])
    gen = store.gen_begin(scan_id, "sensitive")
    rows: list[tuple] = []
    counts: dict = {}
    total = flagged = failed = 0
    failures: list[dict] = []
    for r in store.files_for_scan(scan_id, status="ok"):
        if r["kind"] != "file":
            continue
        if total >= MAX_FILES:
            break
        total += 1
        try:
            f, _st = safe.open(r["rel_path"],
                               expected=safe.validate_row(r) or None)
        except SafeAccessError as e:
            failed += 1
            failures.append({"rel_path": r["rel_path"], "reason": e.kind})
            continue
        except OSError as e:
            failed += 1
            failures.append({"rel_path": r["rel_path"],
                             "reason": f"unreadable:{type(e).__name__}"})
            continue
        with f:
            raw = f.read(WINDOW_CAP)
        text = raw.decode("utf-8", errors="replace")
        hits = scan_text(text)
        if hits:
            flagged += 1
            rows.append((int(r["id"]), gen,
                         {"detections": hits,
                          "protection_version": PROTECTION_VERSION}))
            for tname, h in hits.items():
                c = counts.setdefault(
                    tname, {"count": 0,
                            "protection": PROTECT_MODE.get(tname)})
                c["count"] += h["count"]
    stats = {"files_scanned": total, "files_with_hits": flagged,
             "files_unassessed": failed, "types": counts,
             "failures": failures[:50], "generation": gen,
             "protection_version": PROTECTION_VERSION}
    status = "completed" if failed == 0 else "completed_partial"
    store.commit_generation(
        scan_id, "sensitive", gen,
        replace=[("DELETE FROM sensitive WHERE file_id IN "
                  "(SELECT id FROM files WHERE scan_id=?)", (scan_id,))],
        insert=[("INSERT INTO sensitive(file_id,gen,detections_json) "
                 "VALUES(?,?,?)",
                 [(fid, g, json.dumps(det, default=str))
                  for fid, g, det in rows])],
        status=status, records=flagged, detail=stats,
        policy_hash=policy_hash)
    progress(f"[eddie] sensitive scan: {flagged}/{total} files with "
             f"protected findings, {failed} unassessed")
    return stats


def coverage() -> dict:
    prov = get_provider()
    return {
        "scope": "bounded content window per file "
                 f"({WINDOW_CAP // 1024} KiB) of supported text types",
        "not_exhaustive": True,
        "protection_version": PROTECTION_VERSION,
        "protected_types": dict(PROTECT_MODE),
        "identity": prov.identity_block(),
        "limitations": [
            "pattern-based detection: formats not covered (IBAN, foreign "
            "ID formats, unlabeled high-entropy secrets without known "
            "prefixes, split/encoded values, image or embedded content) "
            "are missed - possible false negatives",
            "only the bounded sampled window of each file is scanned",
            "binary formats are scanned only where an adapter extracts "
            "text; extraction may be partial",
            "pseudonymization is NOT anonymization: values remain "
            "linkable with the key and within the scope",
            "credential detection covers common assignments and known "
            "token prefixes, not arbitrary secret encodings",
        ],
    }

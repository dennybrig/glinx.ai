"""SOP-011: sensitive-value exclusion policy.

Single persistence chokepoint: every record payload is scrubbed BEFORE it
is written to storage (extracted_record.payload_json), so facts, aliases,
evidence and query results can only ever see scrubbed values.

Policy decisions (deliberate, documented):
* Credential/secret material (password/token/API-key assignments, PEM
  private-key headers, AWS-style access key ids, JWTs) is EXCLUDED: the
  raw value is never persisted; a deterministic marker replaces it.
* Payment-card numbers (13-19 digits passing Luhn, PAN spacing tolerated)
  are EXCLUDED for the same reason.
* Business identifiers (customer/supplier/product ids, RFCs, order
  numbers) are PRESERVED — they are the analytical asset; over-redaction
  is itself a defect (tested both directions).
* Pattern detection is a floor, not comprehensive DLP. It catches common
  high-signal forms; it does not claim to find every sensitive value.
  What it catches, it catches before persistence and records honestly.

Known trade-off: a 13-15-digit all-numeric string could be a long phone
number rather than a PAN; exclusion errs toward safety and records the
event so an analyst can see a value was withheld (attribute, kind, length,
digest prefix — never the value itself).
"""
from __future__ import annotations

import hashlib
import re

MARK = "[REDACTED:{kind}]"

# value-assignment patterns: keep the key name, drop the secret
_ASSIGN = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?key|"
    r"secret[_-]?key|auth[_-]?token|token)\b\s*[:=]\s*(\S+)")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_AWS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_DIGITS = re.compile(r"(?<![\d.A-Za-z])[\d -]{13,23}(?![\d.A-Za-z])")


def _luhn_ok(s: str) -> bool:
    d = re.sub(r"[ -]", "", s)
    if not (d.isdigit() and 13 <= len(d) <= 19):
        return False
    total, dbl = 0, False
    for ch in reversed(d):
        v = int(ch)
        if dbl:
            v *= 2
            if v > 9:
                v -= 9
        total += v
        dbl = not dbl
    return total % 10 == 0


def scrub_value(v):
    """Return (clean_value, [kinds]). Non-strings pass through untouched."""
    if not isinstance(v, str):
        return v, []
    kinds: list[str] = []
    out = v
    # specific patterns FIRST: 'token=<jwt>' must be labelled jwt, not
    # swallowed by the generic credential-assignment pattern
    if _PEM.search(out):
        kinds.append("private_key")
        out = _PEM.sub(MARK.format(kind="private_key"), out)
    if _AWS_KEY.search(out):
        kinds.append("access_key")
        out = _AWS_KEY.sub(MARK.format(kind="access_key"), out)
    if _JWT.search(out):
        kinds.append("jwt")
        out = _JWT.sub(MARK.format(kind="jwt"), out)

    def _assign(m):
        if m.group(2).startswith("[REDACTED:"):
            return m.group(0)      # value already removed by a specific rule
        kinds.append("credential")
        sep = m.group(0)[m.end(1) - m.start(0):m.start(2) - m.start(0)]
        return f"{m.group(1)}{sep}{MARK.format(kind='credential')}"
    out = _ASSIGN.sub(_assign, out)

    def _pan(m):
        if _luhn_ok(m.group(0)):
            kinds.append("pan")
            return MARK.format(kind="pan")
        return m.group(0)
    out = _DIGITS.sub(_pan, out)
    return out, kinds


def scrub_record(rec: dict):
    """Scrub a payload dict; returns (new_rec, events) where each event is a
    NON-reversible record {field, kind, digest_prefix, original_length}."""
    events: list[dict] = []
    out = {}
    for k, v in rec.items():
        cv, ks = scrub_value(v)
        if ks:
            for kind in ks:
                ev = event_digest("", k, v)
                ev["kind"] = kind
                events.append(ev)
        out[k] = cv
    return out, events


def event_digest(rel_path: str, field: str, original: str) -> dict:
    """Non-reversible event record: names WHERE something was withheld and
    a short keyed-free digest prefix for correlation — never the value."""
    h = hashlib.sha256(f"{rel_path}|{field}|{original}".encode()).hexdigest()
    return {"kind_field": field, "digest_prefix": h[:16],
            "original_length": len(original)}

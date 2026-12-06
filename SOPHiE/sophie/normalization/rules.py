"""Deterministic normalization (SOP-003).

- decimal for money/quantities (never float for business math)
- dates to ISO-8601 from configured formats; timezone NEVER inferred
- currency/unit conversion NEVER performed without explicit rule
- Spanish + English terminology via config-driven synonyms
- value-presence model maintained: missing ≠ null ≠ "" ≠ zero
- every transform recorded (rule id + method) for provenance
"""
from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parents[2] / "schema" / "normalization_rules_v1.json"

_cache: dict | None = None


def load_rules(path: Path | None = None) -> dict:
    global _cache
    if path is None and _cache is not None:
        return _cache
    rules = json.loads((path or RULES_PATH).read_text(encoding="utf-8"))
    if path is None:
        _cache = rules
    return rules


@dataclass
class NValue:
    """Normalized value with preserved presence status and transform record."""
    status: str                 # value | null | empty | zero | invalid | missing
    value: object = None        # str | Decimal | bool | None
    value_type: str = "text"    # text|decimal|money|date|boolean|identifier
    unit: str | None = None
    currency: str | None = None
    transform: str = "none"     # provenance: what was applied

    @property
    def is_usable(self) -> bool:
        return self.status == "value"


def canon_column(name: str, rules: dict | None = None) -> str:
    """source column → canonical column name (accent/dash/space safe)."""
    rules = rules or load_rules()
    n = name.strip().lower()
    n = "".join(c for c in unicodedata.normalize("NFKD", n) if not unicodedata.combining(c))
    n = n.replace("-", "_").replace(" ", "_")
    while "__" in n:
        n = n.replace("__", "_")
    n = n.strip("_")
    return rules["column_synonyms"].get(n, n)


def normalize_text(raw, rules: dict) -> tuple[str | None, str]:
    """Unicode normalize + whitespace policy. Returns (text|None, status)."""
    if raw is None:
        return None, "null"
    if not isinstance(raw, str):
        return raw, "value"
    s = unicodedata.normalize(rules["unicode"]["form"], raw)
    if rules["unicode"]["collapse_whitespace"]:
        s = " ".join(s.split())
    elif rules["unicode"]["strip"]:
        s = s.strip()
    return s, ("empty" if s == "" else "value")


def parse_date(raw) -> NValue:
    rules = load_rules()
    s, status = normalize_text(raw, rules)
    if status in ("null", "empty"):
        return NValue(status=status, value_type="date")
    if not isinstance(s, str):
        s = str(s)
    for fmt in rules["date_formats"]:
        try:
            dt = datetime.strptime(s, fmt)
            out = dt.date().isoformat() if "%H" not in fmt else dt.isoformat()
            return NValue(status="value", value=out, value_type="date",
                          transform=f"date:{fmt}")
        except ValueError:
            continue
    return NValue(status="invalid", value=s, value_type="date", transform="date:unparsed")


def parse_decimal(raw, *, es_locale: bool = False) -> NValue:
    rules = load_rules()
    if isinstance(raw, bool):
        return NValue(status="invalid", value=raw, value_type="decimal")
    if isinstance(raw, (int,)):
        d = Decimal(raw)
        return NValue(status="zero" if d == 0 else "value", value=d, value_type="decimal")
    if isinstance(raw, float):
        d = Decimal(repr(raw))
        return NValue(status="zero" if d == 0 else "value", value=d, value_type="decimal",
                      transform="from_float:repr")
    s, status = normalize_text(raw, rules)
    if status in ("null", "empty"):
        return NValue(status=status, value_type="decimal")
    assert isinstance(s, str)
    pol = rules["number_policy"]
    dec, thous = (pol["alt_locale"]["decimal_separator"],
                  pol["alt_locale"]["thousands_separators"]) if es_locale else (
        pol["decimal_separator"], pol["thousands_separators"])
    t = s
    if dec == "." and "," in t:
        # "1.234,56"-style under default locale: ambiguous money — refuse, don't guess
        import re as _re
        if _re.search(r",\d{1,2}(?:\s|$)", t):
            return NValue(status="invalid", value=s, value_type="decimal",
                          transform="decimal:ambiguous_locale")
        # thousands separators must sit at group boundaries
        if not _re.fullmatch(r"-?\d{1,3}(?:,\d{3})*(\.\d+)?", t.strip()):
            return NValue(status="invalid", value=s, value_type="decimal",
                          transform="decimal:bad_separator_position")
    if dec == "," and "." in t:
        import re as _re
        if _re.search(r"\.\d{1,2}(?:\s|$)", t) and not _re.fullmatch(
                r"-?\d{1,3}(?:\.\d{3})+(,\d+)?", t.strip()):
            return NValue(status="invalid", value=s, value_type="decimal",
                          transform="decimal:ambiguous_locale")
    for sep in thous:
        t = t.replace(sep, "")
    if dec != ".":
        t = t.replace(dec, ".")
    try:
        d = Decimal(t)
    except (InvalidOperation, ValueError):
        return NValue(status="invalid", value=s, value_type="decimal",
                      transform="decimal:unparsable")
    return NValue(status="zero" if d == 0 else "value", value=d, value_type="decimal",
                  transform="decimal")


_UNIT_TOKENS = {"kg", "g", "mg", "t", "m", "cm", "mm", "km", "l", "ml",
                "pza", "pzas", "pieza", "piezas", "caja", "cajas", "m2", "m3",
                "j", "n", "w", "kw", "h", "min", "s", "ud", "uds"}


def split_unit(raw) -> NValue:
    """'5 J', '12 kg', '220V' → numeric value + unit; NO conversion."""
    s, status = normalize_text(raw, load_rules())
    if status != "value" or not isinstance(s, str):
        return NValue(status=status, value=s, value_type="text")
    num, unit = None, None
    for tok in _UNIT_TOKENS:
        low = s.lower()
        if low.endswith(tok) and len(low) > len(tok):
            head = low[:-len(tok)].strip()
            if head and (head.replace(".", "", 1).replace("-", "", 1).isdigit()):
                num, unit = head, tok
                break
    if num is None:
        return NValue(status="value", value=s, value_type="text")
    dv = parse_decimal(num)
    if dv.status in ("value", "zero"):
        return NValue(status=dv.status, value=dv.value, value_type="decimal",
                      unit=unit, transform="split_unit")
    return NValue(status="value", value=s, value_type="text")


def parse_money(raw, currency: str | None = None, es_locale: bool = False) -> NValue:
    rules = load_rules()
    s, status = normalize_text(raw, rules)
    if status in ("null", "empty"):
        return NValue(status=status, value_type="money", currency=currency)
    if isinstance(s, str):
        for sym in rules["money_policy"]["strip_symbols"]:
            s = s.replace(sym, "")
        s = s.strip()
        # embedded ISO code, e.g. "1200.00 MXN"
        if len(s) >= 4 and s[-4] == " " and s[-3:].isalpha() and s[-3:].isupper():
            currency, s = s[-3:], s[:-4].strip()
    dv = parse_decimal(s, es_locale=es_locale)
    return NValue(status=dv.status, value=dv.value, value_type="money",
                  currency=currency, transform="money" if dv.status in ("value", "zero")
                  else dv.transform)


def parse_boolean(raw) -> NValue:
    rules = load_rules()
    if isinstance(raw, bool):
        return NValue(status="value", value=raw, value_type="boolean")
    s, status = normalize_text(raw, rules)
    if status in ("null", "empty"):
        return NValue(status=status, value_type="boolean")
    low = str(s).lower()
    if low in rules["boolean_true"]:
        return NValue(status="value", value=True, value_type="boolean", transform="boolean")
    if low in rules["boolean_false"]:
        return NValue(status="value", value=False, value_type="boolean", transform="boolean")
    return NValue(status="invalid", value=s, value_type="boolean",
                  transform="boolean:unmapped")


def parse_identifier(raw) -> NValue:
    rules = load_rules()
    s, status = normalize_text(raw, rules)
    if status in ("null", "empty"):
        return NValue(status=status, value_type="identifier")
    s = str(s)
    if not rules["identifier_policy"]["case_sensitive"]:
        s = s.upper()
    return NValue(status="value", value=s, value_type="identifier", transform="identifier")


def normalize_field(canon_attr: str, raw, rules: dict | None = None,
                    *, es_locale: bool = False) -> NValue:
    rules = rules or load_rules()
    ftype = rules["field_types"].get(canon_attr, "text")
    if raw is None:
        return NValue(status="null", value_type=ftype)
    if ftype == "date":
        return parse_date(raw)
    if ftype in ("decimal",):
        return parse_decimal(raw, es_locale=es_locale)
    if ftype == "money":
        cur = rules.get("currency_defaults", {}).get(canon_attr)
        return parse_money(raw, currency=cur, es_locale=es_locale)
    if ftype == "boolean":
        return parse_boolean(raw)
    if ftype == "identifier":
        return parse_identifier(raw)
    s, status = normalize_text(raw, rules)
    return NValue(status=status, value=s, value_type="text")

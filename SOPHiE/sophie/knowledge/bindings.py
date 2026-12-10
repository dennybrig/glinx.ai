"""Versioned bindings for synthetic export layouts and exact, JSON-safe scalar types."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

NAME = re.compile(r"[a-z][a-z0-9_]{0,47}\Z")
TYPES = {"text", "date", "timestamp", "integer", "decimal"}


def packed(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()


def schema(binding):
    """Only approved semantic names, units and links cross the model boundary."""
    fields = {}
    for name, field in binding["fields"].items():
        kind = field["type"]
        if not NAME.fullmatch(name) or kind not in TYPES or not field.get("column"):
            raise ValueError("invalid field binding")
        desc = {"type": kind, "meaning": field["meaning"]}
        if kind == "decimal":
            scale = field["scale"]
            if type(scale) is not int or not 0 <= scale <= 6 or not field.get("unit"):
                raise ValueError("decimal fields need a scale and a unit")
            desc.update(scale=scale, unit=field["unit"])
        fields[name] = desc
    if not binding.get("approved_by") or not binding.get("version"):
        raise ValueError("mapping requires a steward and a version")
    if not NAME.fullmatch(binding["dataset"]) or binding["key"] not in fields:
        raise ValueError("invalid dataset or primary key")
    if len(fields) > 24 or len(
        {f["column"] for f in binding["fields"].values()}
    ) != len(fields):
        raise ValueError("invalid binding width or duplicate source column")
    links = binding.get("links", [])
    for link in links:
        if (
            link["field"] not in fields
            or not NAME.fullmatch(link["dataset"])
            or not NAME.fullmatch(link["target"])
        ):
            raise ValueError("invalid approved relationship")
    return {"key": binding["key"], "fields": fields, "links": links}


def scalar(value, field):
    if value is None or value == "":
        return None
    kind = field["type"]
    s = str(value).strip()
    if not s:
        return None
    if len(s) > 2048:
        raise ValueError("field length limit exceeded")
    if kind == "text":
        return s
    if kind == "date":
        return date.fromisoformat(s).isoformat()
    if kind == "timestamp":
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("entry timestamp needs an explicit timezone")
        return (
            dt.astimezone(timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
    try:
        if not re.fullmatch(r"[+-]?\d{1,14}(?:\.\d{1,6})?", s):
            raise ValueError("invalid fixed-point number")
        n = Decimal(s).scaleb(field.get("scale", 0))
        if n != n.to_integral_value() or abs(n) > 10**12:
            raise ValueError("number exceeds declared precision")
        return int(n)
    except InvalidOperation as exc:
        raise ValueError("invalid number") from exc


def display(value, field):
    if value is not None and field.get("type") == "decimal":
        return format(Decimal(value).scaleb(-field["scale"]), "f")
    return value

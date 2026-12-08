"""Enterprise source registry (CD4-003).

Versioned registration of the information sources an enterprise has.
Pure persistence/validation module — the allowlisted QueryAPI ops in
sophie.query.api are the only callers, so enterprise scoping and the
envelope contract stay in one place.

Design rules:
- Registration is an accountable act: registered_by is mandatory and
  never defaulted. Anonymous registration is refused.
- Vocabulary is closed (source_type, availability, status): unknown
  values are rejected, not coerced.
- Every mutation appends a source_registry_audit row; audit is
  append-only and never edited.
- The registry NEVER stores credentials, connection strings, or file
  contents — identity and metadata only. (access_scope is a label.)
"""
from __future__ import annotations

import json
import time

SOURCE_TYPES = ("filesystem_export", "csv_dataset", "spreadsheet",
                "sqlite_database", "email_archive", "document_repository",
                "erp_export", "crm_export", "database_live", "api_live")
AVAILABILITY = ("available", "unavailable", "unknown", "deprecated")
STATUS = ("registered", "active", "suspended", "retired")

# fields a caller may set at registration (everything identity- or
# governance-related; timestamps and version are engine-owned)
REGISTER_FIELDS = ("name", "source_type", "business_function", "data_owner",
                   "responsible_department", "refresh_frequency",
                   "access_scope", "authority", "coverage_from",
                   "coverage_to", "schema_version", "limitations")
UPDATE_FIELDS = REGISTER_FIELDS + ("availability", "status")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _audit(store, enterprise_id, source_key, action, actor, detail=None):
    store.con.execute(
        "INSERT INTO source_registry_audit(enterprise_id,source_key,"
        "action,actor,detail_json,created_at) VALUES(?,?,?,?,?,?)",
        (enterprise_id, source_key, action, actor,
         json.dumps(detail, ensure_ascii=False, default=str)
         if detail is not None else None, _now()))


def validate_fields(fields: dict, *, partial: bool) -> list[str]:
    """Return a list of human-readable violations (empty = valid)."""
    v: list[str] = []
    if not partial:
        if not (isinstance(fields.get("name"), str)
                and fields["name"].strip()):
            v.append("name is required")
        if fields.get("source_type") not in SOURCE_TYPES:
            v.append(f"source_type must be one of {'|'.join(SOURCE_TYPES)}")
    if "source_type" in fields and fields["source_type"] not in SOURCE_TYPES:
        v.append(f"unknown source_type {fields['source_type']!r}")
    if "availability" in fields and fields["availability"] not in AVAILABILITY:
        v.append(f"availability must be one of {'|'.join(AVAILABILITY)}")
    if "status" in fields and fields["status"] not in STATUS:
        v.append(f"status must be one of {'|'.join(STATUS)}")
    if "authority" in fields:
        try:
            a = int(fields["authority"])
            if not 0 <= a <= 100:
                v.append("authority must be 0..100")
        except (TypeError, ValueError):
            v.append("authority must be an integer 0..100")
    for key in ("source_key", "name"):
        if key in fields and isinstance(fields[key], str):
            if not fields[key].strip():
                v.append(f"{key} must not be blank")
            if key == "source_key" and not \
                    __import__("re").fullmatch(r"[a-z0-9][a-z0-9._-]{1,62}",
                                              fields[key]):
                v.append("source_key must match ^[a-z0-9][a-z0-9._-]{1,62}$")
    return v


def register(store, enterprise_id: str, fields: dict, *,
             registered_by: str) -> tuple[bool, dict]:
    if not (isinstance(registered_by, str) and registered_by.strip()):
        return False, {"refusal": "registered_by (accountable principal) is"
                                  " mandatory; registration is never"
                                  " anonymous"}
    violations = validate_fields(fields, partial=False)
    if violations:
        return False, {"refusal": "; ".join(violations)}
    dupe = store.con.execute(
        "SELECT 1 FROM source_registration WHERE enterprise_id=?"
        " AND source_key=?", (enterprise_id, fields["source_key"])).fetchone()
    if dupe:
        return False, {"refusal": (f"source_key {fields['source_key']!r} is"
                                   " already registered in this enterprise;"
                                   " use source_update to change it")}
    with store.con:
        cur = store.con.execute(
            "INSERT INTO source_registration(enterprise_id,source_key,"
            "name,source_type,business_function,data_owner,"
            "responsible_department,refresh_frequency,access_scope,"
            "authority,coverage_from,coverage_to,schema_version,"
            "limitations_json,registered_by,registered_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (enterprise_id, fields["source_key"], fields["name"],
             fields["source_type"], fields.get("business_function"),
             fields.get("data_owner"), fields.get("responsible_department"),
             fields.get("refresh_frequency"),
             fields.get("access_scope", "local_synthetic"),
             int(fields.get("authority", 50)),
             fields.get("coverage_from"), fields.get("coverage_to"),
             fields.get("schema_version"),
             json.dumps(fields.get("limitations") or []),
             registered_by.strip(), _now()))
        _audit(store, enterprise_id, fields["source_key"], "registered",
               registered_by.strip(), {"source_type": fields["source_type"]})
    return True, {"source_key": fields["source_key"], "version": 1,
                  "registered_at": _now()}


def update(store, enterprise_id: str, source_key: str, changes: dict, *,
           changed_by: str) -> tuple[bool, dict]:
    if not (isinstance(changed_by, str) and changed_by.strip()):
        return False, {"refusal": "changed_by is mandatory; registry edits"
                                  " are never anonymous"}
    bad = [k for k in changes if k not in UPDATE_FIELDS]
    if bad:
        return False, {"refusal": f"fields not updatable: {bad}"}
    violations = validate_fields(changes, partial=True)
    if violations:
        return False, {"refusal": "; ".join(violations)}
    row = store.con.execute(
        "SELECT * FROM source_registration WHERE enterprise_id=?"
        " AND source_key=?", (enterprise_id, source_key)).fetchone()
    if row is None:
        return False, {"refusal": f"source {source_key!r} not registered in"
                                  " this enterprise"}
    sets, vals = [], []
    for k, val in changes.items():
        if k == "limitations":
            sets.append("limitations_json=?")
            vals.append(json.dumps(val or []))
        elif k == "authority":
            sets.append("authority=?")
            vals.append(int(val))
        else:
            sets.append(f"{k}=?")
            vals.append(val)
    sets.append("version=?")
    vals.append(row["version"] + 1)
    sets.append("updated_at=?")
    vals.append(_now())
    status_changed = "status" in changes and changes["status"] != row["status"]
    with store.con:
        store.con.execute(
            f"UPDATE source_registration SET {', '.join(sets)} "
            "WHERE enterprise_id=? AND source_key=?",
            (*vals, enterprise_id, source_key))
        _audit(store, enterprise_id, source_key,
               "status_changed" if status_changed else "updated",
               changed_by.strip(), {"fields": sorted(changes),
                                    "version": row["version"] + 1})
    return True, {"source_key": source_key, "version": row["version"] + 1}


def observe(store, enterprise_id: str, source_key: str, *, kind: str,
            actor: str, availability: str | None = None,
            detail: dict | None = None) -> tuple[bool, dict]:
    """Record a discovery observation or a completed synchronization."""
    if kind not in ("discovery", "sync"):
        return False, {"refusal": "kind must be discovery|sync"}
    if not (isinstance(actor, str) and actor.strip()):
        return False, {"refusal": "actor is mandatory"}
    if availability is not None and availability not in AVAILABILITY:
        return False, {"refusal": f"availability must be one of "
                                  f"{'|'.join(AVAILABILITY)}"}
    row = store.con.execute(
        "SELECT 1 FROM source_registration WHERE enterprise_id=?"
        " AND source_key=?", (enterprise_id, source_key)).fetchone()
    if row is None:
        return False, {"refusal": f"source {source_key!r} not registered;"
                                  " observations require registration"}
    now = _now()
    col = "last_observed_at" if kind == "discovery" else "last_sync_at"
    stmt = (f"UPDATE source_registration SET {col}=?, updated_at=?"
            + (", availability=?" if availability else "")
            + " WHERE enterprise_id=? AND source_key=?")
    args = [now, now] + ([availability] if availability else []) + \
        [enterprise_id, source_key]
    with store.con:
        store.con.execute(stmt, args)
        _audit(store, enterprise_id, source_key,
               "observed" if kind == "discovery" else "synced",
               actor.strip(), detail)
    return True, {col: now}


def _row_dict(row) -> dict:
    d = dict(row)
    d["limitations"] = json.loads(d.pop("limitations_json") or "[]")
    d["dq_indicators"] = json.loads(d.pop("dq_indicators_json") or "null")
    return d


def get(store, enterprise_id: str, source_key: str) -> dict | None:
    row = store.con.execute(
        "SELECT * FROM source_registration WHERE enterprise_id=?"
        " AND source_key=?", (enterprise_id, source_key)).fetchone()
    return _row_dict(row) if row else None


def list_sources(store, enterprise_id: str, *, status: str | None = None,
                 availability: str | None = None) -> list[dict]:
    sql = "SELECT * FROM source_registration WHERE enterprise_id=?"
    args: list = [enterprise_id]
    if status:
        sql += " AND status=?"
        args.append(status)
    if availability:
        sql += " AND availability=?"
        args.append(availability)
    sql += " ORDER BY source_key"
    return [_row_dict(r) for r in store.con.execute(sql, args)]

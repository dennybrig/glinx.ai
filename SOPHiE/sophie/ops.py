"""Operational observability (CD4-011): structured operational events
and a machine-readable status contract suitable for a future UI.

Reports ACTUAL observed state; nothing simulated. Carries no
credentials, no source field values and no conversation content —
counts, identities, versions, timestamps and bounded details only.
"""
from __future__ import annotations

import json

from .storage.db import SCHEMA_VERSION

EVENT_KINDS = ("build_committed", "build_abandoned", "sync_applied",
               "sync_failed", "dq_assessed", "anomaly_scanned",
               "workflow_ran", "memory_approved", "memory_rejected",
               "op_error")

_MAX_DETAIL = 2000


def emit(store, engine: str, kind: str, *, enterprise_id: str | None
         = None, detail: dict | None = None) -> None:
    """Append one structured operational event (best-effort: an
    observability write must never break the operation it observes)."""
    try:
        with store.con:
            store.con.execute(
                "INSERT INTO op_event(ts,enterprise_id,engine,kind,"
                "detail_json) VALUES(?,?,?,?,?)",
                (store.now(), enterprise_id, engine, kind,
                 json.dumps(detail or {}, ensure_ascii=False)
                 [:_MAX_DETAIL]))
    except Exception:  # noqa: BLE001 — observability is non-fatal
        pass


def events(store, ent: str | None, *, kind: str | None = None,
           limit: int = 50) -> dict:
    q = "SELECT * FROM op_event WHERE 1=1"
    params: list = []
    if ent:
        q += " AND (enterprise_id=? OR enterprise_id IS NULL)"
        params.append(ent)
    if kind:
        q += " AND kind=?"
        params.append(kind)
    q += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    rows = store.con.execute(q, params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["detail"] = json.loads(d.pop("detail_json") or "{}")
        out.append(d)
    return {"events": out, "count": len(out)}


def _count(store, sql, params=()):
    return store.con.execute(sql, params).fetchone()[0]


def status(store, ent: str) -> dict:
    gen = store.current_generation("build")
    gens = [r["generation"] for r in store.con.execute(
        "SELECT generation FROM knowledge_generation WHERE"
        " stage='build' AND status='committed' ORDER BY generation")]
    sources = [dict(r) for r in store.con.execute(
        "SELECT source_key, name, source_type, business_function,"
        " availability, refresh_frequency, last_observed_at,"
        " last_sync_at, status FROM source_registration WHERE"
        " enterprise_id=? ORDER BY source_key", (ent,)).fetchall()]
    dq_open = _count(store, "SELECT COUNT(*) FROM dq_finding WHERE"
                     " enterprise_id=? AND status IN"
                     " ('open','acknowledged')", (ent,))
    dq_by_sev = {r["severity"]: r["n"] for r in store.con.execute(
        "SELECT severity, COUNT(*) n FROM dq_finding WHERE"
        " enterprise_id=? AND status IN ('open','acknowledged')"
        " GROUP BY severity", (ent,))}
    wf_runs = [dict(r) for r in store.con.execute(
        "SELECT workflow_id, version, status, generation,"
        " started_at, finished_at FROM workflow_run WHERE"
        " enterprise_id=? ORDER BY id DESC LIMIT 10",
        (ent,)).fetchall()]
    mem = {r["status"]: r["n"] for r in store.con.execute(
        "SELECT status, COUNT(*) n FROM org_memory WHERE"
        " enterprise_id=? GROUP BY status", (ent,))}
    last_sync = store.con.execute(
        "SELECT source_key, delivery_id, kind, status,"
        " completed_at, generation FROM sync_delivery WHERE"
        " enterprise_id=? ORDER BY id DESC LIMIT 1",
        (ent,)).fetchone()
    return {
        "enterprise": ent,
        "schema_version": SCHEMA_VERSION,
        "knowledge_generation": gen,
        "committed_generations": gens,
        "counts": {
            "entities": _count(store, "SELECT COUNT(*) FROM entity"
                               " WHERE enterprise_id=?", (ent,)),
            "facts_current": _count(
                store, "SELECT COUNT(*) FROM fact WHERE"
                " enterprise_id=? AND status='current'", (ent,)),
            "relationships": _count(
                store, "SELECT COUNT(*) FROM relationship WHERE"
                " enterprise_id=?", (ent,)),
            "verified_relationships": _count(
                store, "SELECT COUNT(*) FROM relationship WHERE"
                " enterprise_id=? AND status='verified'", (ent,)),
            "candidate_relationships": _count(
                store, "SELECT COUNT(*) FROM relationship WHERE"
                " enterprise_id=? AND status='candidate'", (ent,)),
            "conflict_decisions_governed": _count(
                store, "SELECT COUNT(*) FROM conflict_resolution"
                " WHERE enterprise_id=?", (ent,)),
            "documents": _count(
                store, "SELECT COUNT(*) FROM document WHERE"
                " enterprise_id=?", (ent,)),
            "passages": _count(
                store, "SELECT COUNT(*) FROM doc_passage WHERE"
                " enterprise_id=?", (ent,)),
            "dq_findings_open": dq_open,
            "org_memory": mem,
        },
        "data_quality_by_severity": dq_by_sev,
        "sources": sources,
        "last_delivery": dict(last_sync) if last_sync else None,
        "workflow_recent_runs": wf_runs,
        "limitations": [
            "counts reflect the local static fabric, not live"
            " enterprise state",
            "model-provider status is owned by EvA (separate status"
            " surface); SOPHiE never calls the model",
            "no production authentication exists: operator identities"
            " are synthetic fixtures",
        ],
    }

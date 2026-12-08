"""Governed organizational memory (CD4-010).

What this IS: durable, versioned, human-approved organizational
knowledge — approved business definitions, approved methodologies,
source-authority policies, confirmed relationships, conflict decisions,
procedures, workflow references, investigation records, documented
limitations.

What this is NOT (architecturally separate):
  - raw enterprise information (fact/relationship tables),
  - conversation history (EvA session store),
  - unverified user statements (a statement becomes a proposal, and a
    proposal is NOT truth until a human approves it),
  - LLM-generated hypotheses (same path: proposal only),
  - temporary analytical results (workflow_run / analysis memory),
  - agent engineering skills (Hermes library, outside this fabric).

Governance rules enforced in code:
  * additions and modifications require explicit human approval;
    approval identity is mandatory, attributable ('human:<id>' fixture)
    and audit-logged. No production authentication exists this cycle —
    synthetic identity fixtures only (disclosed limitation).
  * the approving principal must be a human identity; proposals by a
    human still need a separate explicit approve action (nothing
    self-approves at proposal time),
  * modifications create a NEW VERSION that supersedes the previous
    approved version (history is never rewritten or deleted),
  * rejections are recorded, not silently dropped.
"""
from __future__ import annotations

import json
import re

KINDS = ("business_definition", "methodology",
         "source_authority_policy", "confirmed_relationship",
         "conflict_decision", "procedure", "workflow_reference",
         "investigation_record", "documented_limitation")

_HUMAN = re.compile(r"^human:[A-Za-z0-9._-]{1,64}$")
_KEY = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")


class MemoryError(ValueError):
    pass


def _now(store):
    return store.now()


def _audit(store, ent, mid, action, actor, detail=None):
    store.con.execute(
        "INSERT INTO org_memory_audit(ts,enterprise_id,memory_id,"
        "action,actor,detail) VALUES(?,?,?,?,?,?)",
        (_now(store), ent, mid, action, actor,
         (json.dumps(detail, ensure_ascii=False)[:2000]
          if detail else None)))


def _require_human(actor: str, what: str) -> str:
    if not actor or not _HUMAN.match(actor):
        raise MemoryError(
            f"{what} requires an attributable human identity "
            "(expected 'human:<id>'); machine or anonymous principals "
            "cannot alter organizational memory")
    return actor


def _get(store, ent, memory_id):
    row = store.con.execute(
        "SELECT * FROM org_memory WHERE id=? AND enterprise_id=?",
        (memory_id, ent)).fetchone()
    if row is None:
        raise MemoryError(f"no organizational-memory entry {memory_id}"
                          " for this enterprise")
    return row


def propose(store, ent: str, *, kind: str, key: str, title: str,
            body: dict, evidence: list | None = None,
            proposed_by: str,
            supersedes_id: int | None = None) -> dict:
    if kind not in KINDS:
        raise MemoryError(f"unknown memory kind {kind!r}; kinds: "
                          f"{', '.join(KINDS)}")
    if not key or not _KEY.match(key):
        raise MemoryError("memory key must match ^[a-z0-9][a-z0-9._-]{"
                          "0,99}$")
    if not title or len(title) > 300:
        raise MemoryError("title required (<=300 chars)")
    if not isinstance(body, dict) or not body:
        raise MemoryError("body must be a non-empty JSON object")
    if len(json.dumps(body, ensure_ascii=False)) > 50_000:
        raise MemoryError(
            "memory body exceeds 50k chars: organizational memory is"
            " for governed definitions and decisions, not document"
            " payloads (store documents in the document layer)")
    _require_human(proposed_by, "proposing organizational memory")
    if evidence is not None and not isinstance(evidence, list):
        raise MemoryError("evidence must be a JSON array of refs")
    with store.con:
        if supersedes_id is not None:
            old = _get(store, ent, supersedes_id)
            if old["kind"] != kind or old["key"] != key:
                raise MemoryError(
                    "superseding entry must carry the same kind and "
                    "key as the entry it replaces")
            if old["status"] not in ("approved", "superseded"):
                raise MemoryError(
                    f"cannot supersede a '{old['status']}' entry:"
                    " revision chains run over approved knowledge only;"
                    " a rejected proposal is superseded by a fresh"
                    " proposal, not by revision")
            version = old["version"] + 1
        else:
            row = store.con.execute(
                "SELECT COALESCE(MAX(version),0)+1 v FROM org_memory"
                " WHERE enterprise_id=? AND kind=? AND key=?",
                (ent, kind, key)).fetchone()
            version = row["v"]
        cur = store.con.execute(
            "INSERT INTO org_memory(enterprise_id,kind,key,version,"
            "title,body_json,status,evidence_json,proposed_by,"
            "supersedes_id,created_at) VALUES(?,?,?,?,?,?,"
            "'proposed',?,?,?,?)",
            (ent, kind, key, version, title,
             json.dumps(body, ensure_ascii=False),
             json.dumps(evidence or [], ensure_ascii=False),
             proposed_by, supersedes_id, _now(store)))
        _audit(store, ent, cur.lastrowid, "propose", proposed_by,
               {"kind": kind, "key": key, "version": version})
    return {"ok": True, "memory_id": cur.lastrowid, "status":
            "proposed", "kind": kind, "key": key, "version": version,
            "note": "proposals are NOT organizational truth until "
                    "explicitly approved by a human"}


def approve(store, ent: str, memory_id: int, *, approved_by: str,
            note: str | None = None) -> dict:
    _require_human(approved_by, "approving organizational memory")
    with store.con:
        row = _get(store, ent, memory_id)
        if row["status"] != "proposed":
            raise MemoryError(
                f"entry {memory_id} is '{row['status']}', only "
                "'proposed' entries can be approved")
        store.con.execute(
            "UPDATE org_memory SET status='approved', approved_by=?,"
            " decided_at=? WHERE id=?",
            (approved_by, _now(store), memory_id))
        if row["supersedes_id"] is not None:
            old = _get(store, ent, row["supersedes_id"])
            if old["status"] == "approved":
                store.con.execute(
                    "UPDATE org_memory SET status='superseded',"
                    " decided_at=? WHERE id=?",
                    (_now(store), old["id"]))
                _audit(store, ent, old["id"], "supersede",
                       approved_by,
                       {"by_memory_id": memory_id})
        _audit(store, ent, memory_id, "approve", approved_by,
               {"note": note} if note else None)
    return {"ok": True, "memory_id": memory_id, "status": "approved",
            "approved_by": approved_by}


def reject(store, ent: str, memory_id: int, *, rejected_by: str,
           reason: str) -> dict:
    _require_human(rejected_by, "rejecting organizational memory")
    if not reason or not reason.strip():
        raise MemoryError("rejection requires a recorded reason")
    with store.con:
        row = _get(store, ent, memory_id)
        if row["status"] != "proposed":
            raise MemoryError(
                f"entry {memory_id} is '{row['status']}', only "
                "'proposed' entries can be rejected")
        store.con.execute(
            "UPDATE org_memory SET status='rejected', decided_at=?"
            " WHERE id=?", (_now(store), memory_id))
        _audit(store, ent, memory_id, "reject", rejected_by,
               {"reason": reason[:500]})
    return {"ok": True, "memory_id": memory_id, "status": "rejected"}


def get(store, ent: str, memory_id: int) -> dict:
    row = dict(_get(store, ent, memory_id))
    row["body"] = json.loads(row.pop("body_json"))
    row["evidence"] = json.loads(row.pop("evidence_json") or "[]")
    return row


def list_memory(store, ent: str, *, kind: str | None = None,
                include_nonapproved: bool = True) -> dict:
    """Authoritative view: current approved entries only (latest
    approved version per kind+key). Pending/rejected entries are
    ALWAYS listed separately (governance transparency); set
    include_nonapproved=False to omit them."""
    q = ("SELECT m.* FROM org_memory m WHERE m.enterprise_id=?"
         " AND m.status='approved'")
    params: list = [ent]
    if kind:
        q += " AND m.kind=?"
        params.append(kind)
    q += (" AND NOT EXISTS (SELECT 1 FROM org_memory n WHERE"
          " n.enterprise_id=m.enterprise_id AND n.kind=m.kind"
          " AND n.key=m.key AND n.status='approved'"
          " AND n.version > m.version)")
    rows = store.con.execute(q + " ORDER BY m.kind, m.key",
                             params).fetchall()
    out = [dict(r) for r in rows]
    proposals = []
    if include_nonapproved:
        pr = store.con.execute(
            "SELECT id,kind,key,version,title,status,proposed_by"
            " FROM org_memory WHERE enterprise_id=?"
            " AND status IN ('proposed','rejected') ORDER BY id",
            (ent,)).fetchall()
        proposals = [dict(r) for r in pr]
    for o in out:
        o["body"] = json.loads(o.pop("body_json"))
        o["evidence"] = json.loads(o.pop("evidence_json") or "[]")
    return {"entries": out, "count": len(out),
            "pending_or_rejected": proposals,
            "limitations": [
                "approval identity is a synthetic fixture "
                "('human:<id>'); no production authentication exists "
                "this cycle — do not treat identity strings as "
                "verified persons",
                "memory is authoritative for how the enterprise defines"
                " and decides, NOT as evidence of facts: facts come "
                "from the fabric with their own provenance"]}


def audit_log(store, ent: str, *, limit: int = 50) -> dict:
    rows = store.con.execute(
        "SELECT * FROM org_memory_audit WHERE enterprise_id=?"
        " ORDER BY id DESC LIMIT ?", (ent, limit)).fetchall()
    return {"events": [dict(r) for r in rows],
            "note": "append-only governance trail"}

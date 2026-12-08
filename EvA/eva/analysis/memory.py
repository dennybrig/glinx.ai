"""Persistent analytical memory (CD3-003).

Remembers previously executed analyses as ARTIFACTS without ever
treating historical results as current enterprise knowledge.

Knowledge classes are kept strictly distinct:
  1. AUTHORITATIVE_FACT     - the knowledge fabric (via SOPHiE ops)
  2. HISTORICAL_RESULT      - analytical artifacts (this module)
  3. CONVERSATION_MEMORY    - eva/conversation (working set)
  4. PROCEDURAL_KNOWLEDGE   - skills/registry definitions
  5. USER_ASSERTION         - what a human claimed (not stored here)
  6. HYPOTHESIS             - unverified speculation (never stored)

Reuse rule (governed): an artifact may answer a repeat question ONLY
while its dependency snapshot — everything the computation read, as
reported by SOPHiE's metric_snapshot op — is unchanged, AND the
enterprise scope matches. A changed/missing snapshot means RECOMPUTE;
the stale artifact is marked invalidated and kept as history, never
silently overwritten. Reuse is always disclosed in the answer.

Historical results are labeled with their class so no consumer can
mistake a remembered number for current knowledge.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid

CLASS_HISTORICAL_RESULT = "historical_analytical_result"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts(
  id TEXT PRIMARY KEY,
  enterprise TEXT NOT NULL,
  user TEXT NOT NULL,
  signature TEXT NOT NULL,
  metric TEXT NOT NULL,
  params_json TEXT NOT NULL,
  result_json TEXT NOT NULL,
  evidence_json TEXT,
  snapshot_json TEXT NOT NULL,
  knowledge_class TEXT NOT NULL,
  computed_at TEXT NOT NULL,
  reused_at TEXT,
  reuse_count INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',   -- active|invalidated
  invalidated_at TEXT,
  invalidation_reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_art_sig
  ON artifacts(enterprise, signature, status);
"""


def make_signature(enterprise: str, metric: str,
                   params: dict) -> str:
    canon = json.dumps({"e": enterprise, "m": metric, "p": params},
                       sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:20]


class AnalysisMemory:
    """Artifact store. Does NOT hold enterprise facts; it holds
    results plus the snapshot that justified them."""

    def __init__(self, path):
        self.path = str(path)
        self.con = sqlite3.connect(self.path)
        self.con.executescript(_SCHEMA)
        self.con.commit()

    # -- lookup ------------------------------------------------------------
    def find(self, *, enterprise: str, user: str, metric: str,
             params: dict) -> dict | None:
        """Most recent ACTIVE artifact for exactly this analytical
        question, within one enterprise AND user (authorization scope
        is part of artifact identity)."""
        row = self.con.execute(
            "SELECT id, result_json, evidence_json, snapshot_json,"
            " computed_at, reuse_count FROM artifacts"
            " WHERE enterprise=? AND user=? AND signature=?"
            "   AND status='active'"
            " ORDER BY computed_at DESC LIMIT 1",
            (enterprise, user,
             make_signature(enterprise, metric, params))).fetchone()
        if row is None:
            return None
        return {"id": row[0], "result": json.loads(row[1]),
                "evidence": json.loads(row[2] or "[]"),
                "snapshot": json.loads(row[3]),
                "computed_at": row[4], "reuse_count": row[5],
                "knowledge_class": CLASS_HISTORICAL_RESULT}

    # -- store ---------------------------------------------------------------
    def store(self, *, enterprise: str, user: str, metric: str,
              params: dict, result: dict, snapshot: dict,
              evidence: list | None = None) -> str:
        aid = uuid.uuid4().hex
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.con.execute(
            "INSERT INTO artifacts(id,enterprise,user,signature,metric,"
            "params_json,result_json,evidence_json,snapshot_json,"
            "knowledge_class,computed_at,status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,'active')",
            (aid, enterprise, user,
             make_signature(enterprise, metric, params), metric,
             json.dumps(params, sort_keys=True, ensure_ascii=False),
             json.dumps(result, sort_keys=True, ensure_ascii=False),
             json.dumps(evidence or []),
             json.dumps(snapshot, sort_keys=True),
             CLASS_HISTORICAL_RESULT, now))
        self.con.commit()
        return aid

    def mark_reused(self, aid: str):
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.con.execute(
            "UPDATE artifacts SET reused_at=?, reuse_count=reuse_count+1"
            " WHERE id=?", (now, aid))
        self.con.commit()

    def invalidate(self, aid: str, reason: str):
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.con.execute(
            "UPDATE artifacts SET status='invalidated',"
            " invalidated_at=?, invalidation_reason=? WHERE id=?",
            (now, reason, aid))
        self.con.commit()

    # -- history -----------------------------------------------------------
    def history(self, *, enterprise: str, user: str,
                metric: str | None = None, limit: int = 20) -> list[dict]:
        q = ("SELECT id, metric, params_json, computed_at, status,"
             " reuse_count, invalidation_reason FROM artifacts"
             " WHERE enterprise=? AND user=?")
        args: list = [enterprise, user]
        if metric:
            q += " AND metric=?"
            args.append(metric)
        q += " ORDER BY computed_at DESC LIMIT ?"
        args.append(limit)
        return [{"id": r[0], "metric": r[1],
                 "params": json.loads(r[2]), "computed_at": r[3],
                 "status": r[4], "reuse_count": r[5],
                 "invalidation_reason": r[6],
                 "knowledge_class": CLASS_HISTORICAL_RESULT}
                for r in self.con.execute(q, args)]

    def close(self):
        con = getattr(self, "con", None)
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def analyze(adapter, memory: AnalysisMemory, *, enterprise: str,
            user: str, metric: str, params: dict | None = None,
            allow_reuse: bool = True) -> dict:
    """Governed analytical execution.

    Returns the SOPHiE envelope for the metric plus provenance:
      provenance.reused        True when a validated artifact answered
      provenance.artifact_id   artifact identity
      provenance.revalidate    what was checked
    Never reuses when: different scope, snapshot changed, or revalidation
    itself failed. A recomputation after invalidation keeps the stale
    artifact as history (invalidated, with the reason)."""
    params = params or {}
    stale = (memory.find(enterprise=enterprise, user=user,
                         metric=metric, params=params)
             if allow_reuse else None)
    if stale is not None:
        chk = adapter.call("metric_snapshot", {
            "metric": metric, "compare_snapshot": stale["snapshot"]})
        if (chk.get("status") == "ok"
                and (chk.get("data") or {}).get("valid") is True):
            memory.mark_reused(stale["id"])
            env = dict(stale["result"])
            env["limitations"] = list(env.get("limitations", [])) + [
                f"answer reused from analytical artifact {stale['id'][:8]}"
                f" computed {stale['computed_at']} (class: "
                f"{CLASS_HISTORICAL_RESULT}); dependency snapshot "
                "revalidated against the current fabric before reuse"]
            env.setdefault("provenance", {})["analysis"] = {
                "artifact_id": stale["id"], "reused": True,
                "computed_at": stale["computed_at"],
                "knowledge_class": CLASS_HISTORICAL_RESULT}
            return env
        reason = ("revalidation unavailable: " + str(
            (chk.get("data") or {}).get("error")
            or chk.get("status"))) if chk.get("status") != "ok" else \
            "supporting knowledge changed: " + "; ".join(
                (chk.get("data") or {}).get("reasons", [])[:4])
        memory.invalidate(stale["id"], reason)
    fresh = adapter.call("metric_query",
                         {"metric": metric, **params})
    snap = adapter.call("metric_snapshot", {"metric": metric})
    if (fresh.get("status") in ("ok", "no_data")
            and snap.get("status") == "ok"):
        aid = memory.store(enterprise=enterprise, user=user,
                           metric=metric, params=params,
                           result=fresh,
                           snapshot=snap.get("data") or {},
                           evidence=(fresh.get("provenance") or
                                     {}).get("evidence_ids"))
        fresh.setdefault("provenance", {})["analysis"] = {
            "artifact_id": aid, "reused": False,
            "knowledge_class": CLASS_HISTORICAL_RESULT}
    return fresh

"""Canonical enterprise identity (SOP-005).

Principles enforced here:
- Canonical ids are stable across reprocessing (deterministic derivation).
- Cross-system identifier equivalence is a CONFIG decision (namespace
  group), never an assumption; same id string in different namespace groups
  yields different canonical entities.
- Similar names NEVER merge entities; they only create candidates.
- Every mapping decision is a row that can be revoked (reversible).
- Enterprises are fully separated (every row carries enterprise_id).
"""
from __future__ import annotations

import hashlib
import json
from ..normalization.rules import load_rules, normalize_text


def _norm_id(raw) -> str:
    s, status = normalize_text(str(raw), load_rules())
    if status != "value":
        raise ValueError("empty identifier")
    return " ".join(str(s).split()).upper()


def canonical_key(enterprise_id: str, etype: str, namespace: str,
                  raw_id: str) -> str:
    """Deterministic canonical key: stable across runs for the same inputs."""
    basis = f"{enterprise_id}|{etype}|{namespace}|{_norm_id(raw_id)}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def normalize_name(name: str) -> str:
    """For candidate detection only — never for merging."""
    if name is None:
        return ""
    return " ".join(str(name).lower().split())


class IdentityService:
    def __init__(self, store, enterprise_id: str, namespaces: dict):
        """namespaces: {etype: {"systems": [system,...]}} — systems listed
        together share ONE identifier namespace (explicit config decision).
        Unknown systems get their own namespace (system-local)."""
        self.store = store
        self.ent = enterprise_id
        self.ns = namespaces or {}

    def namespace_for(self, etype: str, system: str) -> str:
        cfg = self.ns.get(etype, {})
        systems = cfg.get("systems", [])
        if system in systems:
            return cfg.get("namespace", f"{etype}-primary")
        return f"{etype}@{system}"

    def resolve_or_create(self, etype: str, raw_id, system: str, *,
                          display_name: str | None = None,
                          run_id: int | None = None,
                          evidence_id: int | None = None) -> int:
        key = canonical_key(self.ent, etype, self.namespace_for(etype, system), raw_id)
        cur = self.store.con
        row = cur.execute(
            "SELECT id FROM entity WHERE enterprise_id=? AND etype=? AND canonical_key=?",
            (self.ent, etype, key)).fetchone()
        now = self.store.now()
        if row:
            ent_id = row["id"]
            cur.execute("UPDATE entity SET updated_at=? WHERE id=?", (now, ent_id))
            if display_name:
                cur.execute(
                    "UPDATE entity SET display_name=COALESCE(display_name,?) WHERE id=?",
                    (display_name, ent_id))
        else:
            c = cur.execute(
                "INSERT INTO entity(enterprise_id,etype,canonical_key,display_name,"
                " status,created_run,first_seen,updated_at)"
                " VALUES(?,?,?,?,'active',?,?,?)",
                (self.ent, etype, key, display_name, run_id, now, now))
            ent_id = c.lastrowid
        # alias (confirmed within namespace rule) — idempotent.
        # NOTE: the decision predicate is REQUIRED for SQLite to use the
        # partial unique index ux_alias_active (perf lesson of SOP-016).
        alias = cur.execute(
            "SELECT id FROM entity_alias WHERE enterprise_id=? AND source_system=?"
            " AND id_type=? AND normalized_value=? AND revoked_at IS NULL"
            " AND decision='confirmed'",
            (self.ent, system, f"{etype}:{self.namespace_for(etype, system)}",
             _norm_id(raw_id))).fetchone()
        if alias is None:
            cur.execute(
                "INSERT INTO entity_alias(entity_id,enterprise_id,source_system,id_type,"
                " raw_value,normalized_value,decision,method,evidence_id,created_at)"
                " VALUES(?,?,?,?,?,?,'confirmed','authoritative_id',?,?)",
                (ent_id, self.ent, system, f"{etype}:{self.namespace_for(etype, system)}",
                 str(raw_id), _norm_id(raw_id), evidence_id, now))
        return ent_id

    def find(self, etype: str, raw_id, system: str) -> int | None:
        key = canonical_key(self.ent, etype, self.namespace_for(etype, system), raw_id)
        row = self.store.con.execute(
            "SELECT id FROM entity WHERE enterprise_id=? AND etype=? AND canonical_key=?",
            (self.ent, etype, key)).fetchone()
        return row["id"] if row else None

    def candidate_from_name(self, etype_a: int, etype_b: int, basis: str,
                            score: float, evidence_id: int | None = None) -> bool:
        """Record a candidate (never auto-merges). True if newly recorded."""
        a, b = sorted([etype_a, etype_b])
        if a == b:
            return False
        try:
            self.store.con.execute(
                "INSERT INTO entity_candidate(enterprise_id,entity_a,entity_b,basis,"
                " score,evidence_id) VALUES(?,?,?,?,?,?)",
                (self.ent, a, b, basis, score, evidence_id))
            return True
        except Exception:
            return False   # UNIQUE duplicate

    def confirm_candidate(self, candidate_id: int) -> int:
        """Explicit merge: entity_a's rows resolve through entity_b.
        Aliases are NOT moved (they record source-system observations);
        resolution follows merged_into. Fully reversible."""
        cur = self.store.con
        cand = cur.execute("SELECT * FROM entity_candidate WHERE id=?",
                           (candidate_id,)).fetchone()
        if not cand or cand["status"] != "candidate":
            raise ValueError("candidate not found/open")
        with cur:
            cur.execute("UPDATE entity_candidate SET status='confirmed', decided_at=?,"
                        " decided_by='supervisor' WHERE id=?",
                        (self.store.now(), candidate_id))
            cur.execute("UPDATE entity SET status='merged_into', merged_into=?,"
                        " updated_at=? WHERE id=?",
                        (cand["entity_b"], self.store.now(), cand["entity_a"]))
        return cand["entity_b"]

    def revert_merge(self, candidate_id: int) -> None:
        cur = self.store.con
        cand = cur.execute("SELECT * FROM entity_candidate WHERE id=?",
                           (candidate_id,)).fetchone()
        if not cand or cand["status"] != "confirmed":
            raise ValueError("no confirmed merge to revert")
        with cur:
            cur.execute("UPDATE entity_candidate SET status='candidate', decided_at=NULL"
                        " WHERE id=?", (candidate_id,))
            cur.execute("UPDATE entity SET status='active', merged_into=NULL WHERE id=?",
                        (cand["entity_a"],))

    def resolve(self, entity_id: int) -> int:
        """Follow merged_into chain to the surviving canonical entity."""
        seen = set()
        cur_id = entity_id
        while True:
            if cur_id in seen:
                raise ValueError("merge cycle")
            seen.add(cur_id)
            row = self.store.con.execute(
                "SELECT status, merged_into FROM entity WHERE id=?",
                (cur_id,)).fetchone()
            if row is None or row["status"] != "merged_into" or not row["merged_into"]:
                return cur_id
            cur_id = row["merged_into"]

    def scan_name_candidates(self, etype: str) -> int:
        """Same normalized display name, different canonical entities →
        candidates for human verification. Never merges."""
        rows = self.store.con.execute(
            "SELECT id, display_name FROM entity WHERE enterprise_id=? AND etype=?"
            " AND status='active' AND display_name IS NOT NULL",
            (self.ent, etype)).fetchall()
        by_name: dict[str, list[int]] = {}
        for r in rows:
            k = normalize_name(r["display_name"])
            if k:
                by_name.setdefault(k, []).append(r["id"])
        added = 0
        for ids in by_name.values():
            ids = sorted(set(ids))
            for i in range(len(ids)):
                for j in range(i + 1, len(ids)):
                    if self.candidate_from_name(ids[i], ids[j],
                                                "normalized_name_equal", 0.60):
                        added += 1
        return added

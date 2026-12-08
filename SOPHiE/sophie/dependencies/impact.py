"""Dependency-aware knowledge maintenance (CD4-005).

Given source files that changed, compute — CONSERVATIVELY — which
derived artifacts could be affected, using real provenance links:

    dataset(rel_path) -> evidence -> facts -> entities
                      -> relationships (evidence_id / dataset_ref)
                      -> candidate reviews, conflicts (winner evidence)
    document(doc_key) -> doc_passage

Where a precise link does not exist the closure widens and says so in
`limitations` — an under-approximation would silently skip real impact.

Invalidation is recorded, never destructive: events land in
invalidation_event; analytical artifacts computed against a SUPERSEDED
knowledge generation are reported stale (their reuse is already gated
at read time by metrics.dependency_snapshot equality — this module
makes the staleness visible and auditable before that gate fires).

Never deletes history, never mutates source data.
"""
from __future__ import annotations

import json

CAP = 50


def _ids(rows, col=0):
    out = [(r[col] if hasattr(r, "keys") else r) for r in rows]
    return {"count": len(out), "items": out[:CAP],
            "truncated": len(out) > CAP}


def current_generation(con) -> int:
    return con.execute(
        "SELECT COALESCE(MAX(generation),0) FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()[0]


def impact_of_paths(store, ent: str, rel_paths: list[str]) -> dict:
    """Conservative impact closure of the given source rel_paths."""
    paths = sorted({p for p in rel_paths if isinstance(p, str) and p})
    if not paths:
        raise ValueError("rel_paths must contain at least one path")
    con = store.con
    ph = ",".join("?" * len(paths))
    limitations = [
        "closure is over-approximated by design: entities are marked"
        " affected if ANY fact touching them cites evidence from an"
        " affected dataset",
        "metrics/answers are NOT pre-marked; their reuse is gated at"
        " read time by dependency-snapshot equality (conservative,"
        " exact-per-metric)",
    ]
    ds = con.execute(
        f"SELECT id, snapshot_id, sha256 FROM dataset WHERE rel_path IN"
        f" ({ph})", paths).fetchall()
    ds_ids = [r["id"] for r in ds]
    dph = ",".join("?" * len(ds_ids))
    ev_cond = f"dataset_id IN ({dph}) OR" if ds_ids else ""
    ev_args = (ds_ids + paths) if ds_ids else paths
    ev = con.execute(
        f"SELECT id FROM evidence WHERE {ev_cond} rel_path IN ({ph})",
        ev_args).fetchall()
    ev_ids = [r["id"] for r in ev]
    eph = ",".join("?" * len(ev_ids))
    facts = con.execute(
        f"SELECT entity_id FROM fact WHERE provenance_id IN ({eph})"
        f" AND enterprise_id=?", ev_ids + [ent]).fetchall() if ev_ids \
        else []
    facts_n = len(facts)
    ent_from_facts = {r["entity_id"] for r in facts}
    rel_cond = f"evidence_id IN ({eph}) OR" if ev_ids else ""
    rel_args = (ev_ids + paths + [ent]) if ev_ids else (paths + [ent])
    rels = con.execute(
        f"SELECT id, status FROM relationship WHERE ({rel_cond}"
        f" dataset_ref IN ({ph})) AND enterprise_id=?",
        rel_args).fetchall()
    cand = [r for r in rels if r["status"] == "candidate"]
    conflicts = con.execute(
        f"SELECT id FROM conflict_resolution WHERE winner_evidence_id"
        f" IN ({eph})", ev_ids).fetchall() if ev_ids else []
    # entity endpoints of affected relationships widen the entity set
    ent_ids = set(ent_from_facts)
    for r in rels:
        row = con.execute("SELECT src_entity, dst_entity FROM relationship"
                          " WHERE id=?", (r["id"],)).fetchone()
        if row:
            ent_ids.update((row["src_entity"], row["dst_entity"]))
    docs = con.execute(
        f"SELECT id FROM document WHERE doc_key IN ({ph})"
        " AND enterprise_id=?", paths + [ent]).fetchall()
    passages = con.execute(
        f"SELECT id FROM doc_passage WHERE document_id IN"
        f" ({','.join('?' * len(docs))})",
        [r["id"] for r in docs]).fetchall() if docs else []
    # EvA analytical artifacts: exact path linkage is not stored in
    # snapshots (digests are), so staleness is generation-based below
    stale_artifacts = stale_artifacts_active(store, ent)
    return {
        "paths": paths,
        "datasets": {"count": len(ds_ids),
                     "snapshots": sorted({r["snapshot_id"] for r in ds})},
        "evidence": _ids(ev),
        "facts_current": facts_n,
        "entities": _ids(sorted(ent_ids)),
        "relationships": _ids([r["id"] for r in rels]),
        "candidates": _ids([r["id"] for r in cand]),
        "conflicts": _ids([r["id"] for r in conflicts]),
        "documents": _ids([r["id"] for r in docs]),
        "passages": _ids([r["id"] for r in passages]),
        "stale_analytical_artifacts": stale_artifacts,
        "limitations": limitations,
    }


def stale_artifacts_active(store, ent: str) -> dict:
    """ACTIVE EvA analytical artifacts computed against a superseded
    generation. Feature-detected: fabric without the EvA artifacts
    table reports 0 and says why."""
    has = store.con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='artifacts'").fetchone()
    if not has:
        return {"count": 0, "items": [], "truncated": False,
                "note": "no analytical-artifact store attached to this"
                        " fabric"}
    gen = current_generation(store.con)
    rows = store.con.execute(
        "SELECT id, metric, snapshot_json FROM artifacts WHERE"
        " enterprise=? AND status='active'", (ent,)).fetchall()
    stale = []
    for r in rows:
        try:
            snap = json.loads(r["snapshot_json"])
        except (TypeError, ValueError):
            stale.append({"id": r["id"], "metric": r["metric"],
                          "reason": "unparsable snapshot"})
            continue
        ag = snap.get("generation")
        if ag is None or int(ag) < gen:
            stale.append({"id": r["id"], "metric": r["metric"],
                          "artifact_generation": ag,
                          "current_generation": gen})
    out = {"count": len(stale), "items": stale[:CAP],
           "truncated": len(stale) > CAP}
    return out


def invalidate_for_paths(store, ent: str, rel_paths: list[str], *,
                         actor: str) -> dict:
    """Record an invalidation event + flip stale active artifacts to
    invalidated (non-destructive: history rows stay)."""
    if not (isinstance(actor, str) and actor.strip()):
        raise ValueError("actor is mandatory; invalidation is never"
                         " anonymous")
    impact = impact_of_paths(store, ent, rel_paths)
    gen = current_generation(store.con)
    with store.con:
        store.con.execute(
            "INSERT INTO invalidation_event(enterprise_id,cause,"
            "paths_json,detail_json,generation,actor,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (ent, "source_change", json.dumps(sorted(set(rel_paths))),
             json.dumps({k: impact[k] for k in
                         ("datasets", "facts_current", "entities",
                          "relationships", "candidates", "documents")}),
             gen, actor.strip(), store.now()))
    invalidated = 0
    has = store.con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='artifacts'").fetchone()
    if has:
        ids = [s["id"] for s in impact["stale_analytical_artifacts"]
               ["items"]]
        for aid in ids:
            store.con.execute(
                "UPDATE artifacts SET status='invalidated',"
                " invalidated_at=?, invalidation_reason=?"
                " WHERE id=? AND status='active'",
                (store.now(),
                 "source_change invalidation event"
                 f" at generation {gen}", aid))
            invalidated += 1
    return {"recorded": True, "generation": gen,
            "artifacts_invalidated": invalidated,
            "impact": impact}

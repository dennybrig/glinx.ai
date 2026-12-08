"""Longitudinal knowledge-generation comparison (CD4-009).

Reconstructs the point-in-time knowledge state of committed build
generations from generation stamps and the comparison explains changes
in terms the mission demands:

  NEW BUSINESS ACTIVITY     effective date beyond what generation A
                            already covered
  LATE-ARRIVING HISTORY     effective date at/below A's coverage
                            horizon — newly DISCOVERED, not newly
                            OCCURRING (never reported as a new event)
  VALUE CHANGE              a current value replaced by a different one
  RETRACTION                knowledge no longer reconfirmed by sources
  COVERAGE CHANGE           deliveries applied between the generations

Where the cause cannot be established (no business-effective date),
the change is classified 'cause_unknown' — never guessed.

Point-in-time visibility rule:
  fact visible at g  iff  created<=g AND
    current   -> not retracted at/before g
    superseded-> superseding row's generation > g
    retracted -> retracted_at_generation > g  (legacy retracts with no
                 stamp are invisible and disclosed)
"""
from __future__ import annotations

import json
import re

from ..storage.db import Store  # noqa: F401 (typing)

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}")
VALUE_CHANGE_CAP = 50


class LongitudinalError(ValueError):
    pass


class InsufficientGenerations(LongitudinalError):
    """Fewer than two committed generations: absence of a comparable
    pair is a complete answer (no_data), not a caller error."""


def _committed(store):
    return [r["generation"] for r in store.con.execute(
        "SELECT generation FROM knowledge_generation WHERE"
        " stage='build' AND status='committed' ORDER BY"
        " generation")]


def _visible_facts(store, ent, g):
    """(entity_id, attr) -> row at point g."""
    rows = store.con.execute(
        "SELECT f.entity_id ent, f.attr attr, f.value_json v,"
        " f.effective_from eff, f.provenance_id prov, f.generation"
        " g_create FROM fact f WHERE f.enterprise_id=? AND"
        " f.generation<=? AND ("
        "  (f.status='current' AND (f.retracted_at_generation IS"
        "     NULL OR f.retracted_at_generation > ?))"
        "  OR (f.status='superseded' AND EXISTS (SELECT 1 FROM fact n"
        "       WHERE n.supersedes_id=f.id AND n.generation > ?))"
        "  OR (f.status='retracted' AND"
        "       f.retracted_at_generation IS NOT NULL AND"
        "       f.retracted_at_generation > ?))",
        (ent, g, g, g, g)).fetchall()
    return {(r["ent"], r["attr"]): r for r in rows}


def _iso(v):
    if v is None:
        return None
    s = str(v)[:10]
    return s if _ISO.match(s) else None


def _rec(store, ent_id):
    return store.con.execute(
        "SELECT COALESCE((SELECT MIN(a.normalized_value) FROM"
        " entity_alias a WHERE a.entity_id=e.id AND"
        " a.decision='confirmed'), e.canonical_key) rec, e.etype"
        " FROM entity e WHERE e.id=?", (ent_id,)).fetchone()


def generations_list(store, ent: str) -> dict:
    out = []
    for g in _committed(store):
        row = store.con.execute(
            "SELECT kg.started_at, kg.committed_at, kg.stats_json"
            " FROM knowledge_generation kg WHERE kg.stage='build' AND"
            " kg.generation=?", (g,)).fetchone()
        facts_added = store.con.execute(
            "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
            " AND generation=?", (ent, g)).fetchone()[0]
        facts_retracted = store.con.execute(
            "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
            " AND retracted_at_generation=?", (ent, g)).fetchone()[0]
        rels_added = store.con.execute(
            "SELECT COUNT(*) FROM relationship WHERE enterprise_id=?"
            " AND generation=?", (ent, g)).fetchone()[0]
        deliveries = store.con.execute(
            "SELECT source_key, delivery_id, kind, status FROM"
            " sync_delivery WHERE enterprise_id=? AND generation=?"
            " ORDER BY source_key, seq", (ent, g)).fetchall()
        out.append({"generation": g, "started_at":
                    row["started_at"], "committed_at":
                    row["committed_at"], "facts_created":
                    facts_added, "facts_retracted": facts_retracted,
                    "relationships_created": rels_added,
                    "deliveries": [dict(d) for d in deliveries]})
    return {"generations": out, "count": len(out)}


def compare(store, ent: str, generation_a: int | None = None,
            generation_b: int | None = None,
            limit: int = VALUE_CHANGE_CAP) -> dict:
    gens = _committed(store)
    if len(gens) < 2:
        raise InsufficientGenerations(
            "at least two committed knowledge generations are"
            " required to compare; synchronize a new delivery first"
            f" (committed: {gens})")
    a = generation_a if generation_a is not None else gens[-2]
    b = generation_b if generation_b is not None else gens[-1]
    for g in (a, b):
        if g not in gens:
            raise LongitudinalError(
                f"generation {g} is not a committed build generation"
                f" (committed: {gens})")
    if not (a < b):
        raise LongitudinalError("generation_a must precede"
                                " generation_b")
    vis_a = _visible_facts(store, ent, a)
    vis_b = _visible_facts(store, ent, b)
    keys_a, keys_b = set(vis_a), set(vis_b)
    added_keys = keys_b - keys_a
    removed_keys = keys_a - keys_b
    changed_keys = {k for k in keys_a & keys_b
                    if vis_a[k]["v"] != vis_b[k]["v"]}

    horizons = [h for h in (_iso(vis_a[k]["eff"]) for k in keys_a)
                if h]
    horizon_a = max(horizons) if horizons else None

    classification = {"new_business_activity": 0,
                      "late_arriving_history": 0,
                      "cause_unknown": 0}
    evidence: list[int] = []
    added_detail = []
    for k in sorted(added_keys):
        r = vis_b[k]
        eff = _iso(r["eff"])
        if horizon_a is None or eff is None:
            cls = "cause_unknown"
        elif eff > horizon_a:
            cls = "new_business_activity"
        else:
            cls = "late_arriving_history"
        classification[cls] += 1
        if r["prov"]:
            evidence.append(r["prov"])
        if len(added_detail) < limit:
            rec = _rec(store, k[0])
            added_detail.append({"record": rec["rec"],
                                 "entity_type": rec["etype"],
                                 "attr": k[1],
                                 "effective_from": eff,
                                 "classification": cls})

    value_changes = []
    for k in sorted(changed_keys):
        if len(value_changes) >= limit:
            break
        rec = _rec(store, k[0])
        value_changes.append({"record": rec["rec"],
                              "entity_type": rec["etype"],
                              "attr": k[1],
                              "value_at_a": json.loads(vis_a[k]["v"])
                              if vis_a[k]["v"] else None,
                              "value_at_b": json.loads(vis_b[k]["v"])
                              if vis_b[k]["v"] else None})
    removed_detail = []
    for k in sorted(removed_keys):
        if len(removed_detail) >= limit:
            break
        rec = _rec(store, k[0])
        removed_detail.append({"record": rec["rec"],
                               "entity_type": rec["etype"],
                               "attr": k[1]})

    rels_added = store.con.execute(
        "SELECT r.rel_type, COUNT(*) n FROM relationship r WHERE"
        " r.enterprise_id=? AND r.generation>? AND r.generation<=?"
        " AND r.status IN ('verified','candidate') GROUP BY 1",
        (ent, a, b)).fetchall()
    rels_removed = store.con.execute(
        "SELECT r.rel_type, COUNT(*) n FROM relationship r WHERE"
        " r.enterprise_id=? AND r.retracted_at_generation>? AND"
        " r.retracted_at_generation<=? GROUP BY 1",
        (ent, a, b)).fetchall()
    deliveries = store.con.execute(
        "SELECT source_key, delivery_id, kind, status FROM"
        " sync_delivery WHERE enterprise_id=? AND generation>? AND"
        " generation<=? ORDER BY source_key, seq",
        (ent, a, b)).fetchall()

    ents_a = {k[0] for k in keys_a}
    ents_b = {k[0] for k in keys_b}

    legacy = store.con.execute(
        "SELECT COUNT(*) FROM fact WHERE enterprise_id=? AND"
        " status='retracted' AND retracted_at_generation IS NULL",
        (ent,)).fetchone()[0]
    limitations = [
        "classification uses each fact's business-effective date"
        " against generation A's coverage horizon; facts without an"
        " effective date are 'cause_unknown', never guessed",
        "late-arriving history is newly DISCOVERED information, not a"
        " newly occurring business event",
        "coverage changes (sources added/removed, mapping edits)"
        " accompany every comparison: deltas may reflect coverage,"
        " not business activity — check 'deliveries' and 'horizon_a'",
    ]
    if legacy:
        limitations.append(
            f"{legacy} historical retracts predate retraction timing"
            " (v10) and are invisible in reconstructions")

    return {"generation_a": a, "generation_b": b,
            "committed_generations": gens,
            "horizon_a": horizon_a,
            "facts": {"visible_a": len(keys_a),
                      "visible_b": len(keys_b),
                      "added": len(added_keys),
                      "removed_retracted": len(removed_keys),
                      "changed": len(changed_keys)},
            "entities": {"visible_a": len(ents_a),
                         "visible_b": len(ents_b),
                         "newly_visible": len(ents_b - ents_a),
                         "no_longer_visible": len(ents_a - ents_b)},
            "relationships": {
                "added": [dict(r) for r in rels_added],
                "removed": [dict(r) for r in rels_removed]},
            "classification": classification,
            "added_detail": added_detail,
            "value_changes": value_changes,
            "removed_detail": removed_detail,
            "deliveries": [dict(d) for d in deliveries],
            "evidence_ids": sorted(set(evidence))[:limit],
            "limitations": limitations}

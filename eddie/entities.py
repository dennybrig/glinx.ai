"""Entity and relationship discovery (pre-knowledge-graph preparation).

Entities come from adapter hints (key columns, tables). Candidate
relationships are derived from (a) shared identifier values across files
and (b) shared column-schema signatures.

Evidence discipline (EDD-008):
  * Relationships are COMPUTED ON CANONICAL CONTENT IDENTITIES (EDD-006):
    exact duplicate copies never inflate counts or create redundant
    duplicate-derived relationships.
  * A shared identifier means two datasets REFERENCE THE SAME entity
    (shared_entity_reference). It does NOT mean the rows correspond
    1:1 (e.g. a purchase order matching a sales order on product id is
    NOT a direct PO<->SO link). Only near-complete schema+key overlap is
    reported as a candidate_join, clearly labeled as needing verification.
  * Scores are bounded heuristics (max 0.85), never presented as
    calibrated probabilities. Each relationship carries its justification,
    distinct-value counts, coverage, and sampling limitations.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict

from .db import DataStore
from .sensitive import PATTERNS, _luhn_ok

MAX_VALUE_FILES = 24       # files considered per shared identifier value
MAX_RELATIONSHIPS = 2000
MIN_SCHEMA_COLS = 3
MAX_EXAMPLES = 8


def _mask_if_sensitive(value: str) -> str:
    """Never place a value that matches a sensitive pattern into report
    evidence (identifier examples are usually order numbers etc.)."""
    v = str(value)
    for name, rx in PATTERNS.items():
        if name in ("phone_mx",):   # too generic for id-like strings
            continue
        m = rx.search(v)
        if m and (name != "credit_card" or _luhn_ok(v)):
            return v[:2] + "***"
    return v


def discover(store: DataStore, scan_id: int, progress=None) -> dict:
    progress = progress or (lambda m: print(m, file=sys.stderr))

    # ---- canonical identity map: file_id -> canonical file id
    def canon(fid: int) -> int:
        return store.canonical_id(scan_id, fid)

    # ---- entity summary (mentions vs unique values)
    ent_by_value: dict[tuple[str, str], set[int]] = defaultdict(set)
    file_values: dict[int, dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set))
    mentions = 0
    for row in store.query(
            "SELECT etype,value,file_id FROM entities "
            "WHERE scan_id=? AND value IS NOT NULL AND value<>''",
            (scan_id,)):
        if row["file_id"] is None:
            continue
        c = canon(int(row["file_id"]))
        val = str(row["value"]).strip().lower()
        ent_by_value[(row["etype"], val)].add(c)
        file_values[c][row["etype"]].add(val)
        mentions += 1
    unique_entities = len(ent_by_value)
    type_totals = {r["etype"]: int(r["n"]) for r in store.query(
        "SELECT etype, COUNT(DISTINCT value) n FROM entities "
        "WHERE scan_id=? GROUP BY etype", (scan_id,))}

    # ---- relationships from shared identifier values (canonical files)
    pair_shared: dict[tuple[int, int], dict] = {}
    for (etype, value), canon_ids in ent_by_value.items():
        ids = sorted(canon_ids)[:MAX_VALUE_FILES]
        if len(ids) < 2:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                key = (ids[i], ids[j])
                d = pair_shared.setdefault(
                    key, {"by_type": defaultdict(set), "examples": []})
                d["by_type"][etype].add(value)
                if len(d["examples"]) < MAX_EXAMPLES:
                    d["examples"].append(
                        f"{etype}={_mask_if_sensitive(value)}")

    rel_rows = []
    pair_meta: dict[tuple[int, int], dict] = {}
    for (fa, fb), d in sorted(pair_shared.items(),
                              key=lambda kv: -sum(len(v) for v in
                                                  kv[1]["by_type"].values())):
        shared_by_type = {t: len(vs) for t, vs in sorted(d["by_type"].items())}
        shared_total = sum(shared_by_type.values())
        if shared_total < 2:
            continue   # a single shared value is too weak on its own
        ua = sum(len(v) for v in file_values[fa].values())
        ub = sum(len(v) for v in file_values[fb].values())
        denom = min(ua, ub) or 1
        coverage = round(shared_total / denom, 3)
        # bounded heuristic confidence, never 1.0, never a probability
        score = round(min(0.85, 0.30 + 0.25 * min(coverage, 1.0)
                          + 0.05 * min(shared_total, 6)), 3)
        if ua and ub and shared_total == ua == ub:
            cardinality = "identical identifier sets (1:1 candidate)"
        elif shared_total >= max(ua, ub) * 0.6:
            cardinality = "heavy overlap (likely same entity population)"
        else:
            cardinality = "partial overlap (N:M shared references)"
        detail = {
            "kind": "shared_entity_reference",
            "shared_values_by_type": shared_by_type,
            "shared_values_total": shared_total,
            "distinct_values_file_a": ua,
            "distinct_values_file_b": ub,
            "coverage_of_smaller_side": coverage,
            "cardinality_hint": cardinality,
            "confidence_basis": (
                f"{shared_total} distinct identifier values shared "
                f"({coverage:.0%} of the smaller file's identifier set); "
                f"shared references do NOT imply row-level correspondence"),
            "sampling_limit": (
                f"max {MAX_VALUE_FILES} files and limited values per "
                f"identifier considered; counts are lower bounds"),
            "examples_masked": d["examples"],
        }
        pair_meta[(fa, fb)] = detail
        rel_rows.append((scan_id, fa, fb, "shared_ids", score,
                         json.dumps(detail)))

    # ---- relationships from shared column-schema signatures
    schemas: dict[int, set[str]] = {}
    for frow, payload in store.inspections_for(scan_id):
        c = canon(int(frow["id"]))
        cols = payload.get("columns")
        if not cols and payload.get("sheets"):
            cols = (payload["sheets"][0].get("columns")
                    if payload["sheets"] else None)
        if cols:
            names = {str(x.get("name", "")).lower() for x in cols if x.get("name")}
            if len(names) >= MIN_SCHEMA_COLS:
                schemas.setdefault(c, set()).update(names)
    pair_schema: dict[tuple[int, int], set[str]] = defaultdict(set)
    files = sorted(schemas)
    for i in range(len(files)):
        for j in range(i + 1, len(files)):
            inter = schemas[files[i]] & schemas[files[j]]
            if len(inter) >= MIN_SCHEMA_COLS:
                pair_schema[(files[i], files[j])] = inter
    extra = 0
    for (fa, fb), inter in sorted(pair_schema.items(),
                                  key=lambda kv: -len(kv[1])):
        da, db_ = len(schemas[fa]), len(schemas[fb])
        cov = len(inter) / min(da, db_)
        if (fa, fb) in pair_meta:
            # already related by values: upgrade label to join candidate
            for idx, r in enumerate(rel_rows):
                if r[1] == fa and r[2] == fb and r[3] == "shared_ids":
                    d = pair_meta[(fa, fb)]
                    if cov >= 0.8:
                        d["kind"] = "candidate_join"
                    d["schema_overlap"] = {
                        "shared_columns": sorted(inter)[:20],
                        "coverage": round(cov, 3)}
                    d["confidence_basis"] += (
                        f"; schema overlap {cov:.0%} — "
                        "candidate join key set, VERIFY before use")
                    rel_rows[idx] = (scan_id, fa, fb, "shared_ids", r[4],
                                     json.dumps(d))
            continue
        kind = "candidate_join" if cov >= 0.8 else "shared_entity_reference"
        detail = {
            "kind": kind,
            "shared_columns": sorted(inter)[:20],
            "shared_column_count": len(inter),
            "confidence_basis": (
                f"{len(inter)} shared column names "
                f"({cov:.0%} of the narrower schema) — structural "
                "similarity only, no value evidence"),
            "limitations": "column-name overlap does not prove the tables "
                           "are joinable or that rows correspond",
        }
        score = round(min(0.7, 0.3 + 0.05 * len(inter)), 3)
        rel_rows.append((scan_id, fa, fb, "shared_schema", score,
                         json.dumps(detail)))
        extra += 1
        if extra >= MAX_RELATIONSHIPS // 2:
            break
    if rel_rows:
        store.add_relationships(rel_rows)
    progress(f"[eddie] entity/relationship discovery: "
             f"{mentions} mentions / {unique_entities} unique entities, "
             f"{len(rel_rows)} candidate relationships (canonical files)")
    return {"entity_mentions": mentions,
            "unique_entities": unique_entities,
            "entity_types": {k: v for k, v in sorted(type_totals.items())},
            "relationships": len(rel_rows),
            "candidate_joins": sum(
                1 for r in rel_rows
                if json.loads(r[5])["kind"] == "candidate_join")}

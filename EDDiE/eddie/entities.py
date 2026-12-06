"""Entity summary + scalable relationship discovery (EDD-019/021).

NO exhaustive pairwise file comparison. Candidate pairs are generated
exclusively from inverted indexes:

  * identifier index: (etype, value) -> posting list of canonical files
  * schema index:     column name   -> posting list of canonical files

Non-discriminative keys are suppressed BEFORE pair expansion: a value
(or column name) appearing in more than `generic_*_frac` of eligible
files (e.g. `id`, `name`, `fecha`, status codes) cannot establish a
relationship and is counted as `generic_suppressed_*` instead of being
expanded. Posting lists longer than `max_posting_list` are also treated
as generic. Pair expansion is bounded by `max_candidate_pairs`;
emitted relationships are bounded by `max_relationships`. Exceeding any
budget produces an explicit `completed_partial` stage with a coverage
statement - results are never silently discarded.

Relationship semantics (EDD-021) - three explicit kinds:
  structural_similarity   shared non-generic column names, NO identifier
                          value evidence. Does NOT establish shared
                          entity identity, is NEVER labeled a join.
  shared_entity_reference >= MIN_VALUE_SHARED identifier values shared
                          across canonical files.
  candidate_join          shared identifiers PLUS >= JOIN_MIN_SCHEMA
                          shared non-generic columns (compatible key
                          context). Still requires human verification.
Cardinality: reported as 'unknown' unless explicit uniqueness and
multiplicity evidence exists (identical sets of DISTINCT identifiers
never prove 1:1 rows).

Relationship rows are published atomically via generation commit
(EDD-022) on canonical content identities (EDD-006).
"""
from __future__ import annotations

import heapq
import json
import sys
import time
from collections import defaultdict

from .config import ScanOptions
from .db import DataStore
from .sensitive import scrub_text

REL_DEFAULTS = {
    "max_candidate_pairs": 250_000,   # global bound on expanded pairs
    "max_relationships": 2_000,       # global bound on emitted rows
    "max_posting_list": 200,          # longer posting lists -> generic
    "generic_value_frac": 0.25,       # value in >=25% of files: no signal
    "generic_column_frac": 0.25,      # column in >=25% of files: no signal
    "min_value_shared": 2,            # >=2 shared identifier values
    "min_schema_cols": 3,             # >=3 shared non-generic columns
    "join_min_schema": 2,             # schema evidence for candidate_join
    "time_budget_s": 120.0,
}
MAX_EXAMPLES = 8


def merged_limits(opt: ScanOptions | None,
                  overrides: dict | None = None) -> dict:
    lim = dict(REL_DEFAULTS)
    if opt is not None:
        lim.update(getattr(opt, "rel_limits", None) or {})
    lim.update(overrides or {})
    return lim


def discover(store: DataStore, scan_id: int, progress=None,
             limits: dict | None = None,
             policy_hash: str | None = None) -> dict:
    progress = progress or (lambda m: print(m, file=sys.stderr))
    lim = merged_limits(None, limits)
    t0 = time.monotonic()
    budget_hit: list[str] = []

    def time_up() -> bool:
        if time.monotonic() - t0 > lim["time_budget_s"]:
            budget_hit.append("time_budget_s")
            return True
        return False

    # ---- canonical identity map (single query)
    canon_of: dict[int, int] = {}
    for r in store.query(
            "SELECT f.id id, COALESCE(c.canonical_file_id, f.id) c "
            "FROM files f LEFT JOIN contents c ON c.content_id=f.content_id "
            "WHERE f.scan_id=? AND f.kind='file' AND f.status<>'gone'",
            (scan_id,)):
        canon_of[int(r["id"])] = int(r["c"])
    eligible = max(len(set(canon_of.values())), 1)

    # ---- current entity rows (generation-aware; hints are gen 0)
    cgen_ent = store.current_gen(scan_id, "entities")
    rows = store.query(
        "SELECT etype, value, file_id FROM entities WHERE scan_id=? "
        "AND value IS NOT NULL AND value<>'' "
        "AND (gen IS NULL OR gen=0 OR gen=?)",
        (scan_id, cgen_ent or 0))
    mentions = len(rows)

    ent_by_value: dict[tuple[str, str], set[int]] = defaultdict(set)
    file_values: dict[int, dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set))
    for row in rows:
        fid = row["file_id"]
        if fid is None:
            continue
        c = canon_of.get(int(fid))
        if c is None:          # file removed/gone: never relate from it
            continue
        val = str(row["value"]).strip().lower()
        ent_by_value[(row["etype"], val)].add(c)
        file_values[c][row["etype"]].add(val)
    unique_entities = len(ent_by_value)
    type_totals = {r["etype"]: int(r["n"]) for r in store.query(
        "SELECT etype, COUNT(DISTINCT value) n FROM entities "
        "WHERE scan_id=? GROUP BY etype", (scan_id,))}

    # ---- identifier inverted index with generic suppression
    # a value/column shared by exactly 2 canonical files is the
    # strongest possible pairwise evidence; "generic" must never mean
    # more than 2 (otherwise 2-file corpora can never relate at all)
    value_generic_floor = max(2, int(lim["generic_value_frac"] * eligible))
    generic_values = 0
    pair_shared: dict[tuple[int, int], dict] = {}
    pairs_expanded = 0
    # deterministic order: rare values first (best pairs within budget)
    ordered = sorted(ent_by_value.items(),
                     key=lambda kv: (len(kv[1]), kv[0][0], kv[0][1]))
    for (etype, value), canon_ids in ordered:
        n = len(canon_ids)
        if n < 2:
            continue
        if n > value_generic_floor or n > lim["max_posting_list"]:
            generic_values += 1
            continue
        if pairs_expanded + n * (n - 1) // 2 > lim["max_candidate_pairs"]:
            budget_hit.append("max_candidate_pairs")
            break
        ids = sorted(canon_ids)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                d = pair_shared.setdefault(
                    (ids[i], ids[j]),
                    {"by_type": defaultdict(int), "examples": []})
                d["by_type"][etype] += 1
                if len(d["examples"]) < MAX_EXAMPLES:
                    d["examples"].append(f"{etype}={scrub_text(value)[:48]}")
                pairs_expanded += 1

    # ---- schema inverted index (columns -> canonical files)
    schemas: dict[int, set[str]] = {}
    rows_est: dict[int, int] = {}
    for frow, payload in store.inspections_for(scan_id):
        c = canon_of.get(int(frow["id"]))
        if c is None:
            continue
        cols = payload.get("columns")
        if not cols and payload.get("sheets"):
            cols = (payload["sheets"][0].get("columns")
                    if payload["sheets"] else None)
        if cols:
            names = {str(x.get("name", "")).lower()
                     for x in cols if x.get("name")}
            if names:
                schemas.setdefault(c, set()).update(names)
        re_ = payload.get("rows_estimate") or payload.get("rows")
        if isinstance(re_, int):
            rows_est[c] = max(rows_est.get(c, 0), re_)

    col_files: dict[str, set[int]] = defaultdict(set)
    for c, names in schemas.items():
        for col in names:
            col_files[col].add(c)
    col_generic_floor = max(2, int(lim["generic_column_frac"] * eligible))
    generic_columns = sum(
        1 for files in col_files.values()
        if len(files) > col_generic_floor)
    pair_schema: dict[tuple[int, int], dict] = {}
    schema_pairs_expanded = 0
    col_ordered = sorted(((col, fs) for col, fs in col_files.items()
                          if len(fs) >= 2
                          and len(fs) <= col_generic_floor
                          and len(fs) <= lim["max_posting_list"]),
                         key=lambda kv: (len(kv[1]), kv[0]))
    for col, fs in col_ordered:
        ids = sorted(fs)
        if (schema_pairs_expanded + len(ids) * (len(ids) - 1) // 2
                > lim["max_candidate_pairs"]):
            budget_hit.append("max_candidate_pairs(schema)")
            break
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                d = pair_schema.setdefault(
                    (ids[i], ids[j]),
                    {"cols": set(), "generic_stripped": True})
                d["cols"].add(col)
                schema_pairs_expanded += 1

    # ---- score, classify semantics, bound output
    rel_rows = []
    stats_pairs = []
    for key, d in pair_shared.items():
        shared_by_type = dict(sorted(d["by_type"].items()))
        shared_total = sum(shared_by_type.values())
        if shared_total < lim["min_value_shared"]:
            continue
        fa, fb = key
        ua = sum(len(v) for v in file_values[fa].values())
        ub = sum(len(v) for v in file_values[fb].values())
        denom = min(ua, ub) or 1
        coverage = round(shared_total / denom, 3)
        sc = pair_schema.get(key)
        shared_cols = sc["cols"] if sc else set()
        if len(shared_cols) >= lim["join_min_schema"]:
            kind = "candidate_join"
        else:
            kind = "shared_entity_reference"
        score = round(min(0.85, 0.30 + 0.25 * min(coverage, 1.0)
                          + 0.05 * min(shared_total, 6)
                          + (0.05 if kind == "candidate_join" else 0)), 3)
        # cardinality: UNKNOWN without uniqueness+multiplicity evidence
        ra, rb = rows_est.get(fa), rows_est.get(fb)
        if (ra and rb and ra == ua and rb == ub
                and shared_total == ua == ub):
            cardinality = "possible_1:1 (inferred from sample counts; " \
                          "row-level uniqueness NOT verified)"
        else:
            cardinality = "unknown (no row-level uniqueness/multiplicity " \
                          "evidence; distinct-value overlap never proves " \
                          "1:1 cardinality)"
        detail = {
            "kind": kind,
            "shared_values_by_type": shared_by_type,
            "shared_values_total": shared_total,
            "distinct_values_file_a": ua,
            "distinct_values_file_b": ub,
            "coverage_of_smaller_side": coverage,
            "cardinality": cardinality,
            "schema_overlap": {
                "shared_columns": sorted(shared_cols)[:20],
                "shared_column_count": len(shared_cols)},
            "confidence_basis": (
                f"{shared_total} protected identifier values shared "
                f"({coverage:.0%} of the smaller file's identifier set); "
                "shared references do NOT imply row-level correspondence"
                + ("; candidate join requires compatible key columns - "
                   "VERIFY before use"
                   if kind == "candidate_join" else "")),
            "limitations": (
                "identifier values are protected (pseudonyms/business "
                "ids); sampled data only; generic identifiers suppressed"),
            "examples_protected": d["examples"],
        }
        stats_pairs.append((score, shared_total, key, detail))

    for key, sc in pair_schema.items():
        if key in pair_shared:
            continue          # already emitted with identifier evidence
        nshared = len(sc["cols"])
        if nshared < lim["min_schema_cols"]:
            continue
        fa, fb = key
        da, db_ = len(schemas.get(fa, set())), len(schemas.get(fb, set()))
        cov = nshared / min(da, db_) if min(da, db_) else 0
        detail = {
            "kind": "structural_similarity",
            "shared_columns": sorted(sc["cols"])[:20],
            "shared_column_count": nshared,
            "schema_coverage": round(cov, 3),
            "confidence_basis": (
                f"{nshared} shared non-generic column names "
                f"({cov:.0%} of the narrower schema) - structural "
                "similarity only"),
            "limitations": (
                "structural similarity alone does NOT establish shared "
                "entity identity or joinability; generic columns "
                "(id/name/fecha/...) were excluded; no identifier "
                "value evidence present"),
            "cardinality": "unknown",
        }
        stats_pairs.append((round(min(0.55, 0.25 + 0.03 * nshared), 3),
                            nshared, key, detail))

    # deterministic top-N selection under the relationship budget
    n_candidates = len(stats_pairs)
    if n_candidates > lim["max_relationships"]:
        budget_hit.append("max_relationships")
    for score, nsh, (fa, fb), detail in heapq.nlargest(
            lim["max_relationships"],
            stats_pairs,
            key=lambda t: (t[0], t[1], t[2])):
        basis = detail["kind"]  # EDD-021: basis is the explicit kind
        rel_rows.append((scan_id, fa, fb, basis, score,
                         json.dumps(detail)))

    # ---- atomic publication (EDD-022)
    gen = store.gen_begin(scan_id, "entities")
    status = "completed_partial" if budget_hit else "completed"
    stats = {
        "entity_mentions": mentions,
        "unique_entities": unique_entities,
        "entity_types": {k: v for k, v in sorted(type_totals.items())},
        "relationships": len(rel_rows),
        "kinds": {
            k: sum(1 for r in rel_rows
                   if json.loads(r[5])["kind"] == k)
            for k in ("structural_similarity", "shared_entity_reference",
                      "candidate_join")},
        "candidate_joins": None,  # filled below from kinds
        "index_stats": {
            "indexed_values": len(ent_by_value),
            "indexed_columns": len(col_files),
            "generic_suppressed_values": generic_values,
            "generic_suppressed_columns": generic_columns,
            "pairs_expanded_values": pairs_expanded,
            "pairs_expanded_schema": schema_pairs_expanded,
            "candidate_pairs": n_candidates,
            "eligible_canonical_files": eligible,
        },
        "coverage": {
            "complete": not budget_hit,
            "budget_exceeded": sorted(set(budget_hit)),
            "note": ("ALL candidate pairs generated from bounded "
                     "inverted indexes were scored"
                     if not budget_hit else
                     "budget exhausted: relationship set is a PARTIAL "
                     "view (highest-scoring pairs retained); stage "
                     "reported as completed_partial"),
        },
        "limits": lim,
        "generation": gen,
        "seconds": round(time.monotonic() - t0, 2),
    }
    stats["candidate_joins"] = stats["kinds"]["candidate_join"]
    stats["status"] = status
    store.commit_generation(
        scan_id, "entities", gen,
        replace=[("DELETE FROM relationships WHERE scan_id=?",
                  (scan_id,))],
        insert=[("INSERT INTO relationships(scan_id,file_a,file_b,basis,"
                 "score,detail_json,gen) VALUES(?,?,?,?,?,?,?)",
                 [r + (gen,) for r in rel_rows])],
        status=status, records=len(rel_rows), detail=stats,
        policy_hash=policy_hash)
    progress(f"[eddie] entity/relationship discovery: "
             f"{mentions} mentions / {unique_entities} unique entities, "
             f"{len(rel_rows)} relationships from {n_candidates} candidate "
             f"pairs ({stats['kinds']})"
             + (" [PARTIAL: budget]" if budget_hit else ""))
    return stats

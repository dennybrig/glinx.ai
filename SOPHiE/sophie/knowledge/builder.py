"""Knowledge builder: extracted records → entities, facts, relationships.

One build = one generation, published atomically (single transaction):
injected failures roll back completely; a partial discovery input is
carried into the result and never laundered into success (GLINX rule).

- Entities via IdentityService (namespaced authoritative ids only).
- Facts: unchanged → untouched; changed across generations → superseded;
  sources disagree within one generation → conflict logged, no overwrite.
- Relationships only from record-level identifier evidence (SOP-006).
  Missing targets become recorded reference gaps — never invented entities.
- FULL snapshot: facts/relationships re-observed as absent are retracted.
  PARTIAL snapshot: absence is NOT deletion — counted, never retracted.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ..identity.resolution import IdentityService
from ..normalization.rules import load_rules, normalize_field
from ..ontology.loader import load_ontology, register_ontology

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _persist_resolution(store, enterprise_id, ent_id, attr, winner,
                        winner_ev, decision, policy, gen):
    """Persist the full machine-readable resolution for one conflicted
    (entity,attr) key: selected value, whether a configured rule decided
    it, the ordered rationale and EVERY competing claim with provenance.
    Idempotent on (entity,attr,generation): a replay cannot duplicate."""
    claims = []
    for c in decision.claims:
        claims.append({
            "index": c.index,
            "value_json": c.value_json,
            "system": c.system,
            "evidence_id": c.evidence_id,
            "effective_from": c.effective_from,
            "selected": c.index == decision.winner.index,
        })
    payload = {"steps": list(decision.rationale), "claims": claims}
    store.con.execute(
        "INSERT INTO conflict_resolution(enterprise_id,entity_id,attr,"
        "winner_value_json,winner_evidence_id,resolved,rationale_json,"
        "policy_digest,generation,created_at)"
        " SELECT ?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM"
        " conflict_resolution WHERE entity_id=? AND attr=? AND generation=?)",
        (enterprise_id, ent_id, attr,
         json.dumps(winner.value, ensure_ascii=False, default=str),
         winner_ev, 1 if decision.resolved else 0,
         json.dumps(payload, ensure_ascii=False),
         policy.digest(), gen, store.now(), ent_id, attr, gen))


def _get(payload: dict, col: str):
    """Resolve logical column: exact, or table./sheet. prefixed."""
    if col in payload:
        return payload[col]
    suffix = "." + col
    for k in payload:
        if k.endswith(suffix):
            return payload[k]
    return None


def _row_id(spec: dict, payload: dict, row_hash: str):
    parts = []
    for col in spec["id_from"]:
        if col == "#row":
            parts.append(row_hash[:16])
            continue
        v = _get(payload, col)
        if v is None or (isinstance(v, str) and not v.strip()):
            return None, col
        parts.append(str(v))
    return "|".join(parts), None


class BuildResult(dict):
    pass


def build_knowledge(store, snapshot_id: int, mapping_path: Path,
                    *, discovery_status: str | None = None) -> BuildResult:
    """Map extracted records onto the ontology for one snapshot.

    discovery_status overrides the snapshot's recorded discovery status when
    the caller knows better (e.g. re-running after invalidation)."""
    mapping = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    snap = store.con.execute("SELECT * FROM source_snapshot WHERE id=?",
                             (snapshot_id,)).fetchone()
    if snap is None:
        raise ValueError(f"snapshot {snapshot_id} not found")
    if mapping["enterprise_id"] != snap["enterprise_id"]:
        raise ValueError("mapping enterprise does not match the snapshot")
    onto = load_ontology()
    register_ontology(store, onto, str(mapping_path))
    rules = load_rules()
    ids = IdentityService(store, mapping["enterprise_id"],
                          mapping.get("id_namespaces", {}))
    gen = store.begin_generation("build")
    stats: dict = {"entities_new": 0, "entities_seen": 0, "facts_new": 0,
                   "facts_unchanged": 0, "facts_superseded": 0,
                   "facts_conflicted": 0, "facts_retracted": 0,
                   "relationships_verified": 0, "relationships_superseded": 0,
                   "reference_gaps": 0, "rows_processed": 0, "rows_no_id": 0,
                   "datasets_built": 0, "datasets_deduped": 0,
                   "datasets_mapping_required": 0, "datasets_deferred": 0, "restricted_columns_excluded": 0,
                   "absent_in_partial_not_retracted": 0}
    seen_facts: set[tuple[int, str]] = set()
    seen_rels: set[tuple[str, int, int]] = set()
    t0 = time.perf_counter()
    carried = discovery_status if discovery_status is not None \
        else snap["discovery_status"]
    stats["generation"] = gen
    stats["snapshot_id"] = snapshot_id
    stats["carried_discovery_status"] = carried
    stats["status"] = "completed" if (
        carried == "completed" and not stats["facts_conflicted"]) else "partial"
    try:
        with store.con:                       # ONE transaction: atomic publication
            _do_build(store, snap, mapping, rules, ids, gen, stats,
                      seen_facts, seen_rels)
            if stats["facts_conflicted"]:
                stats["status"] = "partial"
            store.fault("build:commit")
        stats["duration_seconds"] = round(time.perf_counter() - t0, 4)
        store.commit_generation("build", gen, stats)
    except Exception:
        store.abandon_generation("build", gen)
        raise
    return BuildResult(stats)


def _dataset_binding(store, dataset, specs):
    """A portable binding requires an explicitly approved, exact schema."""
    named = next((spec for spec in specs if spec["rel_path"] == dataset["rel_path"]), None)
    if named and "match_columns" not in named:
        return named
    row = store.con.execute(
        "SELECT payload_json FROM extracted_record WHERE dataset_id=? AND status='ok'"
        " ORDER BY record_no LIMIT 1", (dataset["id"],)).fetchone()
    if row is None:
        # An empty new layout supplies no evidence for a schema match.
        return None
    columns = set(json.loads(row["payload_json"]))
    candidates = [spec for spec in specs if "match_columns" in spec
                  and spec.get("match_type") == dataset["detected_type"]
                  and set(spec["match_columns"]) == columns]
    return candidates[0] if len(candidates) == 1 else None


def _do_build(store, snap, mapping, rules, ids, gen, stats, seen_facts, seen_rels):
    snap_id = snap["id"]
    rel_rules: dict[str, list] = {}
    for rule in mapping.get("relationship_rules", []):
        rel_rules.setdefault(rule["dataset"], []).append(rule)

    datasets = store.con.execute(
        "SELECT * FROM dataset WHERE snapshot_id=? ORDER BY id", (snap_id,)).fetchall()
    built_paths: set[str] = set()
    sha_first: dict[str, str] = {}
    row_ctx: list = []
    asserts: dict[tuple[int, str], list] = {}
    # CD3-004: per-evidence attribution for conflict assessment
    system_of: dict[int, str] = {}
    eff_at: dict[int, str | None] = {}

    for ds in datasets:
        rel = ds["rel_path"]
        dspec = _dataset_binding(store, ds, mapping["datasets"])
        if dspec is None:
            if ds["status"] == "ok":
                stats["datasets_mapping_required"] += 1
                stats["status"] = "partial"
                store.con.execute(
                    "INSERT INTO coverage(stage,dataset_id,status,reasons_json)"
                    " VALUES('build',?,'mapping_required',?)",
                    (ds["id"], json.dumps({"reason": "no unique approved binding"})))
            continue
        if dspec.get("deferred_reason"):
            stats["datasets_deferred"] += 1
            store.con.execute(
                "INSERT INTO coverage(stage,dataset_id,status,reasons_json)"
                " VALUES('build',?,'deferred',?)",
                (ds["id"], json.dumps({"deferred_reason": dspec["deferred_reason"]})))
            continue
        if ds["sha256"] in sha_first:
            stats["datasets_deduped"] += 1
            store.con.execute(
                "INSERT INTO coverage(stage,dataset_id,status,reasons_json)"
                " VALUES('build',?,'skipped',?)",
                (ds["id"], json.dumps(
                    {"duplicate_content_of": sha_first[ds["sha256"]]})))
            continue
        sha_first[ds["sha256"]] = rel
        built_paths.add(rel)
        stats["datasets_built"] += 1
        system = dspec["system"]
        # CD3-004: optional business-effective-date column for conflict
        # assessment (comparable ISO dates ONLY; anything else stays
        # UNKNOWN and is never silently ordered).
        eff_col = dspec.get("effective_date_column")
        table_specs = dspec.get("table_entities") or [dict(dspec, table=None)]
        exclude = set(dspec.get("exclude_columns", []))
        for ts in table_specs:
            exclude |= set(ts.get("exclude_columns", []))

        rows = store.con.execute(
            "SELECT id, record_no, row_hash, payload_json FROM extracted_record"
            " WHERE dataset_id=? AND status='ok' ORDER BY record_no",
            (ds["id"],)).fetchall()
        # normalize entity specs: either flat (one spec with 'table') or a
        # spec carrying an 'entities' list; table-filter rows for sqlite.
        espec_lists = []
        for ts in table_specs:
            specs = ts.get("entities") or ([ts] if ts.get("type") else [])
            if not specs:
                continue
            espec_lists.append((ts.get("table"), ts.get("system", system), specs))
        if not any(True for _ in espec_lists):
            raise RuntimeError(f"mapping for {rel} declares no entity specs")
        for row in rows:
            payload = json.loads(row["payload_json"])
            stats["rows_processed"] += 1
            ev_id = store.con.execute(
                "INSERT INTO evidence(dataset_id,rel_path,record_no,locator,"
                " content_sha256,extraction_version,method,observed_at,quality)"
                " VALUES(?,?,?,?,?,?,?,?, 'source_record')",
                (ds["id"], rel, row["record_no"], f"{rel}#row{row['record_no']}",
                 ds["sha256"], "sophie-build/1.0", "build", store.now())).lastrowid
            system_of[ev_id] = system
            if eff_col:
                raw_eff = _get(payload, eff_col)
                eff_at[ev_id] = (
                    raw_eff[:10] if isinstance(raw_eff, str)
                    and _ISO_DATE.match(raw_eff.strip()) else None)
            else:
                eff_at[ev_id] = None
            row_ent: dict[tuple[str, str], int] = {}
            for ts_table, ts_system, especs in espec_lists:
                if ts_table and not any(k.startswith(ts_table + ".")
                                        for k in payload):
                    continue          # this record belongs to another table
                for espec in especs:
                    when = espec.get("when_nonempty")
                    if when:
                        wv = _get(payload, when)
                        if wv is None or (isinstance(wv, str) and not wv.strip()):
                            continue
                    rid, missing = _row_id(espec, payload, row["row_hash"])
                    if rid is None:
                        stats["rows_no_id"] += 1
                        store.con.execute(
                            "INSERT INTO error_log(enterprise_id,stage,rel_path,record_no,"
                            "error_type,message,created_at)"
                            " VALUES(?,'build',?,?, 'missing_id_column',?,"
                            "datetime('now'))",
                            (mapping["enterprise_id"], rel, row["record_no"],
                             f"id source column {missing!r} empty/missing"))
                        continue
                    etype = espec["type"]
                    display_col = espec.get("display")
                    display = _get(payload, display_col) if display_col else None
                    before = ids.find(etype, rid, ts_system)
                    ent_id = ids.resolve_or_create(
                        etype, rid, ts_system,
                        display_name=str(display) if display is not None else None,
                        evidence_id=ev_id)
                    if before is None:
                        stats["entities_new"] += 1
                    else:
                        stats["entities_seen"] += 1
                    if ("__row__", etype) not in row_ent:
                        row_ent[("__row__", etype)] = ent_id
                    for src_col, canon_attr in (espec.get("attrs") or {}).items():
                        if src_col in exclude:
                            stats["restricted_columns_excluded"] += 1
                            continue
                        raw = _get(payload, src_col)
                        nv = normalize_field(canon_attr, raw, rules)
                        if nv.status == "missing":
                            continue
                        asserts.setdefault((ent_id, canon_attr), []).append(
                            (nv, ev_id))
            row_ctx.append((dspec["rel_path"], rel, row, payload, ev_id, row_ent))

    # Resolve fact assertions deterministically BEFORE writing: within one
    # build, all sources for (entity,attr) are aggregated, a stable winner is
    # chosen and genuine disagreements are logged once per key — so identical
    # inputs produce identical knowledge on every rebuild (no flip-flop
    # supersessions). CD3-004: the winner is chosen by the evidence-weighted
    # assessor under the ENTERPRISE-DECLARED conflict policy; with no policy
    # configured the fallback is exactly the legacy rule (first usable
    # assertion in source order) and the conflict is flagged UNRESOLVED.
    from .conflicts import Claim, ConflictPolicy, assess
    conflict_policy = ConflictPolicy.from_mapping(
        mapping.get("conflict_policy"))
    etype_of = {r["id"]: r["etype"] for r in store.con.execute(
        "SELECT id, etype FROM entity")}
    for (ent_id, attr), vals in asserts.items():
        usable = [(v, e) for (v, e) in vals if v.status not in ("null", "empty")]
        distinct = {json.dumps(v.value, ensure_ascii=False, default=str)
                    for (v, _e) in usable}
        winner, winner_ev = usable[0] if usable else vals[0]
        decision = None
        if usable and len(distinct) > 1:
            claims = [
                Claim(i, json.dumps(v.value, ensure_ascii=False,
                                    default=str), e,
                      system_of.get(e), eff_at.get(e))
                for i, (v, e) in enumerate(usable)]
            decision = assess(claims, conflict_policy,
                              f"{etype_of.get(ent_id, '?')}.{attr}")
            winner, winner_ev = usable[decision.winner.index]
        if len(distinct) > 1:
            stats["facts_conflicted"] += 1
            resolved = bool(decision and decision.resolved)
            store.con.execute(
                "INSERT INTO error_log(enterprise_id,stage,rel_path,error_type,"
                "message,created_at)"
                " VALUES(?,'build',?,'fact_conflict',?,datetime('now'))",
                (mapping["enterprise_id"], f"entity:{ent_id}:{attr}",
                 f"{len(usable)} assertions with {len(distinct)} distinct usable "
                 f"values; {'resolved by configured rule' if resolved else 'UNRESOLVED - first in source order retained'}: "
                 f"{json.dumps(winner.value, ensure_ascii=False, default=str)[:80]!r}"))
            if decision is not None:
                _persist_resolution(store, mapping["enterprise_id"], ent_id,
                                    attr, winner, winner_ev, decision,
                                    conflict_policy, gen)
            # CD-03 record-level conflict traceability: persist the LOSING
            # assertions as status='conflicted' fact rows (with their own
            # provenance) so consumers can show BOTH competing claims and
            # cite each — never silently discard a disagreement. Iterates
            # ALL usable assertions (the policy winner need not be first
            # in source order); same-value claims are agreement, not
            # conflict.
            for lv, lev in usable:
                if json.dumps(lv.value, ensure_ascii=False,
                              default=str) == json.dumps(
                                  winner.value, ensure_ascii=False,
                                  default=str):
                    continue  # same value, different source: not a conflict
                _persist_conflicted(store, mapping["enterprise_id"],
                                    ent_id, attr, lv, gen, lev,
                                    effective_from=eff_at.get(lev))
        _store_fact(store, mapping["enterprise_id"], ent_id, attr, winner,
                    gen, winner_ev, stats, seen_facts,
                    effective_from=eff_at.get(winner_ev))

    # PASS 2 — relationship rules, after ALL entities exist (dataset order
    # must not decide whether a cross-file join resolves).
    for binding_path, rel, row, payload, ev_id, row_ent in row_ctx:
        for rule in rel_rules.get(binding_path, []):
            rule = dict(rule, dataset=rel)
            table = rule.get("table")
            if table and not any(k.startswith(table + ".") for k in payload):
                continue
            _apply_rule(store, mapping["enterprise_id"], rule, payload, row,
                        row_ent, ev_id, gen, ids, stats, seen_rels)

    # candidate discovery by name (never merges)
    for et in ("Customer", "Supplier", "Product"):
        ids.scan_name_candidates(et)

    _retract_absent(store, snap, snap_id, built_paths, gen, stats,
                    seen_facts, seen_rels)


def _apply_rule(store, enterprise_id, rule, payload, row, row_ent, ev_id, gen,
                ids, stats, seen_rels):
    src_type = rule["src_type"]
    if rule.get("src_lookup"):
        cols = rule["src_id_from"]
        if isinstance(cols, str):
            cols = [cols]
        rid, missing = _row_id({"id_from": cols}, payload, row["row_hash"])
        if rid is None:
            return
        src = ids.find(src_type, rid,
                       rule.get("src_system", rule.get("dst_system")))
    else:
        src = row_ent.get(("__row__", src_type))
    if src is None:
        by = stats.setdefault("rel_src_unresolved_by_rule", {})
        by[rule["type"]] = by.get(rule["type"], 0) + 1
        stats["rel_src_unresolved"] = stats.get("rel_src_unresolved", 0) + 1
        return
    dst_type = rule["dst_type"]
    if rule.get("local_row"):
        dst = row_ent.get(("__row__", dst_type))
        if dst is None or dst == src:
            return                     # conditional entity absent on this row
    else:
        dst_src = rule["dst_id_from"]
        if isinstance(dst_src, list):
            dv, _ = _row_id({"id_from": dst_src}, payload, row["row_hash"])
        else:
            dv = _get(payload, dst_src)
        if dv is None or (isinstance(dv, str) and not dv.strip()):
            return
        dst = ids.find(dst_type, str(dv), rule["dst_system"])
        if dst is None:
            stats["reference_gaps"] += 1
            store.con.execute(
                "INSERT INTO error_log(enterprise_id,stage,rel_path,record_no,"
                "error_type,message,created_at)"
                " VALUES(?,'connect',?,?, 'reference_gap',?,"
                "datetime('now'))",
                (enterprise_id, rule["dataset"], row["record_no"],
                 f"{dst_type} id {str(dv)[:60]!r} referenced but unknown"))
            # CD-04 relationship-accuracy pass: a dirty identifier that
            # matches a known entity after stripping a trailing '-N'
            # suffix becomes a CANDIDATE relationship (scored, with
            # provenance, never verified — confirmation stays an
            # explicit human/identity decision). The reference_gap is
            # still logged: the raw value remains unresolved.
            raw = str(dv).strip()
            base = re.sub(r"-\d+$", "", raw)
            if base and base != raw:
                cand = ids.find(dst_type, base, rule["dst_system"])
                if cand is not None and cand != src:
                    rec_ref = f"row{row['record_no']}"
                    prior = store.con.execute(
                        "SELECT id, status, dataset_ref, record_ref"
                        " FROM relationship WHERE enterprise_id=?"
                        " AND rel_type=? AND src_entity=? AND dst_entity=?"
                        " ORDER BY id DESC LIMIT 1",
                        (enterprise_id, rule["type"], src,
                         cand)).fetchone()
                    if prior is not None and prior["status"] == "rejected":
                        # CD3-08: a human rejected this relationship.
                        # Builds never resurrect it silently; different
                        # supporting records only re-flag it for human
                        # review (once per generation).
                        stats["rel_candidates_suppressed_rejected"] = (
                            stats.get("rel_candidates_suppressed_rejected",
                                      0) + 1)
                        if (prior["dataset_ref"],
                                prior["record_ref"]) != (rule["dataset"],
                                                         rec_ref):
                            _flag_reproposed(
                                store, enterprise_id, prior["id"], gen,
                                f"new supporting record "
                                f"{rule['dataset']}#{rec_ref} references a"
                                " rejected candidate")
                    elif (prior is not None
                          and prior["status"] == "candidate"):
                        if (prior["dataset_ref"],
                                prior["record_ref"]) != (rule["dataset"],
                                                         rec_ref):
                            _flag_reproposed(
                                store, enterprise_id, prior["id"], gen,
                                f"additional supporting record "
                                f"{rule['dataset']}#{rec_ref}")
                        # same support + existing candidate: no duplicate
                    else:
                        c = store.con.execute(
                            "INSERT OR IGNORE INTO relationship(enterprise_id"
                            ",rel_type,src_entity,dst_entity,status,method,"
                            "score,generation,evidence_id,dataset_ref,"
                            "record_ref,created_at) VALUES(?,?,?,?,?,"
                            "'dirty_id_suffix_near_match',0.75,?,?,?,?,?)",
                            (enterprise_id, rule["type"], src, cand,
                             "candidate", gen, ev_id, rule["dataset"],
                             rec_ref, store.now()))
                        if c.rowcount:
                            stats["rel_candidates_created"] = (
                                stats.get("rel_candidates_created", 0) + 1)
                            _append_review(
                                store, enterprise_id, c.lastrowid,
                                "proposed", "system:knowledge_builder",
                                f"dirty identifier near match in "
                                f"{rule['dataset']}#{rec_ref}", gen)
            return
    if src == dst:
        return
    key = (rule["type"], src, dst)
    c = store.con.execute(
        "INSERT OR IGNORE INTO relationship(enterprise_id,rel_type,src_entity,"
        " dst_entity,status,method,generation,evidence_id,dataset_ref,record_ref,"
        " created_at) VALUES(?,?,?,?,?,'record_level_identifier_match',?,?,?,?,?)",
        (enterprise_id, rule["type"], src, dst, "verified", gen, ev_id,
         rule["dataset"], f"row{row['record_no']}", store.now()))
    if c.rowcount:
        stats["relationships_verified"] += 1
    else:
        # CD-04: the unique (enterprise,type,src,dst) slot may be held by
        # a near-match CANDIDATE created earlier in dataset order. A
        # record-level identifier match UPGRADES the candidate to
        # verified (strictly stronger evidence); never the reverse.
        u = store.con.execute(
            "UPDATE relationship SET status='verified',"
            " method='record_level_identifier_match', score=NULL,"
            " evidence_id=?, generation=?, dataset_ref=?, record_ref=?"
            " WHERE enterprise_id=? AND rel_type=? AND src_entity=?"
            " AND dst_entity=? AND status='candidate'",
            (ev_id, gen, rule["dataset"], f"row{row['record_no']}",
             enterprise_id, rule["type"], src, dst))
        if u.rowcount:
            stats["relationships_verified"] += 1
            stats["rel_candidates_upgraded_to_verified"] = (
                stats.get("rel_candidates_upgraded_to_verified", 0) + 1)
            # CD3-08: promotion by explicit record-level identity is
            # allowed WITHOUT a human (it is not a heuristic), but it is
            # still an event in the review ledger.
            _append_review(
                store, enterprise_id,
                _rel_id(store, enterprise_id, rule["type"], src, dst),
                "confirmed", "system:identity_match",
                "explicit record-level identifier match", gen)
    seen_rels.add(key)


def _rel_id(store, enterprise_id, rel_type, src, dst):
    r = store.con.execute(
        "SELECT id FROM relationship WHERE enterprise_id=?"
        " AND rel_type=? AND src_entity=? AND dst_entity=?"
        " ORDER BY id DESC LIMIT 1",
        (enterprise_id, rel_type, src, dst)).fetchone()
    return r["id"] if r else None


def _append_review(store, enterprise_id, rel_id, action, actor, reason,
                   generation):
    """Append-only candidate review ledger row (CD3-08). Never updates
    prior rows: the ledger IS the review history."""
    if rel_id is None:
        return
    store.con.execute(
        "INSERT INTO candidate_review(enterprise_id, relationship_id,"
        " action, actor, reason, generation, created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (enterprise_id, rel_id, action, actor, reason, generation,
         store.now()))


def _flag_reproposed(store, enterprise_id, rel_id, generation, reason):
    """Renewed supporting evidence for an existing/rejected candidate:
    re-flag ONCE per generation for human attention. Never changes the
    relationship row's status."""
    dup = store.con.execute(
        "SELECT 1 FROM candidate_review WHERE relationship_id=?"
        " AND action='re_proposed' AND generation=?",
        (rel_id, generation)).fetchone()
    if dup:
        return
    _append_review(store, enterprise_id, rel_id, "re_proposed",
                   "system:knowledge_builder", reason, generation)


def _persist_conflicted(store, enterprise_id, ent_id, attr, nv, gen, ev_id,
                        effective_from=None):
    """Retain a losing (non-selected) assertion as a status='conflicted'
    fact row with its own provenance. Idempotent on
    (entity, attr, generation, value): a resume/replay cannot duplicate
    conflict rows. Never touches status='current' — counts of current
    facts, extracted records and coverage metrics are unaffected."""
    value_json = json.dumps(nv.value, ensure_ascii=False, default=str)
    store.con.execute(
        "INSERT INTO fact(enterprise_id,entity_id,attr,value_json,value_type,"
        " unit,currency,transform,value_status,status,generation,provenance_id,"
        " observed_at,effective_from)"
        " SELECT ?,?,?,?,?,?,?,?,?, 'conflicted',?,?,?,?"
        " WHERE NOT EXISTS (SELECT 1 FROM fact WHERE entity_id=? AND attr=?"
        " AND status='conflicted' AND generation=? AND value_json=?)",
        (enterprise_id, ent_id, attr, value_json, nv.value_type, nv.unit,
         nv.currency, nv.transform, nv.status, gen, ev_id, store.now(),
         effective_from, ent_id, attr, gen, value_json))


def _store_fact(store, enterprise_id, ent_id, attr, nv, gen, ev_id, stats,
                seen_facts, effective_from=None):
    key = (ent_id, attr)
    seen_facts.add(key)
    value_json = json.dumps(nv.value, ensure_ascii=False, default=str)
    absent = nv.status in ("null", "empty")
    cur = store.con.execute(
        "SELECT id, value_json, generation, value_status FROM fact WHERE entity_id=?"
        " AND attr=? AND status='current'", (ent_id, attr)).fetchone()
    if cur:
        cur_absent = cur["value_status"] in ("null", "empty")
        if absent and not cur_absent:
            # A source asserting nothing does NOT contradict a source that
            # asserted a value: keep the value, log nothing, count separately.
            stats["facts_unchanged"] += 1
            return
        if cur["value_json"] == value_json and cur["value_status"] == nv.status:
            stats["facts_unchanged"] += 1
            return
        if cur["generation"] == gen and not (cur_absent and not absent):
            stats["facts_conflicted"] += 1
            store.con.execute(
                "INSERT INTO error_log(enterprise_id,stage,rel_path,error_type,"
                "message,created_at)"
                " VALUES(?,'build',?,'fact_conflict',?,datetime('now'))",
                (enterprise_id, f"entity:{ent_id}:{attr}",
                 f"sources disagree within one generation: "
                 f"{cur['value_json'][:80]!r} vs {value_json[:80]!r}"))
            if value_json != cur["value_json"]:
                _persist_conflicted(store, enterprise_id, ent_id, attr,
                                    nv, gen, ev_id)
            return
        # changed across generations, or filling a previously-null fact → supersede
        # CD3-005 bitemporal honesty: a LATE-ARRIVING record (earlier
        # business effective date than the value it replaces) is logged
        # as an anomaly; current-by-arrival semantics are kept (metrics
        # stable), history answers correctly along BOTH time axes.
        if effective_from and cur["id"]:
            cur_eff = store.con.execute(
                "SELECT effective_from FROM fact WHERE id=?",
                (cur["id"],)).fetchone()["effective_from"]
            if cur_eff and effective_from < cur_eff:
                store.con.execute(
                    "INSERT INTO error_log(enterprise_id,stage,rel_path,"
                    "error_type,message,created_at)"
                    " VALUES(?,'build',?,'late_arriving_fact',?,"
                    "datetime('now'))",
                    (enterprise_id, f"entity:{ent_id}:{attr}",
                     f"newer arrival has business effective date "
                     f"{effective_from} earlier than superseded value's "
                     f"{cur_eff}; retained as current by arrival, both "
                     f"visible in view_history"))
        store.con.execute("UPDATE fact SET status='superseded' WHERE id=?",
                          (cur["id"],))
        store.con.execute(
            "INSERT INTO fact(enterprise_id,entity_id,attr,value_json,value_type,"
            " unit,currency,transform,value_status,status,generation,provenance_id,"
            " observed_at,supersedes_id,effective_from) VALUES(?,?,?,?,?,?,?,?,?, 'current',?,?,?,?,?)",
            (enterprise_id, ent_id, attr, value_json, nv.value_type, nv.unit,
             nv.currency, nv.transform, nv.status, gen, ev_id, store.now(),
             cur["id"], effective_from))
        stats["facts_superseded"] += 1
    else:
        store.con.execute(
            "INSERT INTO fact(enterprise_id,entity_id,attr,value_json,value_type,"
            " unit,currency,transform,value_status,status,generation,provenance_id,"
            " observed_at,effective_from) VALUES(?,?,?,?,?,?,?,?,?, 'current',?,?,?,?)",
            (enterprise_id, ent_id, attr, value_json, nv.value_type, nv.unit,
             nv.currency, nv.transform, nv.status, gen, ev_id, store.now(),
             effective_from))
        stats["facts_new"] += 1


def _retract_absent(store, snap, snap_id, built_paths, gen, stats,
                    seen_facts, seen_rels):
    """Snapshot-aware consistency (SOP-009).

    A path is 're-observed' when this snapshot contains it (we saw all its
    rows) or, for FULL snapshots only, when the path existed in an earlier
    snapshot but is absent now (file deleted). Anything sourced from a
    re-observed path and not reconfirmed in this generation is retracted
    (full) or counted (partial). Facts from paths not in this snapshot at
    all are untouched either way."""
    present = {r["rel_path"] for r in store.con.execute(
        "SELECT DISTINCT rel_path FROM dataset WHERE snapshot_id=?", (snap_id,))}
    prior = {r["rel_path"] for r in store.con.execute(
        "SELECT DISTINCT d.rel_path FROM dataset d JOIN source_snapshot s ON s.id=d.snapshot_id"
        " WHERE s.enterprise_id=? AND s.id<?", (snap["enterprise_id"], snap_id))}
    unbound = {r["rel_path"] for r in store.con.execute(
        "SELECT DISTINCT d.rel_path FROM dataset d JOIN coverage c ON c.dataset_id=d.id"
        " WHERE d.snapshot_id=? AND c.stage='build' AND c.status='mapping_required'", (snap_id,))}
    reobserved = set(built_paths)
    if snap["kind"] == "full" and not (unbound - prior):
        reobserved.update(prior - present)
    if not reobserved:
        return
    rows = store.con.execute(
        "SELECT f.id, f.entity_id, f.attr, d.rel_path FROM fact f"
        " JOIN evidence e ON f.provenance_id=e.id"
        " JOIN dataset d ON e.dataset_id=d.id"
        " JOIN entity en ON en.id=f.entity_id"
        " WHERE en.enterprise_id=? AND f.status='current' AND f.generation<?",
        (snap["enterprise_id"], gen)).fetchall()
    for r in rows:
        if r["rel_path"] not in reobserved:
            continue
        if (r["entity_id"], r["attr"]) in seen_facts:
            continue
        if snap["kind"] == "full":
            store.con.execute(
                "UPDATE fact SET status='retracted',"
                " retracted_at_generation=? WHERE id=?",
                (gen, r["id"],))
            stats["facts_retracted"] += 1
        else:
            stats["absent_in_partial_not_retracted"] += 1
    rels = store.con.execute(
        "SELECT r.id, r.rel_type, r.src_entity, r.dst_entity, r.dataset_ref"
        " FROM relationship r WHERE r.enterprise_id=? AND r.status='verified' AND r.generation<?",
        (snap["enterprise_id"], gen)).fetchall()
    for r in rels:
        if r["dataset_ref"] not in reobserved:
            continue
        if (r["rel_type"], r["src_entity"], r["dst_entity"]) in seen_rels:
            continue
        if snap["kind"] == "full":
            store.con.execute("UPDATE relationship SET"
                              " status='superseded',"
                              " retracted_at_generation=?"
                              " WHERE id=?", (gen, r["id"],))
            stats["relationships_superseded"] += 1
        else:
            stats["absent_in_partial_not_retracted"] += 1

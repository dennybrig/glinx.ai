"""Report model: build one canonical report dict per scan, then render.

Evidence discipline: every section carries evidence_level:
  VERIFIED  - measured directly from source (sizes, types, hashes, counts)
  INFERRED  - heuristic (classifications, relationships, priorities)
  UNKNOWN   - explicitly not determined

EDD-010 principles:
  * All counts reconcile with the database (store.scan_totals is the single
    source of truth for inventory numbers — same numbers status/inventory
    show, EDD-001).
  * Zero findings and NOT_EXECUTED are distinct: analytical sections carry
    a stage_status; absent stage => "NOT_EXECUTED", never "0 items = clean".
  * Truncated displays state totals vs displayed counts.
  * Physical files vs unique contents (EDD-006) and unique entities vs
    entity mentions (EDD-008) are always distinguished and explained.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .. import __version__
from ..config import reports_dir
from ..db import DataStore
from ..pipeline import STAGES

TOP_N = 25
REL_DISPLAY = 40

CAT_WEIGHTS = {
    "customers": 0.95, "suppliers": 0.95, "products": 0.95,
    "sales": 0.9, "purchasing": 0.9, "inventory": 0.9, "manufacturing": 0.85,
    "finance": 0.8, "accounting": 0.8, "contracts": 0.75, "quality": 0.7,
    "logistics": 0.7, "regulatory_compliance": 0.6,
    "human_resources": 0.6, "engineering": 0.6,
    "corporate_communications": 0.5, "information_technology": 0.45,
    "business_strategy": 0.4, "uncategorized": 0.1,
}

COMPLEXITY_BY_CAP = {"full": "low", "partial": "medium", "meta": "high",
                     "error": "high", "none": "high"}

ERP_TOKENS = {"erp", "sap", "contpaq", "siigo", "quickbooks", "dynamo",
              "microsoft dynamics"}
_READINESS_S = {"ready": 1.0, "ready_with_review": 0.6,
                "not_assessed": 0.2, "blocked": 0.0}


def _stage_block(stages: dict, name: str) -> dict:
    st = stages.get(name)
    if st is None:
        return {"stage_status": "NOT_EXECUTED",
                "note": "stage never ran: counts below are unknown, not zero"}
    detail = {}
    if st.get("detail_json"):
        try:
            detail = json.loads(st["detail_json"])
        except ValueError:
            detail = {}
    out = {"stage_status": st["status"], "finished_at": st["finished_at"],
           "records": st["records"]}
    if st["status"] == "failed":
        out["error"] = detail.get("error", "unknown error")
    return out


def build_report(store: DataStore, scan_id: int) -> dict:
    scan = store.get_scan(scan_id)
    if scan is None:
        raise ValueError(f"unknown scan {scan_id}")
    conn = store.conn
    q = lambda sql, args=(): [dict(r) for r in conn.execute(sql, args)]
    stages = store.get_stages(scan_id)
    # EDD-022: analytical reads are generation-scoped - only the CURRENT
    # committed generation of each stage is represented; older, orphaned
    # or partial generations are never mixed in.
    def _g(stage: str) -> int:
        g = store.current_gen(scan_id, stage)
        return g if g is not None else -1
    gens = {s: store.current_gen(scan_id, s)
            for s in ("classify", "quality", "sensitive", "entities")}
    stale_stages = sorted(s for s, blk in stages.items()
                          if int(blk.get("stale") or 0))

    dur = None
    if scan["started_at"] and scan["finished_at"]:
        try:
            a = datetime.fromisoformat(scan["started_at"])
            b = datetime.fromisoformat(scan["finished_at"])
            dur = round((b - a).total_seconds(), 1)
        except ValueError:
            pass

    # ---- EDD-001: one reconciled source of truth for inventory counts
    totals = store.scan_totals(scan_id)

    kinds_dist = q(
        "SELECT detected_type, COUNT(*) n, COALESCE(SUM(size),0) bytes "
        "FROM files WHERE scan_id=? AND kind='file' AND status<>'gone' "
        "GROUP BY detected_type ORDER BY n DESC", (scan_id,))
    dir_dist = q(
        "SELECT CASE WHEN instr(rel_path,'/')>0 THEN substr(rel_path,1,"
        "instr(rel_path,'/')-1) ELSE '(root)' END AS dir, "
        "COUNT(*) n, COALESCE(SUM(size),0) bytes "
        "FROM files WHERE scan_id=? AND kind='file' AND status<>'gone' "
        "GROUP BY dir ORDER BY bytes DESC LIMIT ?", (scan_id, TOP_N))
    largest = q(
        "SELECT rel_path, size, detected_type FROM files WHERE scan_id=? "
        "AND kind='file' AND status<>'gone' ORDER BY size DESC LIMIT 20",
        (scan_id,))

    structured = []
    for frow, payload in store.inspections_for(scan_id):
        adapter = payload.get("adapter")
        if adapter in ("csv", "tsv", "xlsx"):
            rows = payload.get("rows_estimate")
            if rows is None:
                rows = sum(s.get("rows_approx", 0)
                           for s in payload.get("sheets", []))
            structured.append({
                "path": frow["rel_path"], "format": adapter,
                "sheets": [s.get("name")
                           for s in payload.get("sheets", [])][:20] or None,
                "columns": (payload.get("columns") or
                            (payload.get("sheets") or [{}])[0].get("columns")
                            or []),
                "rows_estimate": rows,
                "capabilities": payload.get("capability")})
        elif adapter == "sqlite":
            structured.append({
                "path": frow["rel_path"], "format": "sqlite",
                "table_count": payload.get("table_count"),
                "tables": [{"name": t.get("name"), "rows": t.get("row_count"),
                            "columns": len(t.get("columns", []))}
                           for t in payload.get("tables", [])[:50]],
                "views": payload.get("view_count"),
                "capabilities": payload.get("capability")})
        elif adapter == "sql_dump":
            structured.append({
                "path": frow["rel_path"], "format": "sql_dump",
                "tool": payload.get("tool"),
                "tables": payload.get("tables", [])[:50],
                "capabilities": payload.get("capability")})
    spreadsheets = [s for s in structured if s["format"] in
                    ("csv", "tsv", "xlsx")]
    databases = [s for s in structured
                 if s["format"] in ("sqlite", "sql_dump")]

    emails = q(
        "SELECT f.rel_path, i.payload_json FROM files f "
        "JOIN inspections i ON i.file_id=f.id WHERE f.scan_id=? "
        "AND f.detected_type IN ('eml','mbox','pst') LIMIT 20000", (scan_id,))
    email_items = []
    for e in emails:
        p = json.loads(e["payload_json"])
        if p.get("adapter") == "mbox":
            email_items.append({"path": e["rel_path"], "kind": "mbox",
                                "messages": p.get("message_count"),
                                "range": [p.get("first_date"),
                                          p.get("last_date")]})
        else:
            h = (p.get("headers") or {})
            email_items.append({"path": e["rel_path"], "kind": "eml",
                                "messages": 1,
                                "subject": h.get("subject"),
                                "attachments": p.get("attachment_count", 0)})
    eml_count = sum(1 for x in email_items if x["kind"] == "eml")
    mbox_msgs = sum(x.get("messages") or 0 for x in email_items
                    if x["kind"] == "mbox")

    # ---- ERP-related: strict token evidence, healthy files only (EDD-007)
    erp_hits = []
    for r in q("SELECT f.rel_path, c.category, c.confidence, c.evidence_json "
               "FROM classifications c JOIN files f ON f.id=c.file_id "
               "WHERE f.scan_id=? AND f.status='ok' "
               "AND c.category='information_technology'", (scan_id,)):
        try:
            evs = json.loads(r["evidence_json"])
        except ValueError:
            evs = []
        toks = {str(e.get("match", "")).lower() for e in evs}
        if r["confidence"] >= 0.45 and (
                toks & ERP_TOKENS or "erp-vendor token" in toks):
            erp_hits.append({"rel_path": r["rel_path"],
                             "confidence": r["confidence"]})
    erp_hits.sort(key=lambda x: -x["confidence"])

    categories = q(
        "SELECT c.category, COUNT(DISTINCT c.file_id) n, "
        "ROUND(AVG(c.confidence),3) avg_conf FROM classifications c "
        "JOIN files f ON f.id=c.file_id WHERE f.scan_id=? AND f.status<>'gone'"
        "GROUP BY c.category ORDER BY n DESC", (scan_id,))

    # ---- EDD-006: physical files vs canonical contents
    duplicates = []
    dup_groups = conn.execute(
        "SELECT sha256, COUNT(*) n, MAX(size) size, MIN(id) canon FROM files "
        "WHERE scan_id=? AND kind='file' AND status='ok' AND "
        "hash_mode='full' AND sha256 IS NOT NULL "
        "GROUP BY sha256 HAVING n>1 ORDER BY (n-1)*size DESC",
        (scan_id,)).fetchall()
    dup_total_waste = 0
    for g in dup_groups:
        paths = [r["rel_path"] for r in conn.execute(
            "SELECT rel_path FROM files WHERE scan_id=? AND sha256=? "
            "ORDER BY rel_path", (scan_id, g["sha256"]))]
        dup_total_waste += (g["n"] - 1) * (g["size"] or 0)
        canon = conn.execute(
            "SELECT rel_path FROM files WHERE id=?",
            (g["canon"],)).fetchone()["rel_path"]
        duplicates.append({"sha256": g["sha256"], "copies": g["n"],
                           "size": g["size"], "canonical_path": canon,
                           "paths": paths[:50]})
    prob_dupes = conn.execute(
        "SELECT COUNT(*) n FROM (SELECT sha256 FROM files WHERE scan_id=? "
        "AND hash_mode LIKE 'headtail%' AND sha256 IS NOT NULL "
        "GROUP BY sha256 HAVING COUNT(*)>1)", (scan_id,)).fetchone()["n"]

    # ---- quality (EDD-005 semantics)
    qs = conn.execute(
        "SELECT COUNT(*) n, "
        "SUM(CASE WHEN q.score IS NULL THEN 0 ELSE 1 END) scored, "
        "SUM(CASE WHEN q.score IS NULL THEN 1 ELSE 0 END) not_assessed, "
        "ROUND(AVG(q.score),3) avg_score FROM quality q "
        "JOIN files f ON f.id=q.file_id WHERE f.scan_id=? AND q.gen=?",
        (scan_id, _g("quality"))).fetchone()
    readiness_dist = {}
    for r in q("SELECT q.dims_json d FROM quality q JOIN files f "
               "ON f.id=q.file_id WHERE f.scan_id=? AND q.gen=?",
               (scan_id, _g("quality"))):
        try:
            d = json.loads(r["d"])
        except (ValueError, TypeError):
            continue
        rd = d.get("readiness", "unknown")
        readiness_dist[rd] = readiness_dist.get(rd, 0) + 1
    worst = q(
        "SELECT f.rel_path, q.score, q.issues_json FROM quality q "
        "JOIN files f ON f.id=q.file_id WHERE f.scan_id=? AND q.gen=? "
        "AND q.score IS NOT NULL ORDER BY q.score ASC LIMIT 20",
        (scan_id, _g("quality")))
    for w in worst:
        w["issues"] = json.loads(w.pop("issues_json"))

    # ---- sensitive (EDD-003: coverage-aware)
    sens = conn.execute(
        "SELECT s.detections_json FROM sensitive s JOIN files f "
        "ON f.id=s.file_id WHERE f.scan_id=? AND s.gen=?",
        (scan_id, _g("sensitive"))).fetchall()
    sens_totals: dict[str, int] = {}
    sens_files = len(sens)
    for s in sens:
        dj = json.loads(s["detections_json"])
        if isinstance(dj.get("detections"), dict):
            # v0.1.2 wrapper: {"detections": {...}, "protection_version":}
            dj = dj["detections"]
        for k, v in dj.items():
            sens_totals[k] = sens_totals.get(k, 0) + (
                v.get("count", 0) if isinstance(v, dict) else 0)
    sens_coverage = {}
    if "sensitive" in stages and stages["sensitive"].get("detail_json"):
        try:
            sd = json.loads(stages["sensitive"]["detail_json"])
            sens_coverage = {
                "stage_status": stages["sensitive"]["status"],
                # 'scanned' kept as the stable contract key (v0.1.1);
                # 'files_scanned' added for clarity in v0.1.2
                "scanned": sd.get("files_scanned"),
                "files_scanned": sd.get("files_scanned"),
                "files_unassessed": sd.get("files_unassessed", 0),
                "failures": sd.get("failures", 0),
                "protection_version": sd.get("protection_version"),
                "note": ("a FAILED assessment is never evidence that "
                         "sensitive data is absent; unassessed files "
                         "remain unknown until a successful run"),
            }
        except ValueError:
            pass

    error_files = q(
        "SELECT error_type, COUNT(*) n FROM files WHERE scan_id=? "
        "AND status='error' GROUP BY error_type ORDER BY n DESC", (scan_id,))
    unsupported = q(
        "SELECT f.detected_type, COUNT(*) n FROM files f "
        "LEFT JOIN inspections i ON i.file_id=f.id "
        "WHERE f.scan_id=? AND f.kind='file' AND f.status='ok' "
        "AND (i.capability IS NULL OR i.capability IN ('meta','error')) "
        "GROUP BY f.detected_type ORDER BY n DESC", (scan_id,))

    # ---- entities: unique vs mentions (EDD-008; EDD-018 protected ids)
    _eg = _g("entities") or 0
    ent_mentions = int(conn.execute(
        "SELECT COUNT(*) n FROM entities WHERE scan_id=? "
        "AND (gen IS NULL OR gen=0 OR gen=?)",
        (scan_id, _eg)).fetchone()["n"])
    ent_unique = int(conn.execute(
        "SELECT COUNT(*) n FROM (SELECT DISTINCT etype, value FROM entities "
        "WHERE scan_id=? AND (gen IS NULL OR gen=0 OR gen=?))",
        (scan_id, _eg)).fetchone()["n"])
    ent_by_type = q(
        "SELECT etype, COUNT(DISTINCT value) unique_values, COUNT(*) mentions "
        "FROM entities WHERE scan_id=? AND (gen IS NULL OR gen=0 OR gen=?) "
        "GROUP BY etype ORDER BY mentions DESC", (scan_id, _eg))
    ent_protected = int(conn.execute(
        "SELECT COUNT(DISTINCT value) n FROM entities WHERE scan_id=? "
        "AND id_kind IN ('pseudo','redacted') "
        "AND (gen IS NULL OR gen=0 OR gen=?)",
        (scan_id, _eg)).fetchone()["n"])

    # ---- relationships (deduped by unique index; display-limited)
    rel_total = int(conn.execute(
        "SELECT COUNT(*) n FROM relationships WHERE scan_id=? AND gen=?",
        (scan_id, _g("entities"))).fetchone()["n"])
    rels = q(
        "SELECT r.basis, r.score, fa.rel_path path_a, fb.rel_path path_b, "
        "r.detail_json FROM relationships r JOIN files fa ON fa.id=r.file_a "
        "JOIN files fb ON fb.id=r.file_b WHERE r.scan_id=? AND r.gen=? "
        "ORDER BY r.score DESC LIMIT ?",
        (scan_id, _g("entities"), REL_DISPLAY))
    rel_kind_counts: dict[str, int] = {}
    for r in conn.execute(
            "SELECT detail_json d FROM relationships WHERE scan_id=? "
            "AND gen=?", (scan_id, _g("entities"))):
        try:
            k = json.loads(r["d"]).get("kind", "?")
        except ValueError:
            k = "?"
        rel_kind_counts[k] = rel_kind_counts.get(k, 0) + 1
    for r in rels:
        try:
            d = json.loads(r.pop("detail_json"))
        except ValueError:
            d = {}
        r["kind"] = d.get("kind", "?")
        r["shared_values"] = d.get("shared_values_total") or \
            d.get("shared_column_count")
        card = str(d.get("cardinality", "unknown"))
        r["cardinality"] = card
        r["card"] = ("possible_1:1*" if card.startswith("possible")
                     else "unknown")

    # ---- ingestion recommendations (EDD-009): consume the analytics
    sens_file_ids = {int(r["id"]) for r in conn.execute(
        "SELECT f.id FROM files f JOIN sensitive s ON s.file_id=f.id "
        "WHERE f.scan_id=? AND s.gen=?", (scan_id, _g("sensitive")))}
    dup_noncanon = {}
    for g in dup_groups:
        for r in conn.execute(
                "SELECT id, rel_path FROM files WHERE scan_id=? AND sha256=? "
                "AND id<>?", (scan_id, g["sha256"], g["canon"])):
            dup_noncanon[int(r["id"])] = conn.execute(
                "SELECT rel_path FROM files WHERE id=?",
                (g["canon"],)).fetchone()["rel_path"]
    rel_degree: dict[int, int] = {}
    for r in conn.execute(
            "SELECT file_a a, file_b b FROM relationships "
            "WHERE scan_id=? AND gen=?", (scan_id, _g("entities"))):
        rel_degree[int(r["a"])] = rel_degree.get(int(r["a"]), 0) + 1
        rel_degree[int(r["b"])] = rel_degree.get(int(r["b"]), 0) + 1
    cat_by_file: dict[int, list] = {}
    for r in q("SELECT c.file_id fid, c.category, c.confidence FROM "
               "classifications c JOIN files f ON f.id=c.file_id "
               "WHERE f.scan_id=? AND c.gen=?",
               (scan_id, _g("classify"))):
        cat_by_file.setdefault(r["fid"], []).append(
            (r["category"], r["confidence"]))

    recommendations = []
    for frow, payload in store.inspections_for(scan_id):
        fid = int(frow["id"])
        cats = cat_by_file.get(fid, [])
        value = max((CAT_WEIGHTS.get(c, 0.3) * cf for c, cf in cats),
                    default=0.1)
        dims = {}
        qr = conn.execute("SELECT dims_json FROM quality WHERE file_id=? "
                          "AND gen=?", (fid, _g("quality"))).fetchone()
        if qr and qr["dims_json"]:
            try:
                dims = json.loads(qr["dims_json"])
            except ValueError:
                pass
        readiness = dims.get("readiness", "not_assessed")
        cap = frow["capability"] or payload.get("capability") or "none"
        deg = rel_degree.get(store.canonical_id(scan_id, fid), 0)
        rel_norm = min(1.0, deg / 5.0)
        blockers: list[str] = []
        prereq: list[str] = []
        if frow["status"] != "ok":
            blockers.append("file unreadable")
        if readiness == "blocked":
            blockers.append("structural damage — repair before ingestion")
        elif cap in ("meta", "none", "error"):
            blockers.append("no parser / metadata-only coverage")
        if fid in sens_file_ids:
            prereq.append("sensitive-information review required; ingest "
                          "only with access controls and masking policy")
        if fid in dup_noncanon:
            prereq.append(f"duplicate of '{dup_noncanon[fid]}' "
                          "(exact SHA-256 match) — ingest canonical copy "
                          "only")
        score = (0.5 * value + 0.3 * _READINESS_S.get(readiness, 0.2) +
                 0.2 * rel_norm)
        if blockers:
            action = ("repair_then_ingest" if readiness == "blocked"
                      else "defer_unsupported")
        elif fid in dup_noncanon:
            action = "skip_duplicate"
        elif fid in sens_file_ids:
            action = "restricted_ingest"
        elif score >= 0.6:
            action = "ingest_first"
        elif score >= 0.4:
            action = "ingest"
        else:
            action = "defer"
        why = [f"business value {value:.2f}", f"readiness {readiness}",
               f"parser capability {cap}", f"relationship degree {deg}"]
        recommendations.append({
            "path": frow["rel_path"], "action": action,
            "score": round(score, 3), "why": why,
            "blockers": blockers, "prerequisites": prereq,
            "categories": [c for c, _ in sorted(
                cats, key=lambda x: -x[1])[:3]]})
    recommendations.sort(key=lambda r: (-r["score"], r["path"]))

    # ---- category-level priorities (kept for compatibility, now richer)
    cat_lookup = {c["category"]: c for c in categories}
    total_bytes = totals["bytes"] or 1
    prio = []
    for c in categories:
        cat, n = c["category"], c["n"]
        bytes_cat = conn.execute(
            "SELECT COALESCE(SUM(f.size),0) b FROM classifications c "
            "JOIN files f ON f.id=c.file_id WHERE f.scan_id=? AND c.category=?",
            (scan_id, cat)).fetchone()["b"] or 0
        avg_conf = cat_lookup[cat]["avg_conf"] or 0
        score = (CAT_WEIGHTS.get(cat, 0.3) * 0.5 +
                 min(1.0, bytes_cat / total_bytes * 10) * 0.25 +
                 avg_conf * 0.25)
        prio.append({"category": cat, "priority_score": round(score, 3),
                     "files": n, "bytes": bytes_cat})
    prio.sort(key=lambda p: -p["priority_score"])
    complexity = q(
        "SELECT COALESCE(i.capability,'none') cap, COUNT(*) n, "
        "COALESCE(SUM(f.size),0) bytes FROM files f "
        "LEFT JOIN inspections i ON i.file_id=f.id "
        "WHERE f.scan_id=? AND f.kind='file' GROUP BY cap", (scan_id,))
    comp_rows = [{"support": c["cap"], "files": c["n"], "bytes": c["bytes"],
                  "ingestion_complexity": COMPLEXITY_BY_CAP.get(
                      c["cap"], "high")} for c in complexity]

    stage_view = [{"stage": "discover",
                   "stage_status": ("completed" if scan["status"] ==
                                    "completed" else scan["status"]),
                   "records": totals["files"],
                   "finished_at": scan["finished_at"]}]
    for s in STAGES:
        blk = _stage_block(stages, s)
        if s == "report":
            # self-referential stage: this rendering IS the report stage
            # completing — if it had failed, this document would not exist
            blk = {"stage_status": "completed",
                   "finished_at": datetime.now(timezone.utc).isoformat(
                       timespec="seconds"),
                   "records": None,
                   "note": "status reflects completion of this rendering"}
        if s in stale_stages:
            # EDD-020: the underlying data changed after this stage ran;
            # its results are historical until re-run
            blk = {**blk, "stale": True,
                   "note": "results are STALE relative to the current "
                           "inventory - re-run this stage"}
        stage_view.append({"stage": s, **blk})
    overall_partial = any(
        s["stage_status"] in ("failed", "NOT_EXECUTED")
        for s in stage_view[1:]) or any(
        s["stage_status"] == "completed_partial" for s in stage_view[1:])

    return {
        "report": {
            "product": "EDDiE",
            "product_version": __version__,
            "platform": "GLINX",
            "tagline": "Discover what your enterprise knows.",
            "generated_at": datetime.now(timezone.utc).isoformat(
                timespec="seconds"),
            "scan": {
                "scan_id": scan_id,
                "source_root": scan["source_root"],
                "status": scan["status"],
                "started_at": scan["started_at"],
                "finished_at": scan["finished_at"],
                "duration_seconds": dur,
                "latest_run_deltas": {
                    "new": scan["run_new"], "changed": scan["run_changed"],
                    "unchanged": scan["run_unchanged"],
                    "errors": scan["run_errors"], "gone": scan["run_gone"],
                    "definitions": (
                        "cumulative inventory = all current records; "
                        "deltas = what the latest discover execution "
                        "changed")},
                "evidence_level": "VERIFIED",
            },
            # EDD-022: every report identifies the inventory generation
            # (scan_id) and the analytical generation of each stage it
            # represents. Readers can tell which committed results produced
            # every number below.
            "provenance": {
                "inventory_scan_id": scan_id,
                "inventory_revision": store.get_invrev(scan_id),
                "analytical_generations": gens,
                "inspection": {
                    "generation": store.current_gen(scan_id, "inspect"),
                    "semantics": (
                        "inspection keeps ONE current row per file; its "
                        "generation counts completed inspection "
                        "executions (provenance), while row-level "
                        "freshness follows inventory_revision"),
                },
                "unresolved_errors":
                    store.unresolved_inspection_errors(scan_id),
                "stale_stages": stale_stages,
                "definitions": {
                    "analytical_generations": (
                        "monotonically increasing generation committed "
                        "atomically per stage; null = never committed "
                        "(NOT_EXECUTED)"),
                    "inventory_revision": (
                        "increments whenever files are added, changed, "
                        "removed, restored or re-canonicalised; drives "
                        "analytical and report freshness"),
                    "unresolved_errors": (
                        "files whose CURRENT inspection ended in an "
                        "adapter/safety error (cumulative, not per-run); "
                        "non-zero keeps overall outcome 'partial'"),
                    "stale_stages": (
                        "source changes invalidated these stages' results; "
                        "they are historical until re-run")},
                "evidence_level": "VERIFIED",
            },
            "summary": {
                "files": totals["files"],
                "unique_contents": totals["unique_contents"],
                "bytes": totals["bytes"],
                "directories": totals["dirs"],
                "symlinks": totals["symlinks"],
                "error_files": totals["files_error"],
                "gone_files": totals["files_gone"],
                "inspected": totals["inspected"],
                "pipeline_partial": overall_partial,
                "note": ("'files' = physical inventory records (VERIFIED); "
                         "'unique_contents' = distinct full-SHA-256 contents "
                         "(EDD-006). These reconcile with `eddie status` "
                         "and the files table."),
                "evidence_level": "VERIFIED",
            },
            "sections": {
                "stages": {"items": stage_view, "evidence_level": "VERIFIED"},
                "format_distribution": {"items": kinds_dist,
                                        "evidence_level": "VERIFIED"},
                "directories": {"items": dir_dist,
                                "evidence_level": "VERIFIED"},
                "largest_files": {"items": largest,
                                  "evidence_level": "VERIFIED"},
                "spreadsheets": {"items": spreadsheets,
                                 "evidence_level": "VERIFIED"},
                "databases": {"items": databases,
                              "evidence_level": "VERIFIED"},
                "email_collections": {
                    "items": email_items[:200],
                    "items_total": len(email_items),
                    "eml_count": eml_count,
                    "mbox_message_count": mbox_msgs,
                    "evidence_level": "VERIFIED"},
                "erp_related": {"items": erp_hits,
                                "definition": ("files classified "
                                               "information_technology "
                                               "(confidence >= 0.45) with an "
                                               "exact ERP-vendor path token; "
                                               "readable files only"),
                                "evidence_level": "INFERRED"},
                "business_categories": {"items": categories,
                                        "evidence_level": "INFERRED"},
                "duplicates": {"groups": duplicates[:100],
                               "groups_total": len(duplicates),
                               "wasted_bytes": dup_total_waste,
                               "probable_groups_partial_hash":
                                   int(prob_dupes),
                               "note": ("exact identity requires FULL "
                                        "SHA-256; partial-hash matches are "
                                        "probable only"),
                               "evidence_level": "VERIFIED"},
                "quality": {
                    "avg_score": qs["avg_score"],
                    "files_assessed": qs["n"],
                    "files_scored": qs["scored"],
                    "files_not_assessed": qs["not_assessed"],
                    "readiness_distribution": readiness_dist,
                    "methodology": ("score = weighted composite over "
                                    "assessable dimensions only "
                                    "(structure 0.30, completeness 0.30, "
                                    "consistency 0.20, coverage 0.20); "
                                    "NOT_ASSESSED files (metadata-only / "
                                    "unsupported) are excluded and listed "
                                    "separately — never credited"),
                    "worst_files": worst,
                    "evidence_level": "VERIFIED"},
                "entities": {
                    "mentions": ent_mentions,
                    "unique_entities": ent_unique,
                    "protected_unique_entities": ent_protected,
                    "protection": (
                        "identity-bearing values are stored as keyed "
                        "pseudonyms (id_kind='pseudo') or fully redacted "
                        "(id_kind='redacted'); pseudonyms are deterministic "
                        "within a key+scope, NOT anonymous"),
                    "by_type": ent_by_type,
                    "explanation": ("mentions = stored identifier "
                                    "observations across files; unique "
                                    "entities = distinct (type,value) "
                                    "pairs. Counts derive from sampled key "
                                    "columns, not full scans"),
                    "evidence_level": "INFERRED"},
                "sensitive_information": {
                    "totals_by_type": sens_totals,
                    "files_flagged": sens_files,
                    "coverage": sens_coverage or {
                        "stage_status": _stage_block(stages, "sensitive")
                        ["stage_status"]},
                    "note": ("counts of masked pattern hits only; raw "
                             "values never stored. Detection is a bounded "
                             "first-window pass (512 KiB/file, decodable "
                             "text only) — NOT an exhaustive DLP scan; "
                             "false positives expected (e.g. product codes "
                             "resembling phone numbers)"),
                    "evidence_level": "INFERRED"},
                "inaccessible_files": {"items": error_files,
                                       "evidence_level": "VERIFIED"},
                "unsupported_formats": {"items": unsupported,
                                        "evidence_level": "VERIFIED"},
                "relationships": {
                    "items": rels,
                    "total": rel_total,
                    "displayed": len(rels),
                    "by_kind": rel_kind_counts,
                    "interpretation": (
                        "structural_similarity = overlapping NON-GENERIC "
                        "column names only; it establishes neither shared "
                        "identity nor joinability. shared_entity_reference = "
                        "both datasets mention the same protected "
                        "identifiers; it does NOT mean rows correspond 1:1 "
                        "(cardinality is reported as 'unknown' unless the "
                        "sample shows matching unique counts). "
                        "candidate_join = shared entity reference PLUS "
                        "compatible key columns; still requires human "
                        "verification. Scores are bounded heuristics "
                        "(max 0.85), not probabilities. Non-discriminative "
                        "generic columns/values are suppressed before pair "
                        "generation; duplicate file copies are collapsed to "
                        "canonical content before computation"),
                    "evidence_level": "INFERRED"},
                "ingestion_complexity": {"items": comp_rows,
                                         "evidence_level": "INFERRED"},
                "ingestion_priorities": {"items": prio[:15],
                                         "evidence_level": "INFERRED"},
                "ingestion_recommendations": {
                    "items": recommendations[:25],
                    "items_total": len(recommendations),
                    "definitions": {
                        "ingest_first": "high value, readable, low risk",
                        "ingest": "good candidate with minor caveats",
                        "restricted_ingest": "contains sensitive patterns; "
                                             "requires access controls and "
                                             "masking policy — never "
                                             "unrestricted ingestion",
                        "repair_then_ingest": "structurally damaged",
                        "skip_duplicate": "exact duplicate of another file",
                        "defer_unsupported": "no parser available yet",
                        "defer": "low current value"},
                    "evidence_level": "INFERRED"},
            },
            "limitations": [
                "Classifications and priorities are heuristic rules; "
                "confidence and evidence accompany each result.",
                "Sampling is bounded: row counts and text statistics may be "
                "estimates for large files ('rows_estimate' flags "
                "exactness).",
                "Metadata-only formats (PDF text, legacy Office, PST, "
                "7z/RAR) were identified but not deeply parsed; their "
                "content quality is NOT_ASSESSED, not 'good'.",
                "Archives were listed, never extracted.",
                "No source file was modified; discovery ran read-only.",
                "Sensitive-information detection is a first pass over "
                "bounded content windows; it is not an exhaustive DLP "
                "scan and includes false positives.",
                "Relationship scores are bounded heuristics (max 0.85), "
                "never calibrated probabilities; shared identifiers prove "
                "reference, not row correspondence.",
                "Sections whose analytical stage did not run are marked "
                "NOT_EXECUTED — they are unknown, not zero.",
            ],
        }
    }


def write_report(store: DataStore, scan_id: int, fmt: str,
                 out_path=None) -> "object":
    model = build_report(store, scan_id)
    import pathlib
    out_dir = pathlib.Path(out_path) if out_path else reports_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def _base():
        b = out_dir / f"eddie_report_scan{scan_id}_{stamp}"
        # EDD-027: two report generations in the same second must not
        # silently overwrite - historical artifacts stay preserved and
        # distinguishable.
        n = 1
        while _exists_any(b, fmt):
            n += 1
            b = out_dir / f"eddie_report_scan{scan_id}_{stamp}-{n}"
        return b

    def _exists_any(b, f):
        if f == "csv":
            return (b.parent / (b.name + "_csv")).exists()
        return b.with_suffix(EXT.get(f, "")).exists()

    EXT = {"json": ".json", "markdown": ".md", "html": ".html"}
    base = _base()
    if fmt == "json":
        from .json_report import render
        p = base.with_suffix(".json")
        p.write_text(render(model), encoding="utf-8")
    elif fmt == "markdown":
        from .markdown_report import render
        p = base.with_suffix(".md")
        p.write_text(render(model), encoding="utf-8")
    elif fmt == "html":
        from .html_report import render
        p = base.with_suffix(".html")
        p.write_text(render(model), encoding="utf-8")
    elif fmt == "csv":
        from .csv_report import render
        d = base.parent / (base.name + "_csv")
        d.mkdir(exist_ok=True)
        render(model, d)
        return d
    else:
        raise ValueError(f"unknown report format: {fmt}")
    return p

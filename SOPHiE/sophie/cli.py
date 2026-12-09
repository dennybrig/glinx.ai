"""SOP-012 command-line interface.

Exit semantics (mirrored in every --json envelope, never divergent):
  0 completed · 1 error · 2 authorization · 3 usage
  4 partial (input or outcome is honestly incomplete)
  5 security refusal · 6 interrupted

Stage note (deliberate, documented deviation from the illustrative command
list): normalization, identity resolution and relationship construction run
inside the single atomic `build` stage — splitting them into separate
commands would publish half-connected knowledge between stages and violate
the atomic-generation invariant (SOP-009). `resolve` is therefore exposed
as source-identifier resolution (SOP-005/010), and graph traversal through
`query --op traverse`. The illustrative `normalize` and `connect` commands
still resolve on the surface: they refuse with exit 3 and explain this.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import (EXIT_AUTH, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_OK, EXIT_PARTIAL,
               EXIT_SECURITY, EXIT_USAGE, __version__)
from .contracts.eddie_v1 import ContractError, validate_report
from .query.api import QueryAPI, QueryError
from .security.mode import corporate_gate, mode
from .security.paths import SecurityError

DEFAULT_ENTERPRISE = "SYN-MR"
DEFAULT_MAPPING = Path(__file__).resolve().parents[1] / \
    "synthetic" / "mappings" / "mr_mappings.json"


class UsageError(Exception):
    pass


class SophieParser(argparse.ArgumentParser):
    """argparse errors are usage errors → exit 3 (documented semantics)."""

    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write(f"sophie: error: {message}\n")
        raise SystemExit(EXIT_USAGE)


def _progress(args, msg: str):
    if not getattr(args, "quiet", False):
        print(f"[sophie] {msg}", file=sys.stderr, flush=True)


def _interrupt_hook(point: str, args):
    import os
    if os.environ.get("SOPHIE_FAULT_AT") == "interrupt":
        raise KeyboardInterrupt()


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_validate(args):
    try:
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise UsageError(f"cannot read report: {str(e)[:200]}")
    problems = validate_report(report.get("report", report))
    if problems:
        return ({"ok": False, "error": "contract_violation",
                 "problems": problems}, EXIT_ERROR)
    return ({"ok": True, "report": str(args.report),
             "contract": "eddie_sophie_contract_v1"}, EXIT_OK)


def cmd_graph(args):
    from .reports.graph_html import render_graph_html
    store = _open_store(args)
    try:
        out = Path(args.out)
        if out.is_dir():
            out = out / "sophie_graph.html"
        summary = render_graph_html(store, args.enterprise, out,
                                    focus_entity=args.entity,
                                    max_nodes=args.max_nodes)
        return ({"ok": True, **summary}, EXIT_OK)
    finally:
        store.close()


def cmd_folded(args):
    raise UsageError(
        f"'{args.command}' is not a separate stage in this release: "
        "normalization, identity resolution and relationship construction "
        "run inside the atomic 'build' command, because publishing "
        "knowledge between stages would violate the single-transaction "
        "generation invariant (see CLI docs, SOP-012 deviation note). "
        "Use: sophie build ...")


def cmd_capabilities(args):
    from .storage.db import SCHEMA_VERSION
    from .extractors import SUPPORTED, EXTRACTION_VERSION
    from .ontology.loader import load_ontology
    onto = load_ontology()
    api_probe = {"operations": QueryAPI.__dict__}
    ops = sorted(n for n in api_probe["operations"]
                 if not n.startswith("_") and n not in
                 ("capabilities", "resolve_source_identifier"))
    return ({"engine": "sophie", "version": __version__,
             "schema_version": SCHEMA_VERSION,
             "extraction_version": EXTRACTION_VERSION,
             "supported_formats": sorted(SUPPORTED),
             "ontology": {"name": onto["name"], "version": onto["version"]},
             "tool_spec": "schema/sophie_tool_spec_v1.json",
             "query_operations": ["capabilities"] + ops +
                                 ["resolve_source_identifier"],
             "exit_codes": {"0": "completed", "1": "error", "2": "authorization",
                            "3": "usage", "4": "partial", "5": "security refusal",
                            "6": "interrupted"},
             "mode": "corporate" if getattr(args, "_corporate", False)
             else "synthetic"}, EXIT_OK)


def _open_store(args):
    from .storage.db import Store
    if not args.db:
        raise UsageError("--db is required")
    return Store(args.db)


def cmd_import_discovery(args):
    from .ingestion.importer import import_snapshot
    store = _open_store(args)
    try:
        snap = import_snapshot(store, Path(args.report), Path(args.corpus),
                               args.enterprise, kind=args.kind)
        row = store.con.execute(
            "SELECT * FROM source_snapshot WHERE id=?", (snap,)).fetchone()
        code = EXIT_OK if row["discovery_status"] == "completed" else EXIT_PARTIAL
        return ({"snapshot_id": snap, "kind": row["kind"],
                 "discovery_status": row["discovery_status"],
                 "unresolved_errors": row["unresolved_errors"],
                 "datasets": store.con.execute(
                     "SELECT COUNT(*) FROM dataset WHERE snapshot_id=?",
                     (snap,)).fetchone()[0]}, code)
    finally:
        store.close()


def _latest_snapshot(store, args):
    if getattr(args, "snapshot", None):
        return args.snapshot
    row = store.con.execute(
        "SELECT id FROM source_snapshot WHERE enterprise_id=?"
        " ORDER BY id DESC LIMIT 1", (args.enterprise,)).fetchone()
    if not row:
        raise UsageError("no snapshot imported; run import-discovery first")
    return row["id"]


def cmd_ingest(args):
    from .ingestion.extractor import run_extraction
    store = _open_store(args)
    try:
        snap = _latest_snapshot(store, args)
        run = store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?, 'running')", (snap, store.now())).lastrowid
        _progress(args, f"extracting snapshot {snap} from {args.corpus}")
        _interrupt_hook("extract", args)
        stats = run_extraction(store, snap, run, Path(args.corpus),
                               max_records=args.max_records,
                               max_file_bytes=args.max_file_mb * 1_048_576)
        store.con.execute(
            "UPDATE ingestion_run SET status=?, finished_at=?, stats_json=?"
            " WHERE id=?", (stats["status"], store.now(),
                            json.dumps(stats), run))
        code = EXIT_OK if stats["status"] == "completed" else EXIT_PARTIAL
        return ({"run_id": run, "snapshot_id": snap, **stats}, code)
    finally:
        store.close()


def cmd_build(args):
    from .ingestion.importer import import_snapshot
    from .ingestion.extractor import run_extraction
    from .knowledge.builder import build_knowledge
    store = _open_store(args)
    try:
        _progress(args, "stage import-discovery")
        snap = import_snapshot(store, Path(args.report), Path(args.corpus),
                               args.enterprise, kind=args.kind)
        srow = store.con.execute(
            "SELECT discovery_status FROM source_snapshot WHERE id=?",
            (snap,)).fetchone()
        _progress(args, f"snapshot {snap} ({srow['discovery_status']})")
        run = store.con.execute(
            "INSERT INTO ingestion_run(snapshot_id,started_at,status)"
            " VALUES(?,?, 'running')", (snap, store.now())).lastrowid
        _progress(args, "stage ingest (extract)")
        _interrupt_hook("extract", args)
        ex = run_extraction(store, snap, run, Path(args.corpus),
                            max_records=args.max_records,
                            max_file_bytes=args.max_file_mb * 1_048_576)
        _progress(args, f"extracted {ex['extracted']}/{ex['observed']} records"
                  f" from {ex['datasets_ok']} complete datasets"
                  f" ({ex['datasets_partial']} partial,"
                  f" {ex['datasets_unsupported']} unsupported)")
        _progress(args, "stage build (normalize + resolve + connect)")
        _interrupt_hook("build", args)
        b = build_knowledge(store, snap, Path(args.mapping))
        store.con.execute(
            "UPDATE ingestion_run SET status=?, finished_at=?, stats_json=?"
            " WHERE id=?", (b["status"], store.now(),
                            json.dumps({**b, "extract": {k: ex[k] for k in
                                     ("observed", "extracted", "rejected",
                                      "skipped", "structural")}}), run))
        _progress(args, f"knowledge gen {b['generation']}: "
                  f"{b['entities_new']} entities, {b['facts_new']} facts, "
                  f"{b['relationships_verified']} verified relationships")
        code = EXIT_OK if b["status"] == "completed" else EXIT_PARTIAL
        return ({"snapshot_id": snap, "run_id": run,
                 "extract": {k: ex[k] for k in
                             ("observed", "extracted", "rejected", "skipped",
                              "structural", "status")},
                 "build": dict(b)}, code)
    finally:
        store.close()


def cmd_sync(args):
    from .sync import SyncEngine
    store = _open_store(args)
    try:
        eddie_bin = getattr(args, "eddie_bin", None) or str(
            Path(__file__).resolve().parents[2] / "EDDiE" / "bin" / "eddie")
        work_root = getattr(args, "work_root", None) or \
            (Path(args.db).resolve().parent / "sync")
        eng = SyncEngine(store, args.enterprise, eddie_bin=eddie_bin,
                         mapping_path=Path(args.mapping
                                          if hasattr(args, "mapping")
                                          else DEFAULT_MAPPING),
                         work_root=work_root)
        if args.sync_cmd == "plan":
            out = eng.register_delivery(
                args.source, args.delivery, seq=args.seq, kind=args.kind,
                staging_root=Path(args.staging), actor=args.actor)
        elif args.sync_cmd == "apply":
            out = eng.apply_delivery(args.source, args.delivery,
                                     staging_root=Path(args.staging),
                                     force_retry=args.force_retry)
        else:  # status
            out = eng.status(args.source)
        bad = isinstance(out, dict) and out.get("status") in ("rejected",
                                                              "failed")
        return {"sync": out}, (4 if bad else 0)
    finally:
        store.con.close()


def cmd_status(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        snaps = [dict(r) for r in store.con.execute(
            "SELECT id,kind,eddie_scan_id,discovery_status,"
            " unresolved_errors,taken_at FROM source_snapshot"
            " WHERE enterprise_id=? ORDER BY id", (args.enterprise,))]
        gens = [dict(r) for r in store.con.execute(
            "SELECT stage,generation,status,committed_at"
            " FROM knowledge_generation ORDER BY stage,generation")]
        counts = {t: store.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("entity", "fact", "relationship", "evidence")}
        out = {"snapshots": snaps, "generations": gens, "counts": counts,
               "freshness": api.freshness()}
        return (out, EXIT_OK)
    finally:
        store.close()


def cmd_entities(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        r = api.list_entities(etype=args.type, limit=args.limit,
                              offset=args.offset)
        return (r, EXIT_OK if r["status"] != "error" else EXIT_ERROR)
    finally:
        store.close()


def cmd_entity(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        return (api.get_entity(args.id), EXIT_OK)
    finally:
        store.close()


def cmd_resolve(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        r = api.resolve_source_identifier(args.system, args.id_type, args.value)
        # 'no_data' is a complete answer, not a partial run → exit OK;
        # the status field carries the distinction.
        return (r, EXIT_OK)
    finally:
        store.close()


def cmd_query(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        r = _run_query_op(api, args.op, _parse_params(args.param))
        return (r, EXIT_OK if r["ok"] else EXIT_ERROR)
    finally:
        store.close()


ALLOWED_OPS = {"capabilities", "list_entities", "find_entity",
               "get_entity",
               "resolve_source_identifier", "traverse", "evidence",
               "freshness", "coverage", "view_customer_orders",
               "view_product_inventory", "view_supplier_orders",
               "view_order_invoice_trace", "view_order_total",
               "view_unresolved_references", "search_documents",
               "search_hybrid",
               "view_document", "view_candidates", "view_conflicts",
               "view_history", "view_review_queue", "candidate_decide",
               "view_stale_dependencies",
               "source_register", "source_update", "source_observation",
               "source_get", "source_list",
               "impact_analysis", "invalidate_affected",
               "dq_assess", "dq_findings", "dq_summary", "dq_resolve",
               "workflow_register", "workflow_list", "workflow_run",
               "workflow_runs", "workflow_result",
               "anomaly_scan", "anomaly_exception_add",
               "anomaly_exception_remove", "anomaly_exceptions_list",
               "generations_list", "generations_compare",
               "memory_propose", "memory_approve", "memory_reject",
               "memory_get", "memory_list", "memory_audit",
               "ops_status", "ops_events", "sync_deliveries",
               "metric_describe",
               "metric_query", "metric_compare", "metric_snapshot"}

MAX_BATCH_CALLS = 20


def _parse_params(pairs):
    kwargs = {}
    for kv in pairs or []:
        if "=" not in kv:
            raise UsageError(f"--param expects key=value, got {kv!r}")
        k, v = kv.split("=", 1)
        try:
            kwargs[k] = json.loads(v)
        except json.JSONDecodeError:
            kwargs[k] = v
    return kwargs


def _run_query_op(api, op, kwargs):
    """Single execution path shared by query and batch (identical
    allowlist + envelope semantics; batch is never a side door)."""
    if not hasattr(api, op) or op.startswith("_"):
        raise UsageError(f"unknown query operation {op!r}")
    if op not in ALLOWED_OPS:
        raise UsageError(f"operation {op!r} is not on the allowlist")
    return getattr(api, op)(**kwargs)


def cmd_batch(args):
    """CD-002 §10: multiple allowlisted ops in ONE process.

    Every call goes through the exact same allowlist/validation as a
    standalone `query`; each result is an independent envelope. A bad
    call is recorded as an error envelope at its index; it never
    aborts the batch and never becomes a side door."""
    try:
        calls = json.loads(args.calls)
    except json.JSONDecodeError as e:
        raise UsageError(f"--calls must be JSON: {e}") from e
    if (not isinstance(calls, list) or not calls
            or len(calls) > MAX_BATCH_CALLS):
        raise UsageError(f"--calls must be a JSON array of 1.."
                         f"{MAX_BATCH_CALLS} items")
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        results = []
        any_err = False
        for i, c in enumerate(calls):
            if (not isinstance(c, dict) or "op" not in c
                    or not isinstance(c.get("args", {}), dict)):
                results.append({"ok": False, "operation": f"batch[{i}]",
                                "status": "error",
                                "error": "item must be {op, args{}}"})
                any_err = True
                continue
            try:
                r = _run_query_op(api, c["op"], c.get("args", {}))
            except Exception as e:      # per-call isolation
                r = {"ok": False, "operation": f"batch[{i}]:{c['op']}",
                     "status": "error",
                     "error": f"{type(e).__name__}: {e}"}
                results.append(r)
                any_err = True
                continue
            results.append(r)
        env = {"ok": not any_err, "operation": "batch",
               "status": "ok" if not any_err else "partial",
               "enterprise": args.enterprise,
               "data": {"results": results}}
        return (env, EXIT_OK if not any_err else EXIT_PARTIAL)
    finally:
        store.close()


def cmd_evidence(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        return (api.evidence(args.id), EXIT_OK)
    finally:
        store.close()


def cmd_docs(args):
    from .documents.ingest import ingest_documents, rebuild_index
    store = _open_store(args)
    try:
        if args.docs_action == "ingest":
            stats = ingest_documents(store, args.enterprise, args.dir,
                                     full=args.full)
            return ({"ok": True, "operation": "docs.ingest", "status": "ok",
                     "data": stats}, EXIT_OK)
        if args.docs_action == "reindex":
            n = rebuild_index(store, args.enterprise)
            return ({"ok": True, "operation": "docs.reindex",
                     "status": "ok", "data": {"passages_indexed": n}},
                    EXIT_OK)
        # status
        cur = store.con
        rows = cur.execute(
            "SELECT doc_type, status, COUNT(*) n FROM document"
            " WHERE enterprise_id=? GROUP BY doc_type, status"
            " ORDER BY doc_type, status", (args.enterprise,)).fetchall()
        npass = cur.execute(
            "SELECT COUNT(*) FROM doc_passage WHERE enterprise_id=?",
            (args.enterprise,)).fetchone()[0]
        nfts = cur.execute(
            "SELECT COUNT(*) FROM passage_fts WHERE enterprise_id=?",
            (args.enterprise,)).fetchone()[0]
        nmen = cur.execute(
            "SELECT COUNT(*) FROM relationship WHERE enterprise_id=?"
            " AND rel_type='DOC_MENTIONS' AND status='candidate'",
            (args.enterprise,)).fetchone()[0]
        return ({"ok": True, "operation": "docs.status", "status": "ok",
                 "data": {"by_type_status": [dict(r) for r in rows],
                          "passages": npass, "fts_rows": nfts,
                          "mention_candidates": nmen}}, EXIT_OK)
    finally:
        store.close()


def cmd_decide(args):
    """Explicit human decision on a candidate relationship (CD2-04).

    Only candidate rows can be decided; decisions are recorded in the
    relationship itself and audited in error_log (stage 'decide').
    A model verdict is never a decision: this command exists to be run
    by a human (or under explicit human procedure), not by EvA."""
    store = _open_store(args)
    try:
        row = store.con.execute(
            "SELECT id, rel_type, src_entity, dst_entity, status, method"
            " FROM relationship WHERE id=? AND enterprise_id=?",
            (args.rel_id, args.enterprise)).fetchone()
        if row is None:
            raise UsageError("no such relationship in this enterprise")
        if row["status"] != "candidate":
            raise UsageError(
                f"only candidate relationships can be decided (this one"
                f" is {row['status']!r})")
        new_status = {"confirm": "verified",
                      "reject": "rejected"}[args.decision]
        store.con.execute(
            "UPDATE relationship SET status=?, method=?,"
            " created_at=? WHERE id=?",
            (new_status,
             f"{row['method']}|human_{args.decision}",
             store.now(), row["id"]))
        store.con.execute(
            "INSERT INTO error_log(enterprise_id,stage,rel_path,record_no,"
            "error_type,message,created_at) VALUES(?,'decide',?,NULL,"
            "'candidate_decision',?,datetime('now'))",
            (args.enterprise,
             f"rel:{row['id']}:{row['rel_type']}:"
             f"{row['src_entity']}->{row['dst_entity']}",
             f"{args.decision}ed by {args.by}: {args.note}"))
        store.con.commit()
        return ({"ok": True, "operation": "decide", "status": "ok",
                 "data": {"relationship_id": row["id"],
                          "new_status": new_status}}, EXIT_OK)
    finally:
        store.close()


def cmd_embed(args):
    from .documents import embeddings as E
    store = _open_store(args)
    try:
        if args.embed_action == "run":
            try:
                stats = E.embed_passages(store, args.enterprise,
                                         args.provider)
            except E.EmbeddingError as exc:
                return ({"ok": False, "operation": "embed.run",
                         "status": "error", "error": str(exc)}, EXIT_ERROR)
            return ({"ok": True, "operation": "embed.run", "status": "ok",
                     "data": stats}, EXIT_OK)
        if args.embed_action == "query":
            try:
                res = E.vector_search(store, args.enterprise, args.provider,
                                      args.text, k=args.k)
            except E.EmbeddingError as exc:
                return ({"ok": False, "operation": "embed.query",
                         "status": "error", "error": str(exc)}, EXIT_ERROR)
            return ({"ok": True, "operation": "embed.query", "status": "ok",
                     "data": res}, EXIT_OK)
        # status
        cur = store.con
        rows = cur.execute(
            "SELECT provider, model, dim, semantic, COUNT(*) n,"
            " SUM(CASE WHEN text_sha256 = ("
            "   SELECT text_sha256 FROM doc_passage p WHERE p.id ="
            "   passage_embedding.passage_id) THEN 0 ELSE 1 END) stale"
            " FROM passage_embedding WHERE enterprise_id=?"
            " GROUP BY provider, model, dim, semantic",
            (args.enterprise,)).fetchall()
        return ({"ok": True, "operation": "embed.status", "status": "ok",
                 "data": {"providers": [dict(r) for r in rows],
                          "registered": sorted(E._PROVIDERS),
                          "note": "semantic=0 means NON-SEMANTIC stub "
                                  "vectors (structural tests only)"}},
                EXIT_OK)
    finally:
        store.close()


def cmd_report(args):
    store = _open_store(args)
    try:
        api = QueryAPI(store, args.enterprise)
        cur = store.con
        ent = args.enterprise
        rel_types = dict(cur.execute(
            "SELECT rel_type, COUNT(*) FROM relationship WHERE"
            " enterprise_id=? AND status='verified' GROUP BY 1", (ent,)))
        etypes = dict(cur.execute(
            "SELECT etype, COUNT(*) FROM entity WHERE enterprise_id=?"
            " GROUP BY 1", (ent,)))
        data = {
            "engine": "sophie", "version": __version__,
            "enterprise": args.enterprise,
            "freshness": api.freshness(),
            "entities_by_type": etypes,
            "entities_total": sum(etypes.values()),
            "relationships_verified_by_type": rel_types,
            "relationships_total_verified": sum(rel_types.values()),
            "identity_candidates_open": cur.execute(
                "SELECT COUNT(*) FROM entity_candidate WHERE enterprise_id=?"
                " AND status='candidate'", (ent,)).fetchone()[0],
            "facts_current": cur.execute(
                "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
                " AND status='current'", (ent,)).fetchone()[0],
            "facts_superseded": cur.execute(
                "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
                " AND status='superseded'", (ent,)).fetchone()[0],
            "facts_retracted": cur.execute(
                "SELECT COUNT(*) FROM fact WHERE enterprise_id=?"
                " AND status='retracted'", (ent,)).fetchone()[0],
            "reference_gaps": dict(cur.execute(
                "SELECT substr(message,1,instr(message,' id ')-1),"
                " COUNT(*) FROM error_log WHERE enterprise_id=?"
                " AND error_type='reference_gap' GROUP BY 1", (ent,))),
            "conflicted_attributes": cur.execute(
                "SELECT COUNT(*) FROM error_log WHERE enterprise_id=?"
                " AND error_type='fact_conflict'", (ent,)).fetchone()[0],
            "coverage": api.coverage()["data"]["rows"],
        }
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "sophie_report.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False))
        md = ["# SOPHiE knowledge fabric report",
              f"- enterprise: {args.enterprise}",
              f"- generation: {data['freshness']['provenance']['generation']}",
              f"- entities: {data['entities_total']}",
              f"- verified relationships: {data['relationships_total_verified']}",
              f"- identity candidates open (NOT verified): "
              f"{data['identity_candidates_open']}",
              f"- facts current: {data['facts_current']}",
              f"- reference gaps: {data['reference_gaps']}",
              f"- conflicted attributes: {data['conflicted_attributes']}",
              "- limitations: " + "; ".join(data["freshness"]["limitations"])]
        (out_dir / "sophie_report.md").write_text("\n".join(md) + "\n")
        return ({"ok": True, "files": [str(out_dir / "sophie_report.json"),
                                       str(out_dir / "sophie_report.md")]},
                EXIT_OK)
    finally:
        store.close()


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------
def build_parser():
    p = SophieParser(
        prog="sophie", description="SOPHiE — Connect everything your "
        "enterprise knows. (EDDiE discovers. SOPHiE connects.)")
    p.add_argument("--json", action="store_true",
                   help="machine-readable JSON output (accepted anywhere "
                        "on the command line)")
    p.add_argument("--quiet", action="store_true", help="no progress lines")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp, db=True):
        if db:
            sp.add_argument("--db", required=True, help="knowledge store path")
        sp.add_argument("--enterprise", default=DEFAULT_ENTERPRISE)

    sp = sub.add_parser("validate", help="validate an EDDiE discovery report")
    sp.add_argument("--report", required=True)
    sp.set_defaults(fn=cmd_validate, db=False)

    sp = sub.add_parser("capabilities")
    sp.set_defaults(fn=cmd_capabilities, db=False)

    sp = sub.add_parser("import-discovery",
                        help="import a discovery snapshot (contract v1)")
    sp.add_argument("--report", required=True)
    sp.add_argument("--corpus", required=True)
    sp.add_argument("--kind", choices=("full", "partial"), default="full")
    common(sp)
    sp.set_defaults(fn=cmd_import_discovery)

    sp = sub.add_parser("ingest", help="extract all datasets of latest snapshot")
    sp.add_argument("--corpus", required=True)
    sp.add_argument("--snapshot", type=int)
    sp.add_argument("--max-records", type=int, default=2_000_000)
    sp.add_argument("--max-file-mb", type=int, default=512,
                    help="extract files up to this size; larger → partial")
    common(sp)
    sp.set_defaults(fn=cmd_ingest)

    sp = sub.add_parser("build", help="full pipeline: import → extract → "
                        "knowledge build (normalize+resolve+connect)")
    sp.add_argument("--report", required=True)
    sp.add_argument("--corpus", required=True)
    sp.add_argument("--mapping", default=str(DEFAULT_MAPPING))
    sp.add_argument("--kind", choices=("full", "partial"), default="full")
    sp.add_argument("--max-records", type=int, default=2_000_000)
    sp.add_argument("--max-file-mb", type=int, default=512,
                    help="extract files up to this size; larger → partial")
    common(sp)
    sp.set_defaults(fn=cmd_build)

    sp = sub.add_parser("sync", help="knowledge synchronization (CD4-004):"
                                     " plan|apply|status for registered"
                                     " sources")
    sync_sub = sp.add_subparsers(dest="sync_cmd", required=True)
    sp_plan = sync_sub.add_parser("plan", help="register + diff a delivery")
    sp_apply = sync_sub.add_parser("apply", help="apply a planned delivery")
    sp_stat = sync_sub.add_parser("status", help="sync ledger status")
    for x in (sp_plan, sp_apply):
        x.add_argument("--source", required=True,
                       help="registered source_key")
        x.add_argument("--delivery", required=True,
                       help="stable delivery id (idempotency key)")
        x.add_argument("--staging", required=True,
                       help="directory with the delivered files")
        x.add_argument("--mapping", default=str(DEFAULT_MAPPING))
        x.add_argument("--eddie-bin", default=None,
                       help="path to the eddie CLI (default: sibling EDDiE)")
        x.add_argument("--work-root", default=None,
                       help="sync mirror root (default: <db-dir>/sync)")
    sp_plan.add_argument("--seq", type=int, required=True,
                         help="per-source delivery sequence (must advance)")
    sp_plan.add_argument("--kind", choices=("full", "partial"),
                         default="full")
    sp_plan.add_argument("--actor", required=True,
                         help="accountable principal registering delivery")
    sp_apply.add_argument("--force-retry", action="store_true")
    sp_stat.add_argument("--source", default=None)
    common(sp)
    sp.set_defaults(fn=cmd_sync)

    sp = sub.add_parser("status")
    common(sp)
    sp.set_defaults(fn=cmd_status)

    sp = sub.add_parser("entities")
    sp.add_argument("--type")
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--offset", type=int, default=0)
    common(sp)
    sp.set_defaults(fn=cmd_entities)

    sp = sub.add_parser("entity", help="get entity by canonical id")
    sp.add_argument("--id", type=int, required=True)
    common(sp)
    sp.set_defaults(fn=cmd_entity)

    sp = sub.add_parser("resolve", help="resolve source identifier")
    sp.add_argument("--system", required=True)
    sp.add_argument("--id-type", required=True)
    sp.add_argument("--value", required=True)
    common(sp)
    sp.set_defaults(fn=cmd_resolve)

    sp = sub.add_parser("query", help="allowlisted query operations")
    sp.add_argument("--op", required=True)
    sp.add_argument("--param", action="append", metavar="KEY=JSON_OR_STR")
    common(sp)
    sp.set_defaults(fn=cmd_query)

    sp = sub.add_parser("batch", help="multiple allowlisted ops, one "
                                      "process (CD-002 §10 transport)")
    sp.add_argument("--calls", required=True,
                    help='JSON array: [{"op": "...", "args": {...}}, ...]')
    common(sp)
    sp.set_defaults(fn=cmd_batch)

    sp = sub.add_parser("docs", help="unstructured document layer "
                                     "(ingest|status|reindex)")
    sp.add_argument("docs_action", choices=["ingest", "status", "reindex"])
    sp.add_argument("--dir", help="documents root (ingest)")
    sp.add_argument("--full", action="store_true",
                    help="authoritative export: absent current documents"
                         " are marked missing (never deleted)")
    common(sp)
    sp.set_defaults(fn=cmd_docs)

    sp = sub.add_parser("decide", help="explicit human decision on a"
                                       " candidate relationship")
    sp.add_argument("--rel-id", type=int, required=True)
    sp.add_argument("--decision", choices=["confirm", "reject"],
                    required=True)
    sp.add_argument("--by", required=True,
                    help="who made the decision (human identity/procedure)")
    sp.add_argument("--note", default="")
    common(sp)
    sp.set_defaults(fn=cmd_decide)

    sp = sub.add_parser("embed", help="vector layer (status|run|query); "
                                      "no model is authorized: 'hash-stub' "
                                      "is a NON-SEMANTIC test provider")
    sp.add_argument("embed_action", choices=["status", "run", "query"])
    sp.add_argument("--provider", default="null")
    sp.add_argument("--text", default="", help="query text (query)")
    sp.add_argument("--k", type=int, default=10)
    common(sp)
    sp.set_defaults(fn=cmd_embed)

    sp = sub.add_parser("evidence")
    sp.add_argument("--id", type=int, required=True)
    common(sp)
    sp.set_defaults(fn=cmd_evidence)

    sp = sub.add_parser("report", help="write fabric reports (JSON+MD)")
    sp.add_argument("--out", required=True)
    common(sp)
    sp.set_defaults(fn=cmd_report)

    sp = sub.add_parser("graph", help="self-contained bounded HTML graph")
    sp.add_argument("--out", required=True)
    sp.add_argument("--entity", type=int, default=None,
                    help="focus entity id (default: first Customer)")
    sp.add_argument("--max-nodes", type=int, default=250)
    common(sp)
    sp.set_defaults(fn=cmd_graph)

    # Documented SOP-012 deviation: normalize/connect are NOT separate stages
    # (they run inside atomic 'build'); the commands exist so the documented
    # surface resolves and explains itself instead of vanishing silently.
    for _folded in ("normalize", "connect"):
        sp = sub.add_parser(_folded,
                            help="folded into 'build' (documented "
                                 "SOP-012 deviation)")
        sp.set_defaults(fn=cmd_folded, db=False)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # global flags may appear anywhere on the command line
    use_json = "--json" in argv
    quiet = "--quiet" in argv
    argv = [a for a in argv if a not in ("--json", "--quiet")]
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        if e.code in (None, 0):
            return EXIT_OK
        return int(e.code) if isinstance(e.code, int) else EXIT_USAGE
    args.json = use_json
    args.quiet = quiet
    try:
        corporate_gate()          # synthetic passes; corporate fails closed
        args._corporate = mode() == "corporate"
    except SecurityError as e:
        payload = {"ok": False, "error": "security_refusal", "message": str(e)}
        print(json.dumps(payload) if args.json else
              f"SECURITY REFUSAL: {e}", file=sys.stderr)
        return EXIT_SECURITY
    try:
        payload, code = args.fn(args)
        if args.db if hasattr(args, "db") else False:
            payload.setdefault("db", args.db)
    except UsageError as e:
        payload = {"ok": False, "error": "usage", "message": str(e)}
        code = EXIT_USAGE
    except SecurityError as e:
        payload = {"ok": False, "error": "security_refusal", "message": str(e)}
        code = EXIT_SECURITY
    except ContractError as e:
        payload = {"ok": False, "error": "contract_violation",
                   "problems": [str(p) for p in e.problems]
                   if hasattr(e, "problems") else [str(e)]}
        code = EXIT_ERROR
    except QueryError as e:
        payload = {"ok": False, "error": "query_error", "message": str(e)}
        code = EXIT_USAGE
    except KeyboardInterrupt:
        payload = {"ok": False, "error": "interrupted",
                   "message": "interrupted; in-flight generation rolled back"}
        code = EXIT_INTERRUPTED
    except Exception as e:                       # sanitized: type + short str
        payload = {"ok": False, "error": "error",
                   "error_type": type(e).__name__,
                   "message": str(e)[:300]}
        code = EXIT_ERROR
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        if payload.get("ok") is False:
            err = payload.get("error") or "invalid"
            detail = payload.get("message") or payload.get("problems") \
                or payload.get("status")
            print(f"ERROR [{err}]: {detail}", file=sys.stderr)
        else:
            for line in _human_lines(payload):
                print(line)
        if code == EXIT_PARTIAL:
            print("[sophie] outcome: PARTIAL (see data)", file=sys.stderr)
    return code


def _human_lines(payload):
    out = []
    for k, v in payload.items():
        if isinstance(v, (dict, list)) and len(str(v)) > 120:
            out.append(f"{k}:")
            out.extend(f"  {json.dumps(v, ensure_ascii=False, default=str)[:200]}")
        else:
            out.append(f"{k}: {v}")
    return out


if __name__ == "__main__":
    sys.exit(main())

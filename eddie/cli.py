"""`eddie` command-line interface.

Human-friendly AND agent-friendly: with --json every command emits a
machine-parseable JSON document on stdout and nothing else (logs to stderr).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import (SCAN_OPTIONS_HELP, ScanOptions, default_db_path,
                     project_root)

EXIT_OK, EXIT_ERROR, EXIT_AUTH, EXIT_USAGE = 0, 1, 2, 3
# EDD-024 distinct machine-readable outcomes (exit code == JSON "status"
# == pipeline status; documented in README and the tool spec):
#   0 completed            success, no open analytical limitations
#   1 failed               execution error (see JSON message, scrubbed)
#   2 authorization_error  source path invalid/unreadable/refuses-root
#   3 usage                invalid CLI arguments
#   4 partial              ran, but analysis incomplete (stage failed,
#                          completed_partial, or unresolved errors)
#   5 security_refusal     explicit security policy refused execution
#   6 interrupted          KeyboardInterrupt; progress saved, resumable
EXIT_PARTIAL = 4
EXIT_SECURITY_REFUSAL = 5
EXIT_INTERRUPTED = 6


def _out(data, as_json: bool, text_fn=None) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    elif text_fn:
        text_fn(data)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _opts(args) -> ScanOptions:
    o = ScanOptions()
    for name in ("hash_mode", "inspect_level", "sample_rows", "max_depth",
                 "max_workers", "max_files", "follow_symlink_dirs"):
        v = getattr(args, name, None)
        if v is not None:
            setattr(o, name, v)
    errs = o.validate()
    if errs:
        print("eddie: invalid options: " + "; ".join(errs), file=sys.stderr)
        raise SystemExit(EXIT_USAGE)
    return o


def _resolve_scan(store, args):
    sid = getattr(args, "scan_id", None)
    src = getattr(args, "source", None)
    if sid:
        scan = store.get_scan(int(sid))
        if not scan:
            raise SystemExit(f"eddie: no scan with id {sid}")
        return scan
    if src:
        from .scanner import AuthorizationError
        root = str(Path(src).resolve())
        scan = (store.get_running_scan(root)
                or store.latest_completed_scan(root)
                or store.latest_scan())
        return scan
    return store.latest_scan()


# ------------------------------------------------------------------ commands
def _expand_formats(fmts):
    """--report-format all -> every format (aligned with `report --format all`)."""
    fmts = tuple(fmts or ())
    if "all" in fmts:
        return ("json", "csv", "markdown", "html")
    return fmts or ("markdown", "html", "json")


def cmd_discover(args) -> int:
    from .db import DataStore
    from .scanner import (AuthorizationError, Scanner,
                          SecurityRefusalError)
    store = DataStore(args.db)
    opts = _opts(args)
    prog = (lambda m: None) if args.quiet else (lambda m: print(m, file=sys.stderr))
    try:
        try:
            scanner = Scanner(store, opts, progress=prog,
                              dry_run=args.dry_run)
            scan_id, stats = scanner.scan(
                args.source, resume=not args.fresh, new_scan=args.fresh)
        except SecurityRefusalError as e:
            _out({"ok": False, "status": "security_refusal",
                  "exit_code": EXIT_SECURITY_REFUSAL,
                  "error": "security_refusal", "message": str(e)},
                 args.json)
            return EXIT_SECURITY_REFUSAL
        except AuthorizationError as e:
            _out({"ok": False, "status": "authorization_error",
                  "exit_code": EXIT_AUTH,
                  "error": "authorization_error", "message": str(e)},
                 args.json)
            return EXIT_AUTH
        except KeyboardInterrupt:
            _out({"ok": False, "status": "interrupted",
                  "exit_code": EXIT_INTERRUPTED, "error": "interrupted",
                  "message": ("inventory progress saved; re-run discover "
                              "to resume")}, args.json)
            return EXIT_INTERRUPTED
        result = {"command": "discover", "scan_id": scan_id,
                  "source": str(Path(args.source).resolve()),
                  "dry_run": args.dry_run, "stats": stats.as_dict()}
        if getattr(args, "full", False) and not args.dry_run:
            from .pipeline import run_pipeline
            pipe = run_pipeline(
                store, scan_id, opts, progress=prog,
                report_formats=_expand_formats(
                    getattr(args, "report_format", None)
                    or ("markdown", "html", "json")),
                out=getattr(args, "out", None),
                skip_completed=getattr(args, "resume", False))
            result["pipeline"] = pipe
            status = pipe["overall"]          # completed | partial
        else:
            status = "completed"
        # EDD-024: exit code, JSON status and pipeline status agree.
        code = EXIT_OK if status == "completed" else EXIT_PARTIAL
        result["ok"] = code == EXIT_OK
        result["status"] = status
        result["exit_code"] = code
        _out(result, args.json,
             lambda d: print(
                 f"Scan {d['scan_id']} {d['status']}: "
                 f"{d['stats']['files']} files, "
                 f"{d['stats']['errors']} errors"))
        return code
    finally:
        store.close()


def cmd_inventory(args) -> int:
    from .db import DataStore
    store = DataStore(args.db)
    scan = _resolve_scan(store, args)
    if not scan:
        _out({"ok": False, "error": "no_scans",
              "hint": "run: eddie discover --source PATH"}, args.json)
        return EXIT_ERROR
    sid = int(scan["scan_id"])
    conn = store.conn
    types = [dict(r) for r in conn.execute(
        "SELECT detected_type, COUNT(*) n, COALESCE(SUM(size),0) bytes "
        "FROM files WHERE scan_id=? GROUP BY detected_type ORDER BY n DESC",
        (sid,))]
    dirs = [dict(r) for r in conn.execute(
        "SELECT CASE WHEN instr(rel_path,'/')>0 THEN substr(rel_path,1,"
        "instr(rel_path,'/')-1) ELSE '(root)' END d, COUNT(*) n, "
        "COALESCE(SUM(size),0) bytes FROM files WHERE scan_id=? AND kind='file' "
        "GROUP BY d ORDER BY bytes DESC LIMIT ?", (sid, args.top or 30))]
    files = None
    if args.list:
        files = [dict(r) for r in conn.execute(
            "SELECT rel_path, kind, size, detected_type, sha256, status, error_type "
            "FROM files WHERE scan_id=? AND rel_path LIKE ? "
            "ORDER BY rel_path LIMIT ?",
            (sid, f"%{args.list}%", args.limit or 200))]
    data = {"ok": True, "command": "inventory", "scan": dict(scan),
            "by_type": types, "by_directory": dirs}
    if files is not None:
        data["files"] = files
    if args.csv_out:
        import csv
        with open(args.csv_out, "w", newline="", encoding="utf-8") as f:
            rows = [dict(r) for r in conn.execute(
                "SELECT rel_path,kind,size,ext,detected_type,detect_method,"
                "sha256,hash_mode,status,error_type FROM files WHERE scan_id=?",
                (sid,))]
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
        data["csv_out"] = args.csv_out

    def txt(d):
        sc = d["scan"]
        print(f"Scan {sc['scan_id']} — {sc['source_root']} [{sc['status']}]")
        print(f"{'type':<22}{'files':>8}{'bytes':>14}")
        for t in d["by_type"]:
            print(f"{str(t['detected_type']):<22}{t['n']:>8}{t['bytes']:>14}")
        print("\nTop-level directories:")
        for t in d["by_directory"]:
            print(f"  {t['d']:<40}{t['n']:>6} files {t['bytes']:>14} bytes")
        for fr in d.get("files", []):
            print(f"  {fr['rel_path']}  ({fr['detected_type']}, {fr['size']}B, "
                  f"{fr['status']})")
    _out(data, args.json, txt)
    return EXIT_OK


def cmd_analyze(args) -> int:
    from .analyze import analyze_scan
    from .config import stage_policy_hash
    from .db import DataStore
    store = DataStore(args.db)
    scan = _resolve_scan(store, args)
    if not scan:
        _out({"ok": False, "error": "no_scans"}, args.json)
        return EXIT_ERROR
    sid = int(scan["scan_id"])
    opts = _opts(args)
    prog = (lambda m: None) if args.quiet else (lambda m: print(m, file=sys.stderr))
    store.stage_start(sid, "inspect")
    try:
        stats = analyze_scan(store, sid, opts, progress=prog)
    except Exception as e:  # noqa: BLE001
        store.stage_finish(sid, "inspect", "failed",
                           detail={"error": f"{type(e).__name__}: {e}"},
                           policy_hash=stage_policy_hash("inspect", opts))
        raise
    store.stage_finish(sid, "inspect",
                       "completed_partial" if stats.get("errors")
                       else "completed",
                       records=stats.get("inspected"), detail=stats,
                       policy_hash=stage_policy_hash("inspect", opts))
    if args.full or args.entities:
        from . import entities
        try:
            store.rebuild_contents(sid)
            estats = entities.discover(store, sid, progress=prog,
                                       limits=opts.rel_limits,
                                       policy_hash=stage_policy_hash(
                                           "entities", opts))
            stats["entities"] = estats
        except Exception as e:  # noqa: BLE001
            store.stage_finish(sid, "entities", "failed",
                               detail={"error": f"{type(e).__name__}: {e}"},
                               policy_hash=stage_policy_hash(
                                   "entities", opts))
            raise
    _out({"ok": True, "command": "analyze", "scan_id": sid, "stats": stats},
         args.json,
         lambda d: print(f"Analyzed scan {d['scan_id']}: {d['stats']}"))
    return EXIT_OK


def _stage_run(store, sid, name, fn, records_key=None, prog=None,
               self_managed=False, policy_hash=None):
    """Run one analytical stage with explicit state recording (EDD-004):
    a failure is recorded as FAILED, never as an empty success. For
    self-managed stages (generation commit) the stage state is written
    atomically INSIDE fn (EDD-022); the wrapper only records failures
    that happen before the commit."""
    if not self_managed:
        store.stage_start(sid, name)
    try:
        res = fn()
    except Exception as e:  # noqa: BLE001
        store.stage_finish(sid, name, "failed",
                           detail={"error": f"{type(e).__name__}: {e}"},
                           policy_hash=policy_hash)
        raise
    if self_managed:
        return res
    store.stage_finish(sid, name, "completed",
                       records=res.get(records_key) if records_key else None,
                       detail=res, policy_hash=policy_hash)
    return res


def cmd_classify(args) -> int:
    from .classify import classify_scan
    from .config import stage_policy_hash
    from .db import DataStore
    store = DataStore(args.db)
    scan = _resolve_scan(store, args)
    if not scan:
        _out({"ok": False, "error": "no_scans"}, args.json)
        return EXIT_ERROR
    sid = int(scan["scan_id"])
    prog = (lambda m: None) if args.quiet else (lambda m: print(m, file=sys.stderr))
    opts = _opts(args)
    result = _stage_run(
        store, sid, "classify",
        lambda: classify_scan(store, sid, progress=prog,
                              policy_hash=stage_policy_hash("classify",
                                                            opts)),
        records_key="files", self_managed=True,
        policy_hash=stage_policy_hash("classify", opts))
    extras = {}
    if args.quality:
        from .quality import assess_scan
        extras["quality"] = _stage_run(
            store, sid, "quality",
            lambda: assess_scan(store, sid, progress=prog,
                                policy_hash=stage_policy_hash("quality",
                                                              opts)),
            records_key="files_assessed", self_managed=True,
            policy_hash=stage_policy_hash("quality", opts))
    if args.sensitive:
        from .sensitive import sensitive_scan
        extras["sensitive"] = _stage_run(
            store, sid, "sensitive",
            lambda: sensitive_scan(store, sid, opts, progress=prog,
                                   policy_hash=stage_policy_hash(
                                       "sensitive", opts)),
            records_key="files_scanned", self_managed=True,
            policy_hash=stage_policy_hash("sensitive", opts))
    if args.entities:
        from . import entities

        def _ent():
            store.rebuild_contents(sid)
            r = entities.discover(store, sid, progress=prog,
                                  limits=opts.rel_limits,
                                  policy_hash=stage_policy_hash("entities",
                                                                opts))
            return r
        extras["entities"] = _stage_run(store, sid, "entities", _ent,
                                        records_key="relationships",
                                        self_managed=True,
                                        policy_hash=stage_policy_hash(
                                            "entities", opts))
    _out({"ok": True, "command": "classify", "scan_id": sid,
          "result": result, **extras}, args.json,
         lambda d: print(f"Classified: {d['result']}"))
    return EXIT_OK


def cmd_report(args) -> int:
    from .db import DataStore
    from .reports import write_report
    store = DataStore(args.db)
    scan = _resolve_scan(store, args)
    if not scan:
        _out({"ok": False, "error": "no_scans"}, args.json)
        return EXIT_ERROR
    sid = int(scan["scan_id"])
    fmts = ["json", "csv", "markdown", "html"] if args.format == "all" \
        else [args.format]
    paths = []

    def _rep():
        for f in fmts:
            p = write_report(store, sid, f, args.out)
            paths.append(str(p))
        return {"written": True, "paths": paths}
    _stage_run(store, sid, "report", _rep)
    _out({"ok": True, "command": "report", "scan_id": sid, "files": paths},
         args.json,
         lambda d: [print(f"Report written: {p}") for p in d["files"]])
    return EXIT_OK


def cmd_status(args) -> int:
    from .db import DataStore
    store = DataStore(args.db)
    conn = store.conn
    scans = []
    for r in conn.execute(
            "SELECT scan_id, source_root, status, started_at, finished_at, "
            "files_seen, bytes_seen, errors, run_new, run_changed, "
            "run_unchanged, run_errors, run_gone FROM scans "
            "ORDER BY scan_id DESC LIMIT 20"):
        d = dict(r)
        # EDD-001: current inventory truth (files table), never the
        # possibly-stale scans counter alone
        d["inventory"] = store.scan_totals(int(r["scan_id"]))
        stages = store.get_stages(int(r["scan_id"]))
        d["stages"] = {}
        d["generations"] = {}
        for k, v in stages.items():
            stale = int(v.get("stale") or 0)
            d["stages"][k] = v["status"] + (" (stale)" if stale else "")
            g = store.current_gen(int(r["scan_id"]), k)
            if g is not None:
                d["generations"][k] = g
        scans.append(d)
    pending = conn.execute(
        "SELECT COUNT(*) n FROM files WHERE inspected=0 AND kind='file' "
        "AND status='ok' AND scan_id=(SELECT MAX(scan_id) FROM scans)").fetchone()["n"]
    db_bytes = Path(args.db).stat().st_size if Path(args.db).exists() else 0
    data = {"ok": True, "command": "status", "project_root": str(project_root()),
            "db_path": str(args.db), "db_bytes": db_bytes,
            "definitions": {
                "inventory": "current cumulative records for this scan "
                             "(files table; NOT reset by incremental runs)",
                "latest_run": "what the most recent discover execution "
                              "changed (new/changed/unchanged/gone/errors)"},
            "scans": scans, "pending_inspection": pending,
            "interrupted_scans": [s["scan_id"] for s in scans
                                  if s["status"] == "running"]}

    def txt(d):
        print(f"EDDiE {__version__} · db={d['db_path']} "
              f"({db_bytes} bytes)")
        for s in d["scans"]:
            inv = s["inventory"]
            print(f"  scan {s['scan_id']}: {s['source_root']} "
                  f"[{s['status']}]")
            print(f"    inventory: {inv['files']} files "
                  f"({inv['unique_contents']} unique contents, "
                  f"{inv['bytes']} bytes), {inv['dirs']} dirs, "
                  f"{inv['symlinks']} symlinks, {inv['inspected']} inspected, "
                  f"{inv['files_error']} errors, {inv['files_gone']} gone")
            print(f"    latest run: +{s['run_new']} new, "
                  f"{s['run_changed']} changed, {s['run_unchanged']} "
                  f"unchanged, -{s['run_gone']} gone, "
                  f"{s['run_errors']} errors")
            if s["stages"]:
                st = ", ".join(f"{k}={v}" for k, v in s["stages"].items())
                print(f"    stages: {st}")
        if not d["scans"]:
            print("  (no scans yet)")
    _out(data, args.json, txt)
    return EXIT_OK


def cmd_validate(args) -> int:
    from .adapters import load_builtin, REGISTRY
    from .db import DataStore
    checks: list[dict] = []

    def check(name, fn):
        try:
            detail = fn()
            checks.append({"check": name, "status": "pass",
                           "detail": str(detail) if detail else ""})
        except Exception as e:  # noqa: BLE001
            checks.append({"check": name, "status": "fail",
                           "detail": f"{type(e).__name__}: {e}"})

    check("python>=3.11", lambda: sys.version.split()[0])
    check("adapters_load", lambda: len(REGISTRY) or load_builtin()
          or len(REGISTRY))
    check("db_open_and_schema", lambda: DataStore(args.db).get_meta(
        "schema_version"))
    ds = DataStore(args.db)
    check("db_integrity", lambda: ds.conn.execute(
        "PRAGMA integrity_check").fetchone()[0])
    check("reports_dir_writable", lambda: (project_root() / "reports"))
    src = getattr(args, "source", None)
    if src:
        def _src():
            p = Path(src)
            if not p.is_dir():
                raise ValueError(f"not a directory: {src}")
            import os
            if not os.access(p, os.R_OK):
                raise PermissionError(f"not readable: {src}")
            return "readable"
        check("source_readable", _src)
    ok = all(c["status"] == "pass" for c in checks)
    _out({"ok": ok, "command": "validate", "checks": checks}, args.json,
         lambda d: [print(f"  [{c['status'].upper()}] {c['check']}: {c['detail']}"
                          ) for c in d["checks"]])
    return EXIT_OK if ok else EXIT_ERROR


def cmd_keys(args) -> int:
    """Pseudonymization key management (EDD-014). The key value is NEVER
    printed - only its version/source, which is not secret."""
    from .identity import generate_key_file, get_provider, reset_provider
    if args.keys_action == "generate":
        target = args.file or str(project_root() / "secrets" / "pseudo.key")
        p = generate_key_file(target, version=args.version)
        reset_provider()
        _out({"ok": True, "command": "keys.generate",
              "key_file": str(p), "version": args.version,
              "note": "key material written to file (mode 0600) and never "
                      "printed; store outside all discovery sources; "
                      "rotation = new versioned key + reprocess"},
             args.json,
             lambda d: print(f"Pseudonym key written: {d['key_file']} "
                             f"(version {d['version']}, mode 0600)"))
        return EXIT_OK
    # status: current provider resolution, without key material
    from .identity import CorporateKeyError
    try:
        prov = get_provider()
    except CorporateKeyError as e:
        _out({"ok": False, "command": "keys.status",
              "status": "security_refusal",
              "corporate_validation": "FAILED",
              "reason": str(e)[:400],
              "note": "key material never printed; fix provisioning and "
                      "re-run"}, args.json,
             lambda d: print(f"corporate key validation FAILED: "
                             f"{d['reason']}"))
        return EXIT_SECURITY_REFUSAL
    blk = prov.identity_block()
    _out({"ok": True, "command": "keys.status", "identity": blk}, args.json,
         lambda d: (print(f"scheme: {blk['scheme']}"),
                    print(f"scope: {blk['scope']}"),
                    print(f"key version: {blk['key_version'] or '(none)'}"),
                    print(f"key source: {blk['key_source']}"),
                    *[print(f"  warning: {w}") for w in blk['warnings']]))
    return EXIT_OK


def cmd_capabilities(args) -> int:
    from .adapters import load_builtin, REGISTRY
    load_builtin()
    matrix = []
    for a in REGISTRY:
        matrix.append({"adapter": a.id, "types": sorted(a.types),
                       "support": {"full": "fully supported",
                                   "partial": "partial support",
                                   "meta": "metadata-only"}.get(
                           a.capability, a.capability)})
    planned = [
        {"type": t, "support": "planned"} for t in
        ("parquet", "pst", "7z", "rar", "doc", "xls", "ppt", "msg",
         "dwg", "dxf", "step", "epub")
    ]
    unsupported = [{"type": t, "support": "unsupported (v0.1)"}
                   for t in ("exe/dll/macros", "encrypted containers",
                             "proprietary DB backups (rmn/bak/df)",
                             "audio/video media")]
    data = {"ok": True, "command": "capabilities", "version": __version__,
            "implemented": matrix, "planned": planned,
            "unsupported": unsupported}

    def txt(d):
        print(f"EDDiE {d['version']} capability matrix\n")
        for m in d["implemented"]:
            print(f"  {m['adapter']:<16} {m['support']:<18} "
                  f"{', '.join(m['types'])}")
        print("\n  planned  :", ", ".join(p["type"] for p in d["planned"]))
        print("  unsupported:", ", ".join(u["type"] for u in d["unsupported"]))
    _out(data, args.json, txt)
    return EXIT_OK


def cmd_gen_synth(args) -> int:
    from scripts.generate_synthetic import generate
    out = Path(args.out or (project_root() / "synthetic" / "MR-sample"))
    stats = generate(out, seed=args.seed)
    _out({"ok": True, "command": "gen-synth", "output": str(out), "stats": stats},
         args.json, lambda d: print(f"Synthetic corpus: {d['output']} ({d['stats']})"))
    return EXIT_OK


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eddie",
        description="EDDiE - Enterprise Data Discovery Engine (GLINX). "
                    "Discover what your enterprise knows.",
        epilog=SCAN_OPTIONS_HELP)
    p.add_argument("--version", action="version",
                   version=f"EDDiE {__version__} (GLINX)")
    p.add_argument("--db", default=str(default_db_path()),
                   help="discovery database path (default: data/eddie.db)")
    p.add_argument("--json", action="store_true",
                   help="machine-readable JSON output on stdout")
    p.add_argument("--quiet", action="store_true", help="suppress progress")
    global_flags = argparse.ArgumentParser(add_help=False)
    global_flags.add_argument("--db", default=argparse.SUPPRESS)
    global_flags.add_argument("--json", action="store_true",
                              default=argparse.SUPPRESS)
    global_flags.add_argument("--quiet", action="store_true",
                              default=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)

    def addsp(name, **kw):
        return sub.add_parser(name, parents=[global_flags], **kw)

    def add_scan_opts(sp):
        sp.add_argument("--hash", dest="hash_mode",
                        choices=["full", "headtail", "none"],
                        help="SHA-256 hashing mode (default full)")
        sp.add_argument("--inspect-level", dest="inspect_level",
                        choices=["none", "metadata", "sample"],
                        help="content inspection depth (default sample)")
        sp.add_argument("--sample-rows", type=int, help="tabular sample rows")
        sp.add_argument("--max-depth", type=int, help="directory depth limit")
        sp.add_argument("--max-files", type=int,
                        help="stop after N files (0=unlimited)")
        sp.add_argument("--workers", dest="max_workers", type=int,
                        help="bounded IO workers (default 4)")
        sp.add_argument("--follow-symlink-dirs", dest="follow_symlink_dirs",
                        action="store_true",
                        help="traverse symlinks ONLY if they resolve inside "
                             "the source root")

    sp = addsp("discover", help="scan an authorized source directory")
    sp.add_argument("--source", required=True,
                    help="AUTHORIZED source directory (never scans "
                         "automatically elsewhere)")
    sp.add_argument("--fresh", action="store_true",
                    help="start a new scan instead of resuming")
    sp.add_argument("--dry-run", action="store_true",
                    help="walk and report without writing the inventory")
    sp.add_argument("--full", action="store_true",
                    help="comprehensive workflow: after discovery run "
                         "inspect, classify, quality, sensitive, entities "
                         "and report generation (stage states recorded)")
    sp.add_argument("--resume", action="store_true",
                    help="with --full: skip stages already completed for "
                         "this scan instead of re-running them")
    sp.add_argument("--report-format", action="append",
                    choices=("json", "csv", "markdown", "html", "all"),
                    help="with --full: report format(s); repeatable; "
                         "'all' = json,csv,markdown,html "
                         "(default markdown, html, json)")
    sp.add_argument("--out",
                    help="with --full: destination directory for every "
                         "requested report format (default: reports/). "
                         "Standalone 'report --out' behaviour unchanged")
    add_scan_opts(sp)
    sp.set_defaults(fn=cmd_discover)

    sp = addsp("inventory", help="show inventory for a scan")
    sp.add_argument("--source")
    sp.add_argument("--scan-id", type=int)
    sp.add_argument("--list", metavar="PATTERN",
                    help="list files matching substring")
    sp.add_argument("--limit", type=int)
    sp.add_argument("--top", type=int)
    sp.add_argument("--csv-out", help="also write full inventory CSV here")
    sp.set_defaults(fn=cmd_inventory)

    sp = addsp("analyze",
               help="run format adapters over scanned files")
    sp.add_argument("--source")
    sp.add_argument("--scan-id", type=int)
    sp.add_argument("--full", action="store_true",
                    help="also run entity/relationship discovery")
    sp.add_argument("--entities", action="store_true")
    add_scan_opts(sp)
    sp.set_defaults(fn=cmd_analyze)

    sp = addsp("classify",
               help="classify inspected files into business categories")
    sp.add_argument("--source")
    sp.add_argument("--scan-id", type=int)
    sp.add_argument("--quality", action="store_true",
                    help="also run quality assessment")
    sp.add_argument("--sensitive", action="store_true",
                    help="also run sensitive-info scan (masked output)")
    sp.add_argument("--entities", action="store_true",
                    help="also run entity/relationship discovery")
    add_scan_opts(sp)
    sp.set_defaults(fn=cmd_classify)

    sp = addsp("report", help="generate discovery report")
    sp.add_argument("--source")
    sp.add_argument("--scan-id", type=int)
    sp.add_argument("--format", default="html",
                    choices=["json", "csv", "markdown", "html", "all"])
    sp.add_argument("--out", help="output directory (default: reports/)")
    sp.set_defaults(fn=cmd_report)

    sp = addsp("status", help="scan status and pending work")
    sp.set_defaults(fn=cmd_status)

    sp = addsp("validate", help="self-check environment and database")
    sp.add_argument("--source", help="also verify a source path is readable")
    sp.set_defaults(fn=cmd_validate)

    sp = addsp("keys", help="pseudonymization key management (never "
                            "prints key material)")
    sp.add_argument("keys_action", choices=["generate", "status"],
                    nargs="?", default="status")
    sp.add_argument("--file", help="with generate: key file path "
                    "(default: <project>/secrets/pseudo.key, mode 0600)")
    sp.add_argument("--version", default="v1",
                    help="key version label (rotation = bump and "
                         "reprocess identities)")
    sp.set_defaults(fn=cmd_keys)

    sp = addsp("capabilities", help="format capability matrix")
    sp.set_defaults(fn=cmd_capabilities)

    sp = addsp("gen-synth",
               help="generate the synthetic enterprise corpus (dev)")
    sp.add_argument("--out", help="target directory (default synthetic/MR-sample)")
    sp.add_argument("--seed", type=int, default=20261204)
    sp.set_defaults(fn=cmd_gen_synth)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        # EDD-032: corporate mode fails CLOSED before any work starts.
        # 'keys' is exempt: it is the operator-facing diagnostic that
        # must stay runnable precisely when provisioning is broken.
        from .identity import CorporateKeyError as _CKE, get_provider
        if getattr(args, "fn", None) is not cmd_keys:
            try:
                get_provider()
            except _CKE as e:
                from .sensitive import scrub_text
                msg = {"ok": False, "status": "security_refusal",
                       "exit_code": EXIT_SECURITY_REFUSAL,
                       "error": "corporate_key_error",
                       "message": scrub_text(str(e))[:400]}
                if getattr(args, "json", False):
                    print(json.dumps(msg))
                else:
                    print(f"eddie: security refusal: {msg['message']}",
                          file=sys.stderr)
                return EXIT_SECURITY_REFUSAL
        return args.fn(args)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\neddie: interrupted; progress is saved, re-run discover to "
              "resume", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as e:  # noqa: BLE001
        from .sensitive import scrub_text
        msg_text = scrub_text(f"{type(e).__name__}: {e}")[:400]
        msg = {"ok": False, "status": "failed", "error": type(e).__name__,
               "exit_code": EXIT_ERROR, "message": msg_text}
        if getattr(args, "json", False):
            print(json.dumps(msg))
        else:
            print(f"eddie error: {msg_text}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())

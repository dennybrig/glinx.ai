"""Comprehensive discovery orchestration (EDD-004; hardened EDD-020/022;
v0.1.3 EDD-026/027/029/030/031).

run_pipeline() chains the analytical stages after a filesystem scan:
inspect -> classify -> quality -> sensitive -> entities(+contents) ->
report. Every stage records an explicit completion state in
scan_stages:

  completed            stage ran and finished cleanly
  completed_partial    stage ran but produced partial results (budget
                       exhaustion, unreadable files) - never silently OK
  failed               stage raised; its section must show as FAILED,
                       never as "0 findings"; for generation-managed
                       stages the previous generation stays current
  (no row)             stage never executed -> report renders NOT_EXECUTED

Generation-managed stages (classify/quality/sensitive/entities) commit
their own atomic result generation + stage state via
DataStore.commit_generation; the orchestrator must NOT double-write
their state (self_managed). 'inspect' maintains one current row per
file; its generation pointer counts completed inspection executions
(EDD-031, documented in db.bump_current_gen).

Disposition vs outcome (EDD-029): a stage result carries "status"
(ran-completed / ran-partial / failed / skipped) AND, when skipped, the
"analytical_outcome" of the result it is skipping on. The overall
pipeline outcome is computed from analytical outcomes, never from
execution dispositions: skipping a stage never turns an incomplete
analysis into a complete one.

Unresolved limitations (EDD-030): cumulative inspection errors travel
with the inspect stage and keep the overall outcome 'partial' until
resolved, even when the latest run itself saw zero errors.

Report freshness (EDD-027): a previously generated report is reused
(only under --resume) when EVERY dependency matches - inventory
revision, analytical generation ids and statuses, policy hashes,
unresolved-error count, requested formats, requested destination and
report schema version - AND the recorded artifacts still exist on disk.
A missing artifact is never a successful reuse.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

STAGES = ("inspect", "classify", "quality", "sensitive", "entities",
          "report")
SELF_MANAGED = frozenset({"classify", "quality", "sensitive", "entities"})
ANALYTICAL = ("inspect", "classify", "quality", "sensitive", "entities")


def report_dependencies(store, scan_id: int, report_formats, out) -> dict:
    """Fingerprint of everything a rendered report represents (EDD-027).
    Two reports with identical fingerprints render identical numbers."""
    from .config import REPORT_SCHEMA_VERSION
    stages = store.get_stages(scan_id)
    return {
        "inventory_revision": store.get_invrev(scan_id),
        "analytical_generations": {s: store.current_gen(scan_id, s)
                                   for s in ANALYTICAL},
        "stage_status": {s: (stages.get(s) or {}).get("status")
                         for s in ANALYTICAL},
        "policy_hashes": {s: (stages.get(s) or {}).get("policy_hash")
                          for s in ANALYTICAL},
        "unresolved_errors": store.unresolved_inspection_errors(scan_id),
        "formats": sorted(set(report_formats)),
        "out": str(Path(out).resolve()) if out else "reports/",
        "report_schema_version": REPORT_SCHEMA_VERSION,
    }


def _report_reuse(store, scan_id: int, deps: dict) -> tuple[bool, str]:
    """(fresh, reason). Fresh only if the previous report was completed
    under identical dependencies AND every recorded artifact exists."""
    row = store.get_stages(scan_id).get("report")
    if not row or row.get("status") != "completed":
        return False, "never_generated_or_not_completed"
    try:
        detail = json.loads(row.get("detail_json") or "{}")
    except (TypeError, ValueError):
        return False, "detail_unreadable"
    prior_deps = detail.get("dependencies")
    if not prior_deps:
        return False, "no_dependency_record"
    if prior_deps != deps:
        return False, "dependencies_changed"
    paths = detail.get("paths") or []
    if not paths:
        return False, "no_artifact_record"
    missing = [p for p in paths if not Path(p).is_file()]
    if missing:
        return False, "artifacts_missing"
    return True, "dependencies_match_and_artifacts_present"


def run_pipeline(store, scan_id: int, opt, *, progress=None,
                 report_formats=("html",), out=None,
                 skip_completed: bool = False) -> dict:
    progress = progress or (lambda m: None)
    from .analyze import analyze_scan
    from .classify import classify_scan
    from .config import stage_policy_hash
    from .quality import assess_scan
    from .sensitive import sensitive_scan
    from . import entities as entity_mod
    from .reports import write_report

    results: dict[str, dict] = {}

    from . import identity as _identity

    def _ph(name):
        """Stage policy hash. Pseudonym-producing stages additionally
        bake in the identity fingerprint, so a key, key-version, scope
        or scheme change invalidates exactly those stages (EDD-032)."""
        if name in ("sensitive", "entities"):
            return stage_policy_hash(
                name, opt,
                extra={"identity":
                       _identity.get_provider().rotation_fingerprint()})
        return stage_policy_hash(name, opt)

    def stage(name, fn, records_key=None, partial_when=None,
              self_managed=False, check_fresh=True):
        ph = _ph(name)
        if (check_fresh and skip_completed
                and store.stage_is_fresh(scan_id, name, ph)):
            prior = store.get_stages(scan_id).get(name, {})
            # EDD-029: execution disposition (skipped) separated from
            # the analytical outcome being carried over.
            results[name] = {"status": "skipped",
                             "analytical_outcome": prior.get(
                                 "status", "completed"),
                             "records": prior.get("records")}
            progress(f"[eddie] stage {name}: fresh+completed, skipping")
            return
        if not self_managed:
            store.stage_start(scan_id, name)
        progress(f"[eddie] stage {name}: start")
        try:
            res = fn()
        except Exception as e:  # noqa: BLE001 - record, keep pipeline alive
            store.stage_finish(
                scan_id, name, "failed",
                detail={"error": f"{type(e).__name__}: {e}"},
                policy_hash=ph)
            results[name] = {"status": "failed",
                             "error": f"{type(e).__name__}: {e}"}
            progress(f"[eddie] stage {name}: FAILED ({e})")
            return
        if self_managed:
            # state already committed atomically with the generation
            cur = store.get_stages(scan_id).get(name, {})
            status = cur.get("status", "completed")
            records = cur.get("records")
        else:
            records = res.get(records_key) if records_key else None
            status = "completed"
            if partial_when and partial_when(res):
                status = "completed_partial"
            store.stage_finish(scan_id, name, status, records=records,
                               detail=dict(res), policy_hash=ph)
        results[name] = {"status": status, "records": records,
                         "detail": res}
        progress(f"[eddie] stage {name}: {status}"
                 + (f" ({records} records)" if records is not None else ""))

    def _inspect():
        res = analyze_scan(store, scan_id, opt, progress=progress)
        # EDD-030: run statistics alone must not represent coverage.
        # Cumulative unresolved errors travel with the stage result.
        res["open_errors"] = store.unresolved_inspection_errors(scan_id)
        # EDD-031: inspect provenance - its generation counts completed
        # inspection executions (row-level freshness is invrev-based).
        res["inspection_generation"] = store.bump_current_gen(
            scan_id, "inspect")
        return res

    stage("inspect", _inspect, records_key="inspected",
          partial_when=lambda r: (r.get("errors", 0) > 0
                                  or r.get("open_errors", 0) > 0))
    stage("classify", lambda: classify_scan(
        store, scan_id, progress=progress,
        policy_hash=stage_policy_hash("classify", opt)),
        self_managed=True)
    stage("quality", lambda: assess_scan(
        store, scan_id, progress=progress,
        policy_hash=stage_policy_hash("quality", opt)),
        self_managed=True)
    stage("sensitive", lambda: sensitive_scan(
        store, scan_id, opt, progress=progress,
        policy_hash=_ph("sensitive")),
        self_managed=True)

    def _entities():
        contents = store.rebuild_contents(scan_id)
        out = entity_mod.discover(store, scan_id, progress=progress,
                                  limits=getattr(opt, "rel_limits", None),
                                  policy_hash=_ph("entities"))
        out.update(contents)
        return out
    stage("entities", _entities, self_managed=True)

    deps = report_dependencies(store, scan_id, report_formats, out)

    def _report():
        paths = []
        for fmt in report_formats:
            paths.append(str(write_report(store, scan_id, fmt, out)))
        return {"written": True, "paths": paths, "dependencies": deps}

    report_skipped = False
    if skip_completed:
        fresh, reason = _report_reuse(store, scan_id, deps)
        if fresh:
            prior = store.get_stages(scan_id).get("report", {})
            try:
                prior_paths = json.loads(
                    prior.get("detail_json") or "{}").get("paths", [])
            except (TypeError, ValueError):
                prior_paths = []
            results["report"] = {"status": "skipped",
                                 "analytical_outcome": "completed",
                                 "reuse_reason": reason,
                                 "paths": prior_paths}
            report_skipped = True
            progress("[eddie] stage report: dependencies unchanged and "
                     "artifacts present, reusing")
        else:
            progress(f"[eddie] stage report: regenerating ({reason})")
    if not report_skipped:
        # EDD-027: the dependency fingerprint above is the ONLY
        # freshness authority for 'report' - never fall back to the
        # generic stage_is_fresh (it ignores destination, formats and
        # artifact existence).
        stage("report", _report, records_key=None, check_fresh=False)

    # Overall outcome from ANALYTICAL OUTCOMES only (EDD-029): skipped
    # stages contribute the outcome they carry, never 'completed'.
    outcomes = [r.get("analytical_outcome", r["status"])
                for r in results.values()]
    unresolved = store.unresolved_inspection_errors(scan_id)
    overall = "completed"
    if any(o == "failed" for o in outcomes):
        overall = "partial"
    elif any(o == "completed_partial" for o in outcomes):
        overall = "partial"
    elif unresolved > 0:
        # EDD-030: open coverage limitations keep the result honest.
        overall = "partial"
    return {"overall": overall, "stages": results,
            "unresolved_errors": unresolved,
            "partial": overall != "completed"}

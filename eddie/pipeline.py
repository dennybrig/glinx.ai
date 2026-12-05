"""Comprehensive discovery orchestration (EDD-004, hardened in EDD-020/022).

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
their state (self_managed).

--resume freshness (EDD-020): a stage is skipped ONLY when completed,
NOT stale (inventory unchanged since) and produced under an identical
analysis policy fingerprint. Idempotency and freshness are separate
guarantees.
"""
from __future__ import annotations

import sys

STAGES = ("inspect", "classify", "quality", "sensitive", "entities",
          "report")
SELF_MANAGED = frozenset({"classify", "quality", "sensitive", "entities"})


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

    def stage(name, fn, records_key=None, partial_when=None,
              self_managed=False):
        ph = stage_policy_hash(name, opt)
        if skip_completed and store.stage_is_fresh(scan_id, name, ph):
            prior = store.get_stages(scan_id).get(name, {})
            results[name] = {"status": "skipped_already_completed",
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

    stage("inspect", lambda: analyze_scan(store, scan_id, opt,
                                          progress=progress),
          records_key="inspected",
          partial_when=lambda r: r.get("errors", 0) > 0)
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
        policy_hash=stage_policy_hash("sensitive", opt)),
        self_managed=True)

    def _entities():
        contents = store.rebuild_contents(scan_id)
        out = entity_mod.discover(store, scan_id, progress=progress,
                                  limits=getattr(opt, "rel_limits", None),
                                  policy_hash=stage_policy_hash(
                                      "entities", opt))
        out.update(contents)
        return out
    stage("entities", _entities, self_managed=True)

    def _report():
        paths = []
        for fmt in report_formats:
            paths.append(str(write_report(store, scan_id, fmt, out)))
        return {"written": True, "paths": paths}
    stage("report", _report, records_key=None)

    overall = "completed"
    statuses = [r["status"] for r in results.values()]
    if any(s == "failed" for s in statuses):
        overall = "partial"
    elif any(s == "completed_partial" for s in statuses):
        overall = "partial"
    return {"overall": overall, "stages": results,
            "partial": overall != "completed"}

"""Comprehensive discovery orchestration (EDD-004).

run_pipeline() chains the analytical stages after a filesystem scan:
inspect -> classify -> quality -> sensitive -> entities(+contents) ->
report. Every stage records an explicit completion state in
scan_stages:

  completed            stage ran and finished cleanly
  completed_partial    stage ran but produced partial results (e.g. N
                       files failed inspection) — never silently OK
  failed               stage raised; its section must show as FAILED,
                       never as "0 findings"
  (no row)             stage never executed -> report renders NOT_EXECUTED

A failed stage does not block independent later stages; the overall
result carries `partial: true` so callers/agents cannot mistake a
partially completed pipeline for success.
"""
from __future__ import annotations

import sys

STAGES = ("inspect", "classify", "quality", "sensitive", "entities",
          "report")


def run_pipeline(store, scan_id: int, opt, *, progress=None,
                 report_formats=("html",), out=None,
                 skip_completed: bool = False) -> dict:
    progress = progress or (lambda m: None)
    from .analyze import analyze_scan
    from .classify import classify_scan
    from .quality import assess_scan
    from .sensitive import sensitive_scan
    from . import entities as entity_mod
    from .reports import write_report

    results: dict[str, dict] = {}
    prior = store.get_stages(scan_id) if skip_completed else {}

    def stage(name, fn, records_key=None, partial_when=None):
        if name in prior and prior[name]["status"] in (
                "completed", "completed_partial") and not partial_when:
            results[name] = {"status": "skipped_already_completed",
                             "records": prior[name]["records"]}
            progress(f"[eddie] stage {name}: already completed, skipping")
            return
        store.stage_start(scan_id, name)
        progress(f"[eddie] stage {name}: start")
        try:
            res = fn()
        except Exception as e:  # noqa: BLE001 - record, keep pipeline alive
            store.stage_finish(scan_id, name, "failed",
                               detail={"error": f"{type(e).__name__}: {e}"})
            results[name] = {"status": "failed",
                             "error": f"{type(e).__name__}: {e}"}
            progress(f"[eddie] stage {name}: FAILED ({e})")
            return
        records = res.get(records_key) if records_key else None
        status = "completed"
        detail = dict(res)
        if partial_when and partial_when(res):
            status = "completed_partial"
        store.stage_finish(scan_id, name, status, records=records,
                           detail=detail)
        results[name] = {"status": status, "records": records,
                         "detail": detail}
        progress(f"[eddie] stage {name}: {status}"
                 + (f" ({records} records)" if records is not None else ""))

    stage("inspect", lambda: analyze_scan(store, scan_id, opt,
                                          progress=progress),
          records_key="inspected",
          partial_when=lambda r: r.get("errors", 0) > 0)
    stage("classify", lambda: classify_scan(store, scan_id,
                                            progress=progress),
          records_key="files")
    stage("quality", lambda: assess_scan(store, scan_id,
                                         progress=progress),
          records_key="files_assessed")
    stage("sensitive", lambda: sensitive_scan(store, scan_id, opt,
                                              progress=progress),
          records_key="files_scanned")

    def _entities():
        contents = store.rebuild_contents(scan_id)
        out = entity_mod.discover(store, scan_id, progress=progress)
        out.update(contents)
        return out
    stage("entities", _entities, records_key="relationships")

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

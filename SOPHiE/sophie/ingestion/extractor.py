"""Extraction driver: datasets → extracted_record + coverage (SOP-002/009).

Transactional per-dataset; generation-tracked. Hitting any resource limit
marks coverage 'partial' with a reason — never silent truncation. An
injected fault rolls the whole stage back atomically (SOPHIE_FAULT_AT).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..extractors import extract, EXTRACTION_VERSION, SUPPORTED, ExtractResult
from ..security.paths import safe_resolve, SecurityError


def _row_hash(rec: dict) -> str:
    return hashlib.sha256(json.dumps(rec, sort_keys=True,
                                     ensure_ascii=False, default=str).encode()).hexdigest()


def extract_dataset(store, run_id: int, corpus_root: Path, dataset_id: int,
                    rel_path: str, dtype: str, *,
                    max_records: int = 2_000_000, max_files: int | None = None,
                    max_file_bytes: int | None = None,
                    enterprise_id: str | None = None) -> dict:
    t0 = __import__("time").perf_counter()
    try:
        p = safe_resolve(corpus_root, rel_path)
    except SecurityError as e:
        store.con.execute(
            "INSERT INTO error_log(enterprise_id,run_id,stage,rel_path,"
            "error_type,message,created_at) VALUES(?,?,?,?,?,?,datetime('now'))",
            (enterprise_id, run_id, "extract", rel_path,
             "security_refused", str(e)))
        return {"status": "failed", "error_type": "security_refused",
                "observed": 0, "extracted": 0, "rejected": 0, "skipped": 0,
                "structural": 0}
    if max_file_bytes is not None:
        try:
            size = p.stat().st_size
        except OSError:
            size = None
        if size is not None and size > max_file_bytes:
            res = ExtractResult(status="partial")
            res.error_type = "budget:max_file_size"
            res.reason("budget:max_file_size")
        elif dtype not in SUPPORTED:
            res = ExtractResult(status="unsupported")
            res.reason("unsupported_format")
        else:
            res = extract(dtype, p, max_records=max_records)
    elif dtype not in SUPPORTED:
        res = ExtractResult(status="unsupported")
        res.reason("unsupported_format")
    else:
        res = extract(dtype, p, max_records=max_records)
    from ..security.policy import scrub_record
    with store.con:
        # replace this dataset's records for the current dataset (idempotent)
        store.con.execute("DELETE FROM extracted_record WHERE dataset_id=?", (dataset_id,))
        for i, rec in enumerate(res.records):
            rec, events = scrub_record(rec)
            res.records[i] = rec          # callers only ever see scrubbed data
            for ev in events:
                res.reason(f"sensitive_excluded:{ev['kind']}")
                store.con.execute(
                    "INSERT INTO error_log(enterprise_id,run_id,stage,"
                    "rel_path,error_type,message,created_at)"
                    " VALUES(?,?,?,?,?,?,datetime('now'))",
                    (enterprise_id, run_id, "extract", rel_path, "sensitive_excluded",
                     json.dumps({**ev, "row": i})))
            store.con.execute(
                "INSERT OR REPLACE INTO extracted_record(dataset_id,run_id,record_no,"
                " locator,row_hash,payload_json,status) VALUES(?,?,?,?,?,?,'ok')",
                (dataset_id, run_id, i, f"{rel_path}#row{i}", _row_hash(rec),
                 json.dumps(rec, ensure_ascii=False, default=str)))
        store.con.execute(
            "INSERT INTO coverage(run_id,stage,dataset_id,status,observed,extracted,"
            " rejected,skipped,structural,reasons_json,duration_seconds,method,"
            "method_version)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, "extract", dataset_id, res.status, res.observed, res.extracted,
             res.rejected, res.skipped, res.structural, json.dumps(res.reasons),
             res.duration_seconds, "extractor", EXTRACTION_VERSION))
        if res.error_type:
            store.con.execute(
                "INSERT INTO error_log(enterprise_id,run_id,stage,rel_path,"
                "error_type,message,created_at)"
                " VALUES(?,?,?,?,?,?,datetime('now'))",
                (enterprise_id, run_id, "extract", rel_path, res.error_type,
                 res.error_type))
    return {"status": res.status, "observed": res.observed, "extracted": res.extracted,
            "rejected": res.rejected, "skipped": res.skipped,
            "structural": res.structural, "reasons": res.reasons}


def run_extraction(store, snapshot_id: int, run_id: int, corpus_root: Path, *,
                   max_records: int = 2_000_000, only_changed: bool = True,
                   max_file_bytes: int | None = None) -> dict:
    """Extract all datasets of a snapshot. Returns stage stats with honest
    overall status (any partial/failed → partial)."""
    from .importer import snapshot_files
    gen = store.begin_generation("extract")
    enterprise_of = store.con.execute(
        "SELECT enterprise_id FROM source_snapshot WHERE id=?",
        (snapshot_id,)).fetchone()
    enterprise_of = (enterprise_of["enterprise_id"] if enterprise_of
                     else None)
    files = snapshot_files(store, snapshot_id)
    totals: dict = {"observed": 0, "extracted": 0, "rejected": 0, "skipped": 0,
                    "structural": 0,
                    "datasets_ok": 0, "datasets_partial": 0, "datasets_failed": 0,
                    "datasets_unsupported": 0}
    overall = "completed"
    try:
        for ds_id, (rel, sha, status) in sorted(files.items()):
            if status == "unsupported":
                totals["datasets_unsupported"] += 1
                continue
            store.fault(f"extract:{rel}")
            stats = extract_dataset(store, run_id, corpus_root, ds_id, rel,
                                    _detect_type(store, ds_id),
                                    max_records=max_records,
                                    max_file_bytes=max_file_bytes,
                                    enterprise_id=enterprise_of)
            for k in ("observed", "extracted", "rejected", "skipped",
                      "structural"):
                totals[k] += stats[k]
            if stats["status"] in ("failed",):
                totals["datasets_failed"] += 1
                overall = "partial"
            elif stats["status"] != "complete":
                totals["datasets_partial"] += 1
                overall = "partial"
            else:
                totals["datasets_ok"] += 1
        store.commit_generation("extract", gen, totals)
    except Exception:
        store.abandon_generation("extract", gen)
        raise
    totals["status"] = overall
    totals["generation"] = gen
    return totals


def _detect_type(store, dataset_id: int) -> str:
    row = store.con.execute("SELECT detected_type FROM dataset WHERE id=?",
                            (dataset_id,)).fetchone()
    return (row["detected_type"] if row else "unknown") or "unknown"

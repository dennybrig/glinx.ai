"""Snapshot import: contract-validated EDDiE report → source_snapshot + dataset rows.

Content identity is computed by SOPHiE itself over the authorized corpus
copy (contract workaround EDDI-CP-001) and cross-checked against report
aggregates: a corpus that does not match its report is a contract violation.
Import is idempotent: same (enterprise, scan, corpus digest) returns the
existing snapshot; unchanged files never duplicate knowledge.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..contracts.eddie_v1 import ContractError, DiscoverySnapshot, load_snapshot
from ..security.mode import mode as execution_mode
from ..security.paths import safe_resolve, SecurityError

SUPPORTED_TYPES = {"csv", "tsv", "json", "jsonl", "sqlite", "xlsx"}


def _file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _walk_corpus(root: Path) -> dict[str, str]:
    """rel_path -> sha256 over the read-only corpus (symlinks skipped)."""
    out: dict[str, str] = {}
    root = Path(root)
    for dirpath, dirnames, filenames in __import__("os").walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames
                       if not (root / dirpath / d).is_symlink()]
        for fn in filenames:
            fp = Path(dirpath) / fn
            if fp.is_symlink():
                continue
            rel = str(fp.relative_to(root))
            out[rel] = _file_sha256(fp)
    return out


def import_snapshot(store, report_path: Path, corpus_root: Path,
                    enterprise_id: str, kind: str = "full") -> int:
    """Returns snapshot_id. kind: full|partial (SOP-009 snapshot semantics)."""
    if kind not in ("full", "partial"):
        raise ContractError([f"snapshot kind {kind!r} invalid (full|partial)"])
    snap: DiscoverySnapshot = load_snapshot(report_path, enterprise_id)
    corpus = Path(corpus_root)
    files = _walk_corpus(corpus)
    # cross-checks (EDDI-CP-001 workaround)
    problems = []
    if snap.summary.get("files") is not None and snap.summary["files"] != len(files):
        problems.append(f"corpus file count {len(files)} != report summary.files "
                        f"{snap.summary['files']} (corpus does not match report)")
    corpus_digest = hashlib.sha256(
        "\n".join(f"{rel}:{sha}" for rel, sha in sorted(files.items())).encode()).hexdigest()
    existing = store.con.execute(
        "SELECT id FROM source_snapshot WHERE enterprise_id=? AND eddie_scan_id=?"
        " AND corpus_digest=?",
        (enterprise_id, snap.scan_id, corpus_digest)).fetchone()
    if existing:
        return existing["id"]
    run_t = store.now()
    with store.con:
        store.con.execute(
            "INSERT OR IGNORE INTO enterprise(id,name,created_at) VALUES(?,?,?)",
            (enterprise_id, enterprise_id, run_t))
        store.con.execute(
            "INSERT OR IGNORE INTO source(enterprise_id,system,description) VALUES(?,?,?)",
            (enterprise_id, "EDDiE", "discovery reports (public contract v1)"))
        cur = store.con.execute(
            "INSERT INTO source_snapshot(enterprise_id,kind,eddie_scan_id,"
            " inventory_revision,discovery_status,unresolved_errors,report_path,"
            " corpus_digest,taken_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (enterprise_id, kind, snap.scan_id, snap.inventory_revision,
             snap.discovery_status, snap.unresolved_errors, str(report_path),
             corpus_digest, run_t))
        snap_id = cur.lastrowid
        # dataset rows: everything in the corpus; type from report's spreadsheets/
        # databases sections + extension fallback; errors recorded, never dropped
        type_by_path = {}
        for it in snap.spreadsheets:
            type_by_path[it.get("path", "")] = (it.get("format") or "").lower()
        for it in snap.databases:
            type_by_path[it.get("path", "")] = "sqlite"
        for rel, sha in sorted(files.items()):
            dtype = type_by_path.get(rel) or Path(rel).suffix.lstrip(".").lower() or "unknown"
            status = "ok" if dtype in SUPPORTED_TYPES else "unsupported"
            store.con.execute(
                "INSERT INTO dataset(snapshot_id,rel_path,detected_type,sha256,size,status)"
                " VALUES(?,?,?,?,?,?) ON CONFLICT(snapshot_id,rel_path) DO UPDATE SET"
                " sha256=excluded.sha256, status=excluded.status",
                (snap_id, rel, dtype, sha,
                 (corpus / rel).stat().st_size, status))
        for p in problems:
            store.con.execute(
                "INSERT INTO error_log(enterprise_id,stage,error_type,"
                "message,created_at) VALUES(?,?,?,?,?)",
                (enterprise_id, 'import', 'contract_mismatch', p, run_t))
    if problems:
        raise ContractError(problems)
    return snap_id


def snapshot_files(store, snapshot_id: int) -> dict[int, tuple[str, str, str]]:
    """dataset_id -> (rel_path, sha256, status)"""
    return {r["id"]: (r["rel_path"], r["sha256"], r["status"]) for r in
            store.con.execute("SELECT id,rel_path,sha256,status FROM dataset"
                              " WHERE snapshot_id=?", (snapshot_id,))}

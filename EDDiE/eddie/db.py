"""Persistent discovery state (SQLite, WAL).

Abstraction notes for the PostgreSQL migration (v0.2+):
  * All SQL goes through DataStore methods - no raw SQL outside this module
    except the schema DDL below (kept ANSI-portable where practical).
  * JSON payloads are stored as TEXT; on PostgreSQL switch to JSONB.
  * ids use SQLite ROWID semantics; on PostgreSQL use IDENTITY/UUID.
  * Parameter style `?` -> `%s` handled in the driver shim.

One *active* scan row per source root gives us resume + incremental scans:
`discover` reopens a running scan (resume) and upserts files keyed by
(scan_id, rel_path); unchanged files are skipped by the scanner.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import ScanOptions

SCHEMA_VERSION = 3
USER_VERSION = 3  # PRAGMA user_version; migrations keyed off this

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scans (
    scan_id INTEGER PRIMARY KEY,
    source_root TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',      -- running|completed|interrupted|superseded
    started_at TEXT NOT NULL,
    finished_at TEXT,
    options_json TEXT NOT NULL,
    files_seen INTEGER NOT NULL DEFAULT 0,       -- CUMULATIVE inventory (kind=file, not gone)
    bytes_seen INTEGER NOT NULL DEFAULT 0,       -- cumulative inventory bytes
    errors INTEGER NOT NULL DEFAULT 0,           -- cumulative current-error files
    last_progress_at TEXT,
    last_progress_path TEXT,
    run_new INTEGER,                             -- per-latest-run deltas (EDD-001)
    run_changed INTEGER,
    run_unchanged INTEGER,
    run_errors INTEGER,
    run_gone INTEGER
);
CREATE INDEX IF NOT EXISTS idx_scans_root ON scans(source_root, status);

CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER NOT NULL REFERENCES scans(scan_id),
    rel_path TEXT NOT NULL,
    kind TEXT NOT NULL,                           -- file|dir|symlink
    size INTEGER,
    mtime_ns INTEGER,
    ctime_ns INTEGER,
    ext TEXT,
    declared_mime TEXT,
    detected_type TEXT,                           -- signature|extension|heuristic
    detect_method TEXT,
    sha256 TEXT,
    hash_mode TEXT,
    status TEXT NOT NULL,                         -- ok|error|skipped|gone
    error TEXT,
    error_type TEXT,
    inspected INTEGER NOT NULL DEFAULT 0,         -- 1 when adapter ran
    visit_seq INTEGER NOT NULL DEFAULT 0,
    content_id INTEGER                            -- canonical content identity (EDD-006)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_files_scan_path ON files(scan_id, rel_path);
CREATE INDEX IF NOT EXISTS idx_files_hash ON files(scan_id, sha256);
CREATE INDEX IF NOT EXISTS idx_files_type ON files(scan_id, detected_type);

CREATE TABLE IF NOT EXISTS contents (
    content_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,                  -- FULL-hash verified only
    size INTEGER,
    ref_count INTEGER NOT NULL DEFAULT 0,
    canonical_file_id INTEGER REFERENCES files(id)
);

CREATE TABLE IF NOT EXISTS inspections (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    adapter TEXT NOT NULL,
    capability TEXT,                              -- full|partial|meta
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_insp_file ON inspections(file_id);

CREATE TABLE IF NOT EXISTS classifications (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    category TEXT NOT NULL,
    confidence REAL NOT NULL,
    method TEXT NOT NULL,                         -- rule|structure|llm
    evidence_json TEXT NOT NULL,
    limitations TEXT
);
CREATE INDEX IF NOT EXISTS idx_class_file ON classifications(file_id);
CREATE INDEX IF NOT EXISTS idx_class_cat ON classifications(category);

CREATE TABLE IF NOT EXISTS quality (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    score REAL,                                   -- NULL = NOT_ASSESSED (EDD-005)
    issues_json TEXT NOT NULL,
    dims_json TEXT                                -- dimension breakdown
);

CREATE TABLE IF NOT EXISTS sensitive (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    detections_json TEXT NOT NULL                 -- masked counts only
);

CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER NOT NULL REFERENCES scans(scan_id),
    etype TEXT NOT NULL,                          -- customer|supplier|product|...
    value TEXT NOT NULL,
    file_id INTEGER REFERENCES files(id),
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_ent_scan_type ON entities(scan_id, etype);
CREATE INDEX IF NOT EXISTS idx_ent_value ON entities(scan_id, value);

CREATE TABLE IF NOT EXISTS relationships (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER NOT NULL REFERENCES scans(scan_id),
    file_a INTEGER NOT NULL REFERENCES files(id),
    file_b INTEGER NOT NULL REFERENCES files(id),
    basis TEXT NOT NULL,                          -- shared_ids|shared_schema|name_token
    score REAL NOT NULL,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_rel_scan ON relationships(scan_id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER,
    at TEXT NOT NULL,
    level TEXT NOT NULL,
    code TEXT NOT NULL,
    message TEXT NOT NULL
);

-- Pipeline stage completion state (EDD-004/EDD-010): current state per
-- (scan, stage). History lives in events rows with code 'stage_*'.
CREATE TABLE IF NOT EXISTS scan_stages (
    scan_id INTEGER NOT NULL REFERENCES scans(scan_id),
    stage TEXT NOT NULL,        -- discover|inspect|classify|quality|sensitive|entities|report
    status TEXT NOT NULL,       -- running|completed|completed_partial|failed
    started_at TEXT,
    finished_at TEXT,
    records INTEGER,
    detail_json TEXT,
    PRIMARY KEY (scan_id, stage)
);
"""

# Stable logical identities -> unique indexes (EDD-002). Created AFTER
# de-duplication in _migrate so existing databases upgrade cleanly.
_UNIQUE_INDEXES = (
    ("ux_insp_file", "inspections(file_id)"),
    ("ux_class_identity", "classifications(file_id, category, method)"),
    ("ux_sens_file", "sensitive(file_id)"),
    ("ux_ent_identity", "entities(scan_id, etype, value, file_id)"),
    ("ux_rel_identity", "relationships(scan_id, file_a, file_b, basis)"),
)

_DEDUP_SQL = (
    "DELETE FROM inspections WHERE id NOT IN "
    "(SELECT MIN(id) FROM inspections GROUP BY file_id)",
    "DELETE FROM classifications WHERE id NOT IN "
    "(SELECT MIN(id) FROM classifications GROUP BY file_id, category, method)",
    "DELETE FROM sensitive WHERE id NOT IN "
    "(SELECT MIN(id) FROM sensitive GROUP BY file_id)",
    "DELETE FROM entities WHERE id NOT IN "
    "(SELECT MIN(id) FROM entities GROUP BY scan_id, etype, value, file_id)",
    "DELETE FROM relationships WHERE id NOT IN "
    "(SELECT MIN(id) FROM relationships GROUP BY scan_id, file_a, file_b, basis)",
)

_ADDED_COLUMNS = (
    ("scans", "run_new", "INTEGER"), ("scans", "run_changed", "INTEGER"),
    ("scans", "run_unchanged", "INTEGER"), ("scans", "run_errors", "INTEGER"),
    ("scans", "run_gone", "INTEGER"),
    ("files", "content_id", "INTEGER"),
    ("quality", "dims_json", "TEXT"),
    # v0.1.2 (EDD-016/017/018/020/022)
    ("files", "dev", "INTEGER"),
    ("files", "ino", "INTEGER"),
    ("sensitive", "gen", "INTEGER DEFAULT 1"),
    ("relationships", "gen", "INTEGER DEFAULT 1"),
    ("classifications", "gen", "INTEGER DEFAULT 1"),
    ("quality", "gen", "INTEGER DEFAULT 1"),
    ("entities", "gen", "INTEGER DEFAULT 0"),
    ("entities", "origin", "TEXT DEFAULT 'hint'"),
    ("entities", "id_kind", "TEXT DEFAULT 'plain'"),
    ("entities", "display", "TEXT"),
    ("scan_stages", "policy_hash", "TEXT"),
    ("scan_stages", "stale", "INTEGER DEFAULT 0"),
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _LockedConn:
    """Thread-safe facade: every statement executes under the store lock."""
    __slots__ = ("_conn", "_lock")

    def __init__(self, conn, lock):
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_lock", lock)

    def execute(self, *a, **k):
        with self._lock:
            return self._conn.execute(*a, **k)

    def executemany(self, *a, **k):
        with self._lock:
            return self._conn.executemany(*a, **k)

    def commit(self):
        with self._lock:
            return self._conn.commit()

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_conn"), name)


class DataStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # scanner worker threads read per-file state; serialize all access.
        self._lock = threading.RLock()
        raw = sqlite3.connect(str(self.path), check_same_thread=False)
        raw.row_factory = sqlite3.Row
        self.conn = _LockedConn(raw, self._lock)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(_SCHEMA)
        self._migrate()
        ver = self.get_meta("schema_version")
        if ver is None:
            self.set_meta("schema_version", str(SCHEMA_VERSION))
        self.conn.commit()

    def _migrate(self) -> None:
        """Idempotent migration (v1 -> v2 -> v3): added columns,
        de-duplicated analytical rows, unique logical-identity indexes
        (EDD-002/006), generation bookkeeping (EDD-022) and entity
        identity provenance (EDD-018)."""
        for table, col, typ in _ADDED_COLUMNS:
            cols = {r["name"] for r in
                    self.conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        for sql in _DEDUP_SQL:
            self.conn.execute(sql)
        for name, spec in _UNIQUE_INDEXES:
            self.conn.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {spec}")
        # v3 backfill: existing entity rows are all adapter hints; the
        # 'extract' origin namespace is reserved for value extractors.
        self.conn.execute("UPDATE entities SET origin='hint' "
                          "WHERE origin IS NULL")
        # v3 backfill: pre-existing analytical rows belong to generation 1;
        # point 'current' at it only for stages that had completed, so a
        # v2 partial/never-run stage can never masquerade as fresh.
        self.conn.execute(
            "INSERT INTO meta(key, value) "
            "SELECT 'cgen:' || scan_id || ':' || stage, '1' "
            "FROM scan_stages WHERE status IN ('completed',"
            "'completed_partial') AND stage <> 'discover' "
            "AND NOT EXISTS (SELECT 1 FROM meta m WHERE m.key = "
            "'cgen:' || scan_stages.scan_id || ':' || scan_stages.stage)")
        self.conn.execute(f"PRAGMA user_version={USER_VERSION}")
        self.conn.commit()

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # ----------------------------------------------------------------- scans
    def open_scan(self, source_root: str, options: ScanOptions) -> int:
        cur = self.conn.execute(
            "INSERT INTO scans(source_root,status,started_at,options_json) VALUES(?,?,?,?)",
            (source_root, "running", now_iso(), options.to_json()),
        )
        self.conn.commit()
        if cur.lastrowid is None:  # pragma: no cover - defensive
            raise RuntimeError("failed to create scan row")
        return int(cur.lastrowid)

    def get_running_scan(self, source_root: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM scans WHERE source_root=? AND status='running' "
            "ORDER BY scan_id DESC LIMIT 1",
            (source_root,),
        ).fetchone()

    def get_interrupted_scans(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM scans WHERE status='running' ORDER BY scan_id"
        ).fetchall()

    def reopen_scan(self, scan_id: int) -> None:
        self.conn.execute(
            "UPDATE scans SET status='running', finished_at=NULL "
            "WHERE scan_id=?", (scan_id,)
        )
        self.conn.commit()

    def finish_scan(self, scan_id: int, status: str = "completed") -> None:
        self.refresh_scan_totals(scan_id)
        self.conn.execute(
            "UPDATE scans SET status=?, finished_at=? WHERE scan_id=?",
            (status, now_iso(), scan_id),
        )
        self.conn.commit()

    def touch_progress(self, scan_id: int, files: int, bytes_: int,
                       errors: int, path: str) -> None:
        # progress marker ONLY. Cumulative totals live in refresh_scan_totals
        # so an incremental run can never clobber them (EDD-001).
        self.conn.execute(
            "UPDATE scans SET last_progress_at=?, last_progress_path=? "
            "WHERE scan_id=?",
            (now_iso(), path, scan_id),
        )
        self.conn.commit()

    def set_run_stats(self, scan_id: int, stats: dict) -> None:
        """Store per-run deltas from the latest discover execution."""
        self.conn.execute(
            "UPDATE scans SET run_new=?, run_changed=?, run_unchanged=?, "
            "run_errors=?, run_gone=? WHERE scan_id=?",
            (stats.get("new", 0), stats.get("changed", 0),
             stats.get("unchanged", 0), stats.get("errors", 0),
             stats.get("gone", 0), scan_id),
        )
        self.conn.commit()

    def refresh_scan_totals(self, scan_id: int) -> dict:
        """Recompute cumulative scan counters from the authoritative files
        table (EDD-001: status/inventory/report all reconcile with DB)."""
        row = self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM files "
            "WHERE scan_id=? AND kind='file' AND status<>'gone'",
            (scan_id,)).fetchone()
        errs = self.conn.execute(
            "SELECT COUNT(*) n FROM files WHERE scan_id=? AND kind='file' "
            "AND status='error'", (scan_id,)).fetchone()["n"]
        totals = {"files": int(row["n"]), "bytes": int(row["b"]),
                  "errors": int(errs)}
        self.conn.execute(
            "UPDATE scans SET files_seen=?, bytes_seen=?, errors=? "
            "WHERE scan_id=?",
            (totals["files"], totals["bytes"], totals["errors"], scan_id))
        self.conn.commit()
        return totals

    def scan_totals(self, scan_id: int) -> dict:
        """Authoritative reconciled counts for status/report display."""
        rows = self.conn.execute(
            "SELECT kind, status, COUNT(*) n, COALESCE(SUM(size),0) bytes "
            "FROM files WHERE scan_id=? GROUP BY kind, status",
            (scan_id,)).fetchall()
        out = {"files": 0, "files_ok": 0, "files_error": 0, "files_gone": 0,
               "dirs": 0, "symlinks": 0, "bytes": 0, "inspected": 0,
               "unique_contents": 0}
        for r in rows:
            n = int(r["n"])
            if r["kind"] == "file":
                out["files"] += n
                out["bytes"] += int(r["bytes"])
                if r["status"] == "gone":
                    out["files_gone"] += n
                elif r["status"] == "ok":
                    out["files_ok"] += n
                elif r["status"] == "error":
                    out["files_error"] += n
            elif r["kind"] == "dir":
                out["dirs"] += n
            elif r["kind"] == "symlink":
                out["symlinks"] += n
        out["files"] -= out["files_gone"]
        out["bytes"] -= int(self.conn.execute(
            "SELECT COALESCE(SUM(size),0) b FROM files WHERE scan_id=? "
            "AND status='gone'", (scan_id,)).fetchone()["b"])
        out["inspected"] = int(self.conn.execute(
            "SELECT COUNT(*) n FROM files WHERE scan_id=? AND kind='file' "
            "AND inspected=1 AND status<>'gone'", (scan_id,)).fetchone()["n"])
        out["unique_contents"] = int(self.conn.execute(
            "SELECT COUNT(DISTINCT COALESCE(f.content_id, -f.id)) n "
            "FROM files f WHERE f.scan_id=? AND f.kind='file' "
            "AND f.status='ok'", (scan_id,)).fetchone()["n"])
        return out

    def latest_completed_scan(self, source_root: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM scans WHERE source_root=? AND status='completed' "
            "ORDER BY finished_at DESC LIMIT 1",
            (source_root,),
        ).fetchone()

    def latest_scan(self) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM scans ORDER BY scan_id DESC LIMIT 1"
        ).fetchone()

    def get_scan(self, scan_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM scans WHERE scan_id=?", (scan_id,)
        ).fetchone()

    # ----------------------------------------------------------------- files
    def query(self, sql: str, params=()) -> list[dict]:
        """Execute AND fetch atomically under the connection lock.

        pysqlite caches prepared statements per connection by SQL string:
        if execute() and fetch happen in separate critical sections, a
        second thread executing the same SQL resets the shared sqlite3_stmt
        and the first thread's fetchone() returns None. NEVER do
        `conn.execute(...).fetchone()` from concurrent code; use this.
        """
        with self._lock:
            cur = self.conn.execute(sql, params)
            cols = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def file_state(self, scan_id: int, rel_path: str) -> dict | None:
        rows = self.query(
            "SELECT * FROM files WHERE scan_id=? AND rel_path=?",
            (scan_id, rel_path))
        return rows[0] if rows else None

    def upsert_files_many(self, scan_id: int, rows: list[dict]) -> None:
        """rows: dicts with rel_path,kind,size,mtime_ns,ctime_ns,ext,
        declared_mime,detected_type,detect_method,sha256,hash_mode,status,
        error,error_type,visit_seq[,dev,ino]"""
        normalized = [{**r, "declared_mime": r.get("declared_mime"),
                       "dev": r.get("dev"), "ino": r.get("ino"),
                       "scan_id": scan_id} for r in rows]
        self.conn.executemany(
            """
            INSERT INTO files(scan_id,rel_path,kind,size,mtime_ns,ctime_ns,ext,
                              declared_mime,detected_type,detect_method,
                              sha256,hash_mode,
                              status,error,error_type,visit_seq,dev,ino)
            VALUES(:scan_id,:rel_path,:kind,:size,:mtime_ns,:ctime_ns,:ext,
                   :declared_mime,:detected_type,:detect_method,:sha256,:hash_mode,
                   :status,:error,:error_type,:visit_seq,:dev,:ino)
            ON CONFLICT(scan_id,rel_path) DO UPDATE SET
                kind=excluded.kind, size=excluded.size, mtime_ns=excluded.mtime_ns,
                ctime_ns=excluded.ctime_ns, ext=excluded.ext,
                declared_mime=excluded.declared_mime,
                detected_type=excluded.detected_type, detect_method=excluded.detect_method,
                sha256=excluded.sha256, hash_mode=excluded.hash_mode,
                status=excluded.status, error=excluded.error,
                error_type=excluded.error_type, dev=excluded.dev, ino=excluded.ino,
                inspected=0, visit_seq=excluded.visit_seq
            """,
            normalized,
        )
        self.conn.commit()

    def file_id(self, scan_id: int, rel_path: str) -> int | None:
        row = self.conn.execute(
            "SELECT id FROM files WHERE scan_id=? AND rel_path=?",
            (scan_id, rel_path),
        ).fetchone()
        return int(row["id"]) if row else None

    def files_for_scan(self, scan_id: int, status: str | None = None,
                       batch: int = 1000) -> Iterable[sqlite3.Row]:
        q = "SELECT * FROM files WHERE scan_id=?"
        args: list[Any] = [scan_id]
        if status:
            q += " AND status=?"
            args.append(status)
        q += " ORDER BY id"
        cur = self.conn.execute(q, args)
        while True:
            rows = cur.fetchmany(batch)
            if not rows:
                break
            yield from rows

    def uninspected_files(self, scan_id: int, batch: int = 500) -> Iterable[sqlite3.Row]:
        cur = self.conn.execute(
            "SELECT * FROM files WHERE scan_id=? AND kind='file' "
            "AND status='ok' AND inspected=0 ORDER BY id",
            (scan_id,),
        )
        while True:
            rows = cur.fetchmany(batch)
            if not rows:
                break
            yield from rows

    def keep_file_visit(self, file_id: int, visit_seq: int) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE files SET visit_seq=? WHERE id=?", (visit_seq, file_id))
            # committed with next batch flush

    def mark_gone(self, scan_id: int, visit_seq: int) -> int:
        cur = self.conn.execute(
            "UPDATE files SET status='gone' WHERE scan_id=? AND visit_seq<>? "
            "AND status='ok'",
            (scan_id, visit_seq),
        )
        self.conn.commit()
        return cur.rowcount

    def bump_visit(self, scan_id: int) -> int:
        seq = int(self.get_meta(f"visit_seq:{scan_id}") or "0") + 1
        self.set_meta(f"visit_seq:{scan_id}", str(seq))
        self.conn.commit()
        return seq

    def get_visit(self, scan_id: int) -> int:
        return int(self.get_meta(f"visit_seq:{scan_id}") or "0")

    # --------------------------- inventory revision / generation pointers
    def bump_invrev(self, scan_id: int) -> int:
        """Increment the inventory revision (EDD-026). A revision change
        means derived analysis can no longer be assumed current: files
        were added, changed, removed, restored or re-canonicalised."""
        rev = int(self.get_meta(f"invrev:{scan_id}") or "0") + 1
        self.set_meta(f"invrev:{scan_id}", str(rev))
        return rev

    def get_invrev(self, scan_id: int) -> int:
        return int(self.get_meta(f"invrev:{scan_id}") or "0")

    def bump_current_gen(self, scan_id: int, stage: str) -> int:
        """Advance a stage's current-generation pointer (EDD-031).

        Generation semantics differ per stage kind, and that is by
        design: classify/quality/sensitive/entities store generations of
        rows and flip the pointer only inside commit_generation (atomic
        publication). 'inspect' maintains ONE current row per file
        (INSERT OR REPLACE), so its generation counts completed
        inspection executions for provenance - the row-level freshness
        of an inspection is tracked by invrev + the inspected flag."""
        gen = self.gen_begin(scan_id, stage)
        self.set_meta(f"cgen:{scan_id}:{stage}", str(gen))
        return gen

    def unresolved_inspection_errors(self, scan_id: int) -> int:
        """Files whose CURRENT inspection ended in an adapter/safety error
        (cumulative coverage view, EDD-030). Distinct from any single
        run's error count: a successful incremental run must not hide
        unresolved analytical limitations from earlier runs."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS c FROM inspections i "
            "JOIN files f ON f.id = i.file_id "
            "WHERE f.scan_id=? AND i.capability='error' "
            "AND f.status <> 'gone'", (scan_id,)).fetchone()
        return int(row["c"]) if row else 0

    # ----------------------------------------------------------- inspections
    def set_inspection(self, file_id: int, adapter: str, capability: str,
                       payload: dict) -> None:
        # one current inspection per file (ux_insp_file)
        self.conn.execute(
            "INSERT OR REPLACE INTO inspections(file_id,adapter,capability,"
            "payload_json,created_at) VALUES(?,?,?,?,?)",
            (file_id, adapter, capability, json.dumps(payload, default=str), now_iso()),
        )
        self.conn.execute(
            "UPDATE files SET inspected=1 WHERE id=?", (file_id,)
        )
        self.conn.commit()

    def mark_inspected(self, file_id: int) -> None:
        self.conn.execute("UPDATE files SET inspected=1 WHERE id=?", (file_id,))
        self.conn.commit()

    def inspections_for(self, scan_id: int, batch: int = 200) -> Iterable[tuple[sqlite3.Row, dict]]:
        cur = self.conn.execute(
            "SELECT f.*, i.adapter, i.capability, i.payload_json "
            "FROM files f JOIN inspections i ON i.file_id=f.id "
            "WHERE f.scan_id=? ORDER BY f.id",
            (scan_id,),
        )
        while True:
            rows = cur.fetchmany(batch)
            if not rows:
                break
            for r in rows:
                yield r, json.loads(r["payload_json"])

    # -------------------------------------------------------- classification
    def add_classification(self, file_id: int, category: str, confidence: float,
                           method: str, evidence: list, limitations: str = "") -> None:
        # logical identity (file_id, category, method): idempotent re-run
        self.conn.execute(
            "INSERT INTO classifications(file_id,category,confidence,method,"
            "evidence_json,limitations) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(file_id,category,method) DO UPDATE SET "
            "confidence=excluded.confidence, evidence_json=excluded.evidence_json, "
            "limitations=excluded.limitations",
            (file_id, category, round(confidence, 4), method,
             json.dumps(evidence, default=str), limitations),
        )

    def clear_classifications(self, scan_id: int) -> None:
        self.conn.execute(
            "DELETE FROM classifications WHERE file_id IN "
            "(SELECT id FROM files WHERE scan_id=?)", (scan_id,)
        )
        self.conn.commit()

    def add_quality(self, file_id: int, score: float | None, issues: list,
                    dims: dict | None = None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO quality(file_id,score,issues_json,dims_json) "
            "VALUES(?,?,?,?)",
            (file_id,
             None if score is None else round(score, 4),
             json.dumps(issues, default=str),
             json.dumps(dims, default=str) if dims is not None else None),
        )

    def add_sensitive(self, file_id: int, detections: dict,
                      gen: int | None = None) -> None:
        # logical identity: one current finding-set per file
        self.conn.execute(
            "INSERT OR REPLACE INTO sensitive(file_id,gen,detections_json) "
            "VALUES(?,?,?)",
            (file_id, gen if gen is not None else 0,
             json.dumps(detections, default=str)),
        )

    # --------------------------------------------- generations (EDD-022)
    def current_gen(self, scan_id: int, stage: str) -> int | None:
        v = self.get_meta(f"cgen:{scan_id}:{stage}")
        return int(v) if v is not None else None

    def gen_begin(self, scan_id: int, stage: str) -> int:
        """Allocate the next generation number for a stage. No write:
        nothing becomes current until commit_generation()."""
        return (self.current_gen(scan_id, stage) or 0) + 1

    def commit_generation(self, scan_id: int, stage: str, gen: int, *,
                          replace: list[tuple[str, tuple]] = (),
                          insert: list[tuple[str, list]] = (),
                          status: str = "completed",
                          records: int | None = None,
                          detail: dict | None = None,
                          policy_hash: str | None = None) -> int:
        """Atomically publish an analytical generation (EDD-022).

        replace-statement, inserts, generation-pointer flip and stage
        state commit in ONE transaction: readers either see the complete
        previous generation or the complete new one - never a partial
        mix, never an emptied table. On ANY failure the transaction
        rolls back (previous generation stays current) and the stage is
        recorded 'failed' in a separate transaction.

        EDDIE_FAULT_AT="<stage>:after_replace|after_insert|before_commit"
        is a test-only fault-injection hook (never set in production)."""
        fault = os.environ.get("EDDIE_FAULT_AT", "")
        with self._lock:
            try:
                for sql, params in replace:
                    self.conn.execute(sql, params)
                if fault == f"{stage}:after_replace":
                    raise RuntimeError(
                        f"injected fault after_replace@{stage}")
                for sql, seq in insert:
                    if seq:
                        self.conn.executemany(sql, seq)
                if fault == f"{stage}:after_insert":
                    raise RuntimeError(
                        f"injected fault after_insert@{stage}")
                self.set_meta(f"cgen:{scan_id}:{stage}", str(gen))
                self.stage_finish(scan_id, stage, status,
                                  records=records, detail=detail,
                                  policy_hash=policy_hash, stale=0,
                                  commit=False, log=False)
                if fault == f"{stage}:before_commit":
                    raise RuntimeError(
                        f"injected fault before_commit@{stage}")
                self.conn.commit()
            except BaseException as e:
                self.conn.rollback()
                try:  # failure recorded separately; old gen stays current
                    self.stage_finish(
                        scan_id, stage, "failed", records=None,
                        detail={"generation_error": str(e)[:300],
                                "previous_generation_still_current":
                                    self.current_gen(scan_id, stage)},
                        policy_hash=policy_hash, stale=1, commit=False,
                        log=False)
                    self.log_event(scan_id, "error",
                                   f"stage_{stage}_generation_failed",
                                   str(e)[:500])
                    self.conn.commit()
                except Exception:  # pragma: no cover - defensive
                    pass
                raise
        return gen

    # ----------------------------------- invalidation / staleness (EDD-020)
    def invalidate_files(self, scan_id: int, file_ids: Iterable[int],
                         reason: str = "") -> int:
        """Delete current derived rows for NEW/CHANGED/REMOVED files, bump
        the inventory revision and mark analytical stages stale (EDD-026).

        Every inventory event that can alter derived analysis flows
        through here - new files included: analytical freshness is driven
        by the inventory revision, so a new file must not leave previous
        stage results looking current. Relationship/entity rows
        referencing the file must never survive a source change as
        'current'. Canonical twins (identical content) are expanded in:
        relationships are computed on canonical identities, so a changed
        duplicate also invalidates rows attached to its representative.

        EDD-017: unassessed != clean; the stage is completed_partial.
        ID lists are processed in chunks: SQLite binds <999 params per
        statement and a full first scan passes every discovered file."""
        ids = sorted({int(i) for i in file_ids})
        if not ids:
            return 0

        def _chunks(seq, n=400):
            for i in range(0, len(seq), n):
                yield seq[i:i + n]

        full: set[int] = set()
        for chunk in _chunks(ids):
            qs = ",".join("?" * len(chunk))
            twins = self.conn.execute(
                "SELECT id FROM files WHERE content_id IS NOT NULL AND "
                f"content_id IN (SELECT content_id FROM files WHERE id IN "
                f"({qs}))", chunk).fetchall()
            full.update(chunk)
            full.update(int(t["id"]) for t in twins)
        n = 0
        with self._lock:
            for chunk in _chunks(sorted(full)):
                qs = ",".join("?" * len(chunk))
                n += self.conn.execute(
                    f"DELETE FROM sensitive WHERE file_id IN ({qs})",
                    chunk).rowcount
                n += self.conn.execute(
                    f"DELETE FROM quality WHERE file_id IN ({qs})",
                    chunk).rowcount
                n += self.conn.execute(
                    f"DELETE FROM classifications WHERE file_id IN ({qs})",
                    chunk).rowcount
                n += self.conn.execute(
                    f"DELETE FROM entities WHERE file_id IN ({qs})",
                    chunk).rowcount
                n += self.conn.execute(
                    "DELETE FROM relationships WHERE scan_id=? AND "
                    f"(file_a IN ({qs}) OR file_b IN ({qs}))",
                    [scan_id] + list(chunk) + list(chunk)).rowcount
            self.conn.commit()
        self.bump_invrev(scan_id)  # EDD-026: inventory revision drives freshness
        self.mark_stale(scan_id, reason=reason)
        return n

    def mark_stale(self, scan_id: int, stages: list[str] | None = None,
                   reason: str = "") -> None:
        """Mark analytical stage results stale relative to the current
        inventory. A stale stage must be re-run before its outputs are
        represented as current; --resume never skips a stale stage."""
        with self._lock:
            if stages is None:
                self.conn.execute(
                    "UPDATE scan_stages SET stale=1 WHERE scan_id=? "
                    "AND stage NOT IN ('discover','report')", (scan_id,))
            else:
                for st in stages:
                    self.conn.execute(
                        "UPDATE scan_stages SET stale=1 WHERE scan_id=? "
                        "AND stage=?", (scan_id, st))
            self.conn.commit()
        if reason:
            self.log_event(scan_id, "warn", "analysis_stale", reason[:500])

    def stage_is_fresh(self, scan_id: int, stage: str,
                       policy_hash: str | None) -> bool:
        """--resume skip rule: completed AND not stale AND the stage was
        produced under the identical analysis policy.

        EDD-029: 'completed_partial' is NOT fresh. A partial result must
        be re-attempted on resume; skipping it and later declaring the
        pipeline 'completed' would transform incomplete analysis into
        complete analysis. Execution disposition (ran vs skipped) is
        kept separate from analytical outcome throughout the pipeline."""
        rows = self.query(
            "SELECT status, stale, policy_hash FROM scan_stages "
            "WHERE scan_id=? AND stage=?", (scan_id, stage))
        if not rows:
            return False
        r = rows[0]
        return (r["status"] == "completed"
                and int(r["stale"] or 0) == 0
                and r["policy_hash"] is not None
                and r["policy_hash"] == policy_hash)

    def clear_derived(self, scan_id: int) -> None:
        """Full invalidation of ALL derived analysis for a scan, plus the
        generation pointers (so nothing hidden is mistaken for current).
        Historical stage state remains in events."""
        with self._lock:
            for t in ("sensitive", "quality", "entities",
                      "relationships", "classifications"):
                col = "scan_id" if t in ("entities", "relationships") \
                    else "file_id"
                if col == "file_id":
                    self.conn.execute(
                        f"DELETE FROM {t} WHERE file_id IN "
                        "(SELECT id FROM files WHERE scan_id=?)",
                        (scan_id,))
                else:
                    self.conn.execute(
                        f"DELETE FROM {t} WHERE scan_id=?", (scan_id,))
            for stage in ("inspect", "classify", "quality", "sensitive",
                          "entities"):
                self.conn.execute("DELETE FROM meta WHERE key=?",
                                  (f"cgen:{scan_id}:{stage}",))
            self.conn.commit()
        self.mark_stale(scan_id, reason="derived analysis cleared")

    def add_entities(self, rows: list[tuple]) -> None:
        """Adapter-hint rows. Columns:
        (scan_id, etype, value, file_id, detail_json[, id_kind, display]).
        value is the PROTECTED identity key (EDD-018) - callers pass
        values already through sensitive.protect_identity. Hints are
        invalidated per-file (invalidate_files), not by generation."""
        norm = []
        for r in rows:
            r = tuple(r)
            kind = r[5] if len(r) > 5 and r[5] else "plain"
            disp = r[6] if len(r) > 6 and r[6] is not None else r[2]
            norm.append((r[0], r[1], r[2], r[3], r[4], kind, disp))
        self.conn.executemany(
            "INSERT INTO entities(scan_id,etype,value,file_id,detail_json,"
            "id_kind,display,origin,gen) VALUES(?,?,?,?,?,?,?,'hint',0) "
            "ON CONFLICT(scan_id,etype,value,file_id) DO UPDATE SET "
            "detail_json=excluded.detail_json, id_kind=excluded.id_kind, "
            "display=excluded.display", norm)
        self.conn.commit()


    # -------------------------------------------------- canonical contents
    def rebuild_contents(self, scan_id: int) -> dict:
        """Assign canonical content identities by FULL SHA-256 (EDD-006).

        Only files whose hash_mode is 'full' get a content identity; partial
        hashes are explicitly NOT treated as proof of equality. Every file
        location keeps its own row and provenance; nothing is deleted.
        """
        self.conn.execute(
            "UPDATE files SET content_id=NULL "
            "WHERE scan_id=? AND kind='file' AND hash_mode<>'full'",
            (scan_id,))
        groups = self.conn.execute(
            "SELECT sha256, MIN(id) canon, COUNT(*) n, MAX(size) size "
            "FROM files WHERE scan_id=? AND kind='file' AND status='ok' "
            "AND hash_mode='full' AND sha256 IS NOT NULL "
            "GROUP BY sha256", (scan_id,)).fetchall()
        n_groups = n_dupes = 0
        for g in groups:
            self.conn.execute(
                "INSERT INTO contents(sha256,size,ref_count,canonical_file_id) "
                "VALUES(?,?,?,?) ON CONFLICT(sha256) DO UPDATE SET "
                "size=excluded.size, ref_count=excluded.ref_count, "
                "canonical_file_id=excluded.canonical_file_id",
                (g["sha256"], g["size"], g["n"], g["canon"]))
            cid = self.conn.execute(
                "SELECT content_id FROM contents WHERE sha256=?",
                (g["sha256"],)).fetchone()["content_id"]
            self.conn.execute(
                "UPDATE files SET content_id=? WHERE scan_id=? AND sha256=? "
                "AND kind='file' AND status='ok' AND hash_mode='full'",
                (cid, scan_id, g["sha256"]))
            n_groups += 1
            if g["n"] > 1:
                n_dupes += 1
        self.conn.commit()
        return {"content_groups": n_groups, "duplicate_groups": n_dupes}

    def canonical_id(self, scan_id: int, file_id: int) -> int:
        """Map a file id to its canonical id for analysis purposes:
        duplicate copies collapse to the canonical file; everything else
        maps to itself."""
        row = self.conn.execute(
            "SELECT c.canonical_file_id c FROM files f "
            "JOIN contents c ON c.content_id=f.content_id "
            "WHERE f.id=?", (file_id,)).fetchone()
        return int(row["c"]) if row and row["c"] is not None else int(file_id)

    # -------------------------------------------------------- stage state
    def stage_start(self, scan_id: int, stage: str) -> None:
        self.conn.execute(
            "INSERT INTO scan_stages(scan_id,stage,status,started_at) "
            "VALUES(?,?,?,?) ON CONFLICT(scan_id,stage) DO UPDATE SET "
            "status=excluded.status, started_at=excluded.started_at, "
            "finished_at=NULL, records=NULL, detail_json=NULL",
            (scan_id, stage, "running", now_iso()))
        self.conn.commit()
        self.log_event(scan_id, "info", f"stage_{stage}_started", "")

    def stage_finish(self, scan_id: int, stage: str, status: str,
                     records: int | None = None, detail: dict | None = None,
                     policy_hash: str | None = None, stale: int = 0,
                     commit: bool = True, log: bool = True) -> None:
        self._stage_finish_row(scan_id, stage, status, records, detail,
                               policy_hash, stale)
        if commit:
            self.conn.commit()
        if log:
            self.log_event(scan_id, "info" if status != "failed" else "error",
                           f"stage_{stage}_{status}",
                           "" if records is None else f"records={records}")

    def _stage_finish_row(self, scan_id, stage, status, records, detail,
                          policy_hash=None, stale=0) -> None:
        self.conn.execute(
            "INSERT INTO scan_stages(scan_id,stage,status,started_at,"
            "finished_at,records,detail_json,policy_hash,stale) "
            "VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(scan_id,stage) DO UPDATE SET "
            "status=excluded.status, finished_at=excluded.finished_at, "
            "records=excluded.records, detail_json=excluded.detail_json, "
            "policy_hash=COALESCE(excluded.policy_hash, scan_stages.policy_hash),"
            " stale=excluded.stale",
            (scan_id, stage, status, now_iso(), now_iso(), records,
             json.dumps(detail, default=str) if detail else None,
             policy_hash, stale))

    def get_stages(self, scan_id: int) -> dict:
        rows = self.conn.execute(
            "SELECT stage,status,finished_at,records,detail_json,"
            "policy_hash,stale FROM scan_stages WHERE scan_id=?",
            (scan_id,)).fetchall()
        return {r["stage"]: dict(r) for r in rows}

    def log_event(self, scan_id: int | None, level: str, code: str, msg: str) -> None:
        self.conn.execute(
            "INSERT INTO events(scan_id,at,level,code,message) VALUES(?,?,?,?,?)",
            (scan_id, now_iso(), level, code, msg[:2000]))
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

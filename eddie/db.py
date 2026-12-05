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
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import ScanOptions

SCHEMA_VERSION = 1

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
    files_seen INTEGER NOT NULL DEFAULT 0,
    bytes_seen INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    last_progress_at TEXT,
    last_progress_path TEXT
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
    visit_seq INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_files_scan_path ON files(scan_id, rel_path);
CREATE INDEX IF NOT EXISTS idx_files_hash ON files(scan_id, sha256);
CREATE INDEX IF NOT EXISTS idx_files_type ON files(scan_id, detected_type);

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
    score REAL NOT NULL,
    issues_json TEXT NOT NULL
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
"""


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
        ver = self.get_meta("schema_version")
        if ver is None:
            self.set_meta("schema_version", str(SCHEMA_VERSION))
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
        self.conn.execute(
            "UPDATE scans SET status=?, finished_at=? WHERE scan_id=?",
            (status, now_iso(), scan_id),
        )
        self.conn.commit()

    def touch_progress(self, scan_id: int, files: int, bytes_: int,
                       errors: int, path: str) -> None:
        self.conn.execute(
            "UPDATE scans SET files_seen=?, bytes_seen=?, errors=?, "
            "last_progress_at=?, last_progress_path=? WHERE scan_id=?",
            (files, bytes_, errors, now_iso(), path, scan_id),
        )
        self.conn.commit()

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
        error,error_type,visit_seq"""
        normalized = [{**r, "declared_mime": r.get("declared_mime"),
                       "scan_id": scan_id} for r in rows]
        self.conn.executemany(
            """
            INSERT INTO files(scan_id,rel_path,kind,size,mtime_ns,ctime_ns,ext,
                              declared_mime,detected_type,detect_method,
                              sha256,hash_mode,
                              status,error,error_type,visit_seq)
            VALUES(:scan_id,:rel_path,:kind,:size,:mtime_ns,:ctime_ns,:ext,
                   :declared_mime,:detected_type,:detect_method,:sha256,:hash_mode,
                   :status,:error,:error_type,:visit_seq)
            ON CONFLICT(scan_id,rel_path) DO UPDATE SET
                kind=excluded.kind, size=excluded.size, mtime_ns=excluded.mtime_ns,
                ctime_ns=excluded.ctime_ns, ext=excluded.ext,
                declared_mime=excluded.declared_mime,
                detected_type=excluded.detected_type, detect_method=excluded.detect_method,
                sha256=excluded.sha256, hash_mode=excluded.hash_mode,
                status=excluded.status, error=excluded.error,
                error_type=excluded.error_type,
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

    # ----------------------------------------------------------- inspections
    def set_inspection(self, file_id: int, adapter: str, capability: str,
                       payload: dict) -> None:
        self.conn.execute(
            "INSERT INTO inspections(file_id,adapter,capability,payload_json,created_at) "
            "VALUES(?,?,?,?,?)",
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
        self.conn.execute(
            "INSERT INTO classifications(file_id,category,confidence,method,"
            "evidence_json,limitations) VALUES(?,?,?,?,?,?)",
            (file_id, category, round(confidence, 4), method,
             json.dumps(evidence, default=str), limitations),
        )

    def clear_classifications(self, scan_id: int) -> None:
        self.conn.execute(
            "DELETE FROM classifications WHERE file_id IN "
            "(SELECT id FROM files WHERE scan_id=?)", (scan_id,)
        )
        self.conn.commit()

    def add_quality(self, file_id: int, score: float, issues: list) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO quality(file_id,score,issues_json) VALUES(?,?,?)",
            (file_id, round(score, 4), json.dumps(issues, default=str)),
        )

    def add_sensitive(self, file_id: int, detections: dict) -> None:
        self.conn.execute(
            "INSERT INTO sensitive(file_id,detections_json) VALUES(?,?)",
            (file_id, json.dumps(detections, default=str)),
        )

    def clear_derived(self, scan_id: int) -> None:
        """Remove derived analysis rows for a scan (idempotent re-analysis)."""
        self.conn.execute(
            "DELETE FROM sensitive WHERE file_id IN "
            "(SELECT id FROM files WHERE scan_id=?)", (scan_id,))
        self.conn.execute(
            "DELETE FROM quality WHERE file_id IN "
            "(SELECT id FROM files WHERE scan_id=?)", (scan_id,))
        self.conn.execute("DELETE FROM entities WHERE scan_id=?", (scan_id,))
        self.conn.execute("DELETE FROM relationships WHERE scan_id=?", (scan_id,))
        self.conn.commit()

    def add_entities(self, rows: list[tuple]) -> None:
        self.conn.executemany(
            "INSERT INTO entities(scan_id,etype,value,file_id,detail_json) "
            "VALUES(?,?,?,?,?)", rows)
        self.conn.commit()

    def add_relationships(self, rows: list[tuple]) -> None:
        self.conn.executemany(
            "INSERT INTO relationships(scan_id,file_a,file_b,basis,score,detail_json) "
            "VALUES(?,?,?,?,?,?)", rows)
        self.conn.commit()

    def log_event(self, scan_id: int | None, level: str, code: str, msg: str) -> None:
        self.conn.execute(
            "INSERT INTO events(scan_id,at,level,code,message) VALUES(?,?,?,?,?)",
            (scan_id, now_iso(), level, code, msg[:2000]))
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

"""Filesystem discovery scanner.

Properties:
  * Strictly read-only against the source tree; all writes go to SQLite.
  * Explicitly authorized source root; symlink escape is refused and recorded.
  * Symlink-loop safe (inode tracking) and depth bounded.
  * Streaming SHA-256 with head+tail degradation for huge files.
  * Bounded concurrency (thread pool sized by options.max_workers).
  * Incremental: unchanged files (size+mtime, already inspected) keep state.
  * Resumable: scan state is committed in batches; a killed scan is re-opened
    and previously visited files are skipped by their recorded state.
  * Per-file errors never abort the scan.
"""
from __future__ import annotations

import os
import stat as statmod
import sys
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from .config import ScanOptions
from .db import DataStore
from .identify import identify
from .util import head_bytes, sha256_stream


class AuthorizationError(Exception):
    """Raised when a source path is not an authorized, usable directory."""


class SecurityRefusalError(AuthorizationError):
    """Raised when a scan is refused by an explicit security policy (not
    by an unusable path). Distinct exit outcome for EDD-024: security
    refusal (5) vs authorization failure (2)."""



@dataclass
class ScanStats:
    files: int = 0
    dirs: int = 0
    symlinks: int = 0
    bytes: int = 0
    errors: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    gone_marked: int = 0
    refused_symlinks: int = 0
    by_type: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "files": self.files, "dirs": self.dirs, "symlinks": self.symlinks,
            "bytes": self.bytes, "errors": self.errors, "new": self.new,
            "changed": self.changed, "unchanged": self.unchanged,
            "gone_marked": self.gone_marked,
            "refused_symlinks": self.refused_symlinks,
            "by_type": dict(sorted(self.by_type.items(), key=lambda kv: -kv[1])),
        }


def _inside(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


class Scanner:
    def __init__(self, store: DataStore, options: ScanOptions,
                 progress=None, dry_run: bool = False):
        self.store = store
        self.opt = options
        self.progress = progress or (lambda msg: print(msg, file=sys.stderr))
        self.dry_run = dry_run
        self.visit = 0

    # ------------------------------------------------------------------ main
    def scan(self, source: str | Path, resume: bool = True,
             new_scan: bool = False) -> tuple[int, ScanStats]:
        root = Path(source)
        try:
            root = root.resolve(strict=True)
        except (OSError, RuntimeError) as e:
            raise AuthorizationError(f"source path not usable: {source}: {e}")
        if not root.is_dir():
            raise AuthorizationError(f"source is not a directory: {root}")
        if root == Path("/") and os.environ.get("EDDIE_ALLOW_ROOT") != "1":
            raise SecurityRefusalError(
                "refusing to scan the filesystem root; point --source at the "
                "specific authorized directory (set EDDIE_ALLOW_ROOT=1 to "
                "override)")
        if not os.access(root, os.R_OK | os.X_OK):
            raise AuthorizationError(f"source directory not readable: {root}")

        if new_scan:
            running = self.store.get_running_scan(str(root))
            if running:
                self.store.finish_scan(int(running["scan_id"]), "superseded")
                self.store.log_event(int(running["scan_id"]), "warning",
                                     "scan_superseded",
                                     "new scan started while previous was running")
        existing = self.store.get_running_scan(str(root))
        if existing is None and not new_scan:
            # incremental pass: continue the most recent scan for this root
            existing = self.store.latest_completed_scan(str(root))
        if existing and resume:
            scan_id = int(existing["scan_id"])
            self.store.reopen_scan(scan_id)
            self.progress(f"[eddie] resuming scan {scan_id} of {root} "
                          f"(incremental; unchanged files are skipped)")
        else:
            if existing:
                self.store.finish_scan(int(existing["scan_id"]), "superseded")
            scan_id = self.store.open_scan(str(root), self.opt)
            self.progress(f"[eddie] scan {scan_id} started on {root}")

        self.visit = self.store.bump_visit(scan_id)
        stats = ScanStats()
        batch: list[dict] = []
        self._invalidated_rels = []  # EDD-026: new/changed -> invalidate derived
        last_progress = time.monotonic()

        def flush() -> None:
            if batch and not self.dry_run:
                self.store.upsert_files_many(scan_id, batch)
                batch.clear()

        pool = ThreadPoolExecutor(max_workers=self.opt.max_workers,
                                  thread_name_prefix="eddie-hash")
        pending: set[Future] = set()
        window = self.opt.max_workers * 4
        limit_hit = False

        stack: list[tuple[Path, int]] = [(root, 0)]
        try:
            root_st = root.stat()
            visited_dirs: set[tuple[int, int]] = {(root_st.st_dev, root_st.st_ino)}
        except OSError as e:
            pool.shutdown(wait=False, cancel_futures=True)
            raise AuthorizationError(f"cannot stat source root: {e}")

        try:
            while stack and not limit_hit:
                d, depth = stack.pop()
                try:
                    it = os.scandir(d)
                except PermissionError:
                    self._record_dir_error(root, d, "permission_denied",
                                           "directory not readable", batch)
                    stats.errors += 1
                    continue
                except OSError as e:
                    self._record_dir_error(root, d, "io_error", str(e), batch)
                    stats.errors += 1
                    continue
                with it:
                    for entry in it:
                        while len(pending) >= window:
                            self._drain_one(pending, batch, stats)
                        path = Path(entry.path)
                        try:
                            is_link = entry.is_symlink()
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_link = is_dir = False
                        if is_link:
                            self._handle_symlink(root, path, batch, stats)
                        elif is_dir:
                            self._handle_dir(root, path, depth, visited_dirs,
                                             stack, batch, stats)
                        else:
                            pending.add(pool.submit(self._process_file, scan_id,
                                                    root, path))
                        if len(batch) >= self.opt.db_batch_size:
                            flush()
                        if (stats.files and stats.files % self.opt.progress_every == 0
                                and time.monotonic() - last_progress >= self.opt.progress_seconds):
                            last_progress = time.monotonic()
                            self.progress(
                                f"[eddie] scan {scan_id}: {stats.files} files, "
                                f"{stats.bytes} bytes, {stats.errors} errors")
                            self.store.touch_progress(scan_id, stats.files,
                                                      stats.bytes, stats.errors, str(path))
                        if self.opt.max_files and stats.files >= self.opt.max_files:
                            self.progress(f"[eddie] max_files limit reached "
                                          f"({self.opt.max_files}); stopping walk")
                            limit_hit = True
                            break

            while pending:
                self._drain_one(pending, batch, stats)
            flush()
        except KeyboardInterrupt:
            flush()
            self.store.touch_progress(scan_id, stats.files, stats.bytes,
                                      stats.errors, "INTERRUPTED")
            self.store.log_event(scan_id, "warning", "scan_interrupted",
                                 "interrupted; re-run discover to resume")
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

        if not self.dry_run and not limit_hit:
            stats.gone_marked = self.store.mark_gone(scan_id, self.visit)
        if not self.dry_run and not limit_hit and (stats.new
                                                   or stats.changed
                                                   or stats.gone_marked):
            # EDD-026: every inventory event that can alter derived
            # analysis - NEW, changed, gone, restored (returns as new),
            # re-canonicalised duplicates, or eligibility changes -
            # invalidates the analytical stages. Freshness is driven by
            # the inventory revision; unchanged datasets stay fresh
            # because none of their events reach this path.
            inv: list[int] = []
            for rel in self._invalidated_rels:
                fid = self.store.file_id(scan_id, rel)
                if fid:
                    inv.append(fid)
            inv += [int(r["id"]) for r in self.store.query(
                "SELECT id FROM files WHERE scan_id=? AND status='gone'",
                (scan_id,))]
            if inv:
                self.store.invalidate_files(
                    scan_id, inv,
                    reason=f"discover: {stats.new} new, "
                           f"{stats.changed} changed, "
                           f"{stats.gone_marked} gone")
        if not limit_hit:
            # EDD-001: per-run deltas stored separately from cumulative totals
            self.store.set_run_stats(scan_id, {
                "new": stats.new, "changed": stats.changed,
                "unchanged": stats.unchanged, "errors": stats.errors,
                "gone": stats.gone_marked})
            self.store.finish_scan(scan_id, "completed")
        self.progress(
            f"[eddie] scan {scan_id} "
            f"{'complete' if not limit_hit else 'partial (limit)'}: "
            f"{stats.files} files, {stats.dirs} dirs, {stats.errors} errors "
            f"({stats.new} new, {stats.changed} changed, "
            f"{stats.unchanged} unchanged)")
        return scan_id, stats

    # -------------------------------------------------------------- handlers
    def _handle_symlink(self, root, path, batch, stats) -> None:
        rel = str(path.relative_to(root))
        row = {"rel_path": rel, "kind": "symlink", "size": None,
               "mtime_ns": None, "ctime_ns": None, "ext": path.suffix.lower(),
               "detected_type": "symlink", "detect_method": "fs",
               "sha256": None, "hash_mode": "none", "status": "ok",
               "error": None, "error_type": None, "visit_seq": self.visit}
        try:
            target = path.resolve(strict=False)
            if not _inside(root, target):
                row["status"] = "error"
                row["error_type"] = "symlink_escape"
                row["error"] = (f"symlink points outside authorized source: "
                                f"{target}")
                stats.refused_symlinks += 1
            elif self.opt.follow_symlink_dirs and target.is_dir():
                row["error"] = f"traversed (inside source): {target}"
        except OSError as e:
            row["status"] = "error"
            row["error_type"] = "symlink_error"
            row["error"] = str(e)[:500]
        batch.append(row)
        stats.symlinks += 1

    def _handle_dir(self, root, path, depth, visited_dirs, stack, batch, stats) -> None:
        try:
            st = path.stat()
        except OSError:
            st = None
        if st:
            key = (st.st_dev, st.st_ino)
            if key in visited_dirs:
                return  # loop guard
            visited_dirs.add(key)
        rel = str(path.relative_to(root))
        if depth + 1 > self.opt.max_depth:
            stats.errors += 1
            self.store.log_event(None, "warning", "max_depth",
                                 f"depth limit reached at {rel}")
            return
        batch.append({"rel_path": rel + "/", "kind": "dir",
                      "size": st.st_size if st else None,
                      "mtime_ns": st.st_mtime_ns if st else None,
                      "ctime_ns": st.st_ctime_ns if st else None,
                      "ext": None, "detected_type": "dir", "detect_method": "fs",
                      "sha256": None, "hash_mode": "none", "status": "ok",
                      "error": None, "error_type": None, "visit_seq": self.visit})
        stack.append((path, depth + 1))
        stats.dirs += 1

    def _drain_one(self, pending, batch, stats) -> None:
        done, rest = wait(pending, return_when=FIRST_COMPLETED)
        pending.clear()
        pending.update(rest)
        for fut in done:  # process ALL completed futures, not just one
            row, tag = fut.result()
            if row is None:
                if tag == "unchanged":
                    stats.unchanged += 1
                continue
            batch.append(row)
            stats.files += 1
            stats.bytes += row["size"] or 0
            t = row["detected_type"] or "unknown"
            stats.by_type[t] = stats.by_type.get(t, 0) + 1
            if row["status"] == "error":
                stats.errors += 1
            if tag == "new":
                stats.new += 1
                self._invalidated_rels.append(row["rel_path"])
            elif tag == "changed":
                stats.changed += 1
                self._invalidated_rels.append(row["rel_path"])

    def _record_dir_error(self, root, d, etype, msg, batch) -> None:
        try:
            rel = str(Path(d).relative_to(root)) + "/"
        except ValueError:
            rel = str(d)
        batch.append({"rel_path": rel, "kind": "dir", "size": None,
                      "mtime_ns": None, "ctime_ns": None, "ext": None,
                      "detected_type": "dir", "detect_method": "fs",
                      "sha256": None, "hash_mode": "none", "status": "error",
                      "error": msg[:500], "error_type": etype,
                      "visit_seq": self.visit})

    # ------------------------------------------------------------------ file
    def _err_row(self, rel, size, mtime, ctime, etype, msg,
                 dtype=None, method=None):
        return {"rel_path": rel, "kind": "file", "size": size,
                "mtime_ns": mtime, "ctime_ns": ctime,
                "ext": Path(rel).suffix.lower(), "detected_type": dtype,
                "detect_method": method, "sha256": None, "hash_mode": "none",
                "status": "error", "error": str(msg)[:500],
                "error_type": etype, "visit_seq": self.visit}

    def _process_file(self, scan_id, root, path) -> tuple[dict | None, str]:
        rel = str(path.relative_to(root))
        try:
            st = path.stat()
        except FileNotFoundError:
            return self._err_row(rel, None, None, None, "vanished",
                                 "file vanished during scan"), "new"
        except PermissionError as e:
            return self._err_row(rel, None, None, None, "permission_denied", e), "new"
        except OSError as e:
            return self._err_row(rel, None, None, None, "io_error", e), "new"
        if not statmod.S_ISREG(st.st_mode):
            return None, "special"  # fifo/socket/device
        prev = self.store.file_state(scan_id, rel)
        if (prev and prev["status"] == "ok" and prev["size"] == st.st_size
                and prev["mtime_ns"] == st.st_mtime_ns and prev["sha256"]):
            if prev["visit_seq"] != self.visit:
                # unchanged across runs: keep it alive for mark_gone
                self.store.keep_file_visit(int(prev["id"]), self.visit)
            return None, "unchanged"
        ext = path.suffix.lower()
        try:
            head = head_bytes(path, self.opt.max_header_read)
        except PermissionError as e:
            return self._err_row(rel, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                                 "permission_denied", e), "changed" if prev else "new"
        except OSError as e:
            return self._err_row(rel, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                                 "io_error", e), "changed" if prev else "new"
        if not head and st.st_size > 0:
            return self._err_row(rel, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                                 "read_empty", "read returned no data",
                                 "inaccessible", "heuristic"), \
                "changed" if prev else "new"
        dtype, mime, method = identify(path, head)
        digest, eff_mode = sha256_stream(
            path, self.opt.hash_mode, limit=self.opt.hash_size_limit,
            headtail=self.opt.headtail_chunk)
        tag = "changed" if prev and prev["status"] == "ok" else "new"
        row = {"rel_path": rel, "kind": "file", "size": st.st_size,
               "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns,
               "ext": ext, "detected_type": dtype, "detect_method": method,
               "sha256": digest, "hash_mode": eff_mode, "status": "ok",
               "error": None, "error_type": None, "visit_seq": self.visit,
               "declared_mime": mime,
               # EDD-016: identity captured at discovery for validation
               # at inspection time (detect replacement between passes)
               "dev": st.st_dev, "ino": st.st_ino}
        return row, tag

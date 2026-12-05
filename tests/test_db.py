"""Concurrency defect regression: pysqlite statement-cache race.

Root cause (verified by instrumentation): pysqlite caches prepared
statements per connection keyed by SQL string. When two worker threads
run the *same* SELECT through `conn.execute(...)` and only one thread
performs `fetchone()` *after* the lock was released, the second thread's
execute() calls sqlite3_reset() on the shared statement and the first
thread's fetchone() returns None. Effect: scanner sees prev=None for a
file that is already in the DB and re-tags it "new" on incremental
scans. Flaky: only manifests under thread-timing coincidence.

Fix contract: every read on a shared connection must execute AND fetch
atomically while holding the connection lock (see DataStore.query).

This test stresses file_state() concurrently with writes and fails
intermittently (~20-50%) on the unfixed implementation.
"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eddie.db import DataStore  # noqa: E402


class TestConcurrentFileState(unittest.TestCase):
    def test_file_state_no_dropped_reads(self):
        tmp = tempfile.mkdtemp()
        db = DataStore(Path(tmp) / "race.db")
        scan_id = db.open_scan("/fake", __import__(
            "eddie.config", fromlist=["ScanOptions"]).ScanOptions())

        rows = [{"rel_path": f"dir/file_{i}.bin", "kind": "file", "size": i,
                 "mtime_ns": 1000 + i, "ctime_ns": 1000 + i, "ext": ".bin",
                 "declared_mime": None, "detected_type": "bin",
                 "detect_method": "heuristic", "sha256": "ab" * 32,
                 "hash_mode": "full", "status": "ok", "error": None,
                 "error_type": None, "visit_seq": 1}
                for i in range(400)]
        db.upsert_files_many(scan_id, rows)

        misses = []
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                for i in range(400):
                    st = db.file_state(scan_id, f"dir/file_{i}.bin")
                    if st is None:
                        misses.append(f"dir/file_{i}.bin")

        def writer():
            # concurrent writes of unrelated rows to keep statements churning
            n = 0
            while not stop.is_set():
                n += 1
                db.upsert_files_many(scan_id, [
                    {"rel_path": f"w/w_{j}_{n}.bin", "kind": "file",
                     "size": j, "mtime_ns": j, "ctime_ns": j, "ext": ".bin",
                     "declared_mime": None, "detected_type": "bin",
                     "detect_method": "heuristic", "sha256": None,
                     "hash_mode": "none", "status": "ok", "error": None,
                     "error_type": None, "visit_seq": 1}
                    for j in range(50)])

        threads = [threading.Thread(target=reader) for _ in range(4)]
        threads.append(threading.Thread(target=writer))
        for t in threads:
            t.start()
        import time
        time.sleep(2.0)
        stop.set()
        for t in threads:
            t.join(timeout=10)

        self.assertEqual(
            misses, [],
            f"file_state() returned None {len(misses)}x for rows that exist "
            f"(statement-cache race; e.g. {misses[:3]})")


if __name__ == "__main__":
    unittest.main()

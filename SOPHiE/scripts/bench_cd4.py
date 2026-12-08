"""CD4-015 bounded benchmarks for the CD4-era capabilities.

Measures operations introduced or extended during CD4 on synthetic
data at bounded scale. Wall time, peak RSS delta, storage growth and
latency percentiles. These are BOUNDED workloads (no 1M-row stress —
CD-003's bench_scale.py covers raw ingest/lookup scale); they measure
the intelligence/sync/observability surface specifically.

Run: PYTHONPATH=. python3 scripts/bench_cd4.py [--out PATH]
Writes a JSON report; prints a human summary. Never touches the gate
fabric (builds its own scratch under the system temp dir).
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sophie.memory.org import approve, propose          # noqa: E402
from sophie.query.api import QueryAPI                   # noqa: E402
from sophie.sources import registry                     # noqa: E402
from sophie.storage.db import Store                     # noqa: E402
from sophie.sync import SyncEngine                      # noqa: E402

REPO = Path(__file__).resolve().parents[1]
CORPUS = REPO / "synthetic" / "corpus"
MAPPING = REPO / "synthetic" / "mappings" / "mr_mappings.json"
EDDIE = REPO.parent / "EDDiE" / "bin" / "eddie"
ENT = "SYN-MR"
FILES = ["ERP/Maestros/clientes_master.csv",
         "ERP/Maestros/proveedores_master.csv",
         "Ventas/ordenes_venta_2025.csv",
         "Compras/ordenes_compra_2025.csv"]

results: dict = {}


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


class timer:
    def __init__(self, key):
        self.key = key

    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *a):
        results[self.key] = round((time.perf_counter() - self.t0)
                                  * 1000, 2)


def main(out_path: str | None):
    tmp = Path(tempfile.mkdtemp(prefix="cd4bench-"))
    r0, m0 = rss_mb(), None
    store = Store(tmp / "fabric.db")
    store.con.execute("INSERT INTO enterprise(id,name) VALUES(?,?)",
                      (ENT, "MR"))
    store.con.commit()

    # ---- 1. source registration (100 synthetic sources) ----
    with timer("source_register_100_ms"):
        for i in range(100):
            registry.register(store, ENT, {"source_key": f"bench-{i}",
                                           "name": f"bench {i}",
                                           "source_type":
                                               "csv_dataset"},
                              registered_by="human:bench")

    # ---- staging + full sync D1 ----
    staging = tmp / "staging"
    for rel in FILES:
        dst = staging / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CORPUS / rel, dst)
    eng = SyncEngine(store, ENT, eddie_bin=str(EDDIE),
                     mapping_path=str(MAPPING),
                     work_root=tmp / "sync")

    def deliver(did, seq):
        eng.register_delivery("erp.csv", did, seq=seq, kind="full",
                              staging_root=staging,
                              actor="human:bench")
        o = eng.apply_delivery("erp.csv", did, staging_root=staging)
        assert o["status"] == "applied", o
        return o

    registry.register(store, ENT, {"source_key": "erp.csv",
                                   "name": "ERP CSV",
                                   "source_type": "csv_dataset"},
                      registered_by="human:bench")
    m0 = os.path.getsize(tmp / "fabric.db")
    with timer("sync_full_d1_ms"):
        deliver("D1", 1)
    results["sync_full_d1_storage_growth_kb"] = round(
        (os.path.getsize(tmp / "fabric.db") - m0) / 1024)

    # ---- 2. incremental-style delivery (one modified file) ----
    so = staging / "Ventas/ordenes_venta_2025.csv"
    lines = so.read_text(encoding="utf-8").splitlines()
    with open(so, "w", encoding="utf-8", newline="") as f:
        f.write("\r\n".join(lines)
                + "\r\nSYN-SO-30999901,SYN-CLI-1007,2099-01-05,"
                  "SYN-PRT-9008,4,4000.0,ABIERTO\r\n")
    with timer("sync_d2_one_file_ms"):
        deliver("D2", 2)

    # ---- 3. snapshot comparison on a repeat delivery (no change) ----
    with timer("sync_d3_no_change_ms"):
        eng.register_delivery("erp.csv", "D3", seq=3, kind="full",
                              staging_root=staging,
                              actor="human:bench")
        o = eng.apply_delivery("erp.csv", "D3", staging_root=staging)
        results["sync_d3_status"] = o["status"]

    api = QueryAPI(store, ENT)

    # ---- 4. data-quality assessment ----
    with timer("dq_assess_ms"):
        api.dq_assess()

    # ---- 5. anomaly scan ----
    with timer("anomaly_scan_ms"):
        a = api.anomaly_scan()
    results["anomaly_scan_signals"] = \
        (a.get("data") or {}).get("anomalies_total")

    # ---- 6. workflow register + run ----
    wf = {"workflow_id": "bench_dq", "version": 1,
          "name": "bench dq workflow",
          "title": "bench dq", "objective": "bench",
          "business_purpose": "bench",
          "plan": [{"step": 1, "op": "dq_summary", "args": {}}],
          "known_limitations": ["bench"]}
    with timer("workflow_register_ms"):
        wr = api.workflow_register(json.dumps(wf),
                                   actor="human:bench")
    assert wr["status"] == "ok", wr
    with timer("workflow_run_ms"):
        run = api.workflow_run("bench_dq", actor="human:bench")
    assert run["status"] == "ok", run

    # ---- 7. generations compare ----
    with timer("generations_compare_ms"):
        gc = api.generations_compare()
    assert gc["status"] == "ok", gc

    # ---- 8. organizational memory propose+approve ----
    with timer("memory_propose_approve_ms"):
        p = propose(store, ENT, kind="business_definition",
                    key="bench_def", title="bench",
                    body={"rule": "x"}, proposed_by="human:bench")
        approve(store, ENT, p["memory_id"], approved_by="human:bench")

    # ---- 9. ops_status latency (50 calls: median + p95) ----
    lat = []
    for _ in range(50):
        t0 = time.perf_counter()
        api.ops_status()
        lat.append((time.perf_counter() - t0) * 1000)
    results["ops_status_ms"] = {
        "median": round(statistics.median(lat), 2),
        "p95": round(sorted(lat)[int(0.95 * len(lat)) - 1], 2)}

    # ---- 10. generations_compare on the 2-gen fabric done; point
    # lookup sanity (p95 over 500 evidence fetches) ----
    eids = [r["id"] for r in store.con.execute(
        "SELECT id FROM evidence LIMIT 500")]
    lat = []
    for e in eids:
        t0 = time.perf_counter()
        api.evidence(e)
        lat.append((time.perf_counter() - t0) * 1000)
    if lat:
        results["evidence_lookup_ms"] = {
            "n": len(lat),
            "median": round(statistics.median(lat), 3),
            "p95": round(sorted(lat)[int(0.95 * len(lat)) - 1], 3)}

    results["peak_rss_delta_mb"] = round(rss_mb() - r0, 1)
    results["final_fabric_mb"] = round(
        os.path.getsize(tmp / "fabric.db") / 1e6, 2)
    results["schema_version"] = store.get_meta("schema_version")
    store.con.close()
    shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps(results, indent=2))
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(results, indent=2))
        print(f"written: {out_path}", file=sys.stderr)


if __name__ == "__main__":
    out = None
    if "--out" in sys.argv:
        out = sys.argv[sys.argv.index("--out") + 1]
    main(out)

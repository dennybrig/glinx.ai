#!/usr/bin/env python3
"""EDD-019 synthetic relationship-discovery scalability benchmark.

Lightweight generated fixtures (small physical files + synthetic
inspection payloads and entity hints) at 100 / 1,000 / 10,000 eligible
schemas, plus a high-frequency shared-identifier stress component.

Measures: wall time of the discovery stage, candidate pairs generated,
pair expansions performed, relationships emitted, generic suppression
counts, budget hits, and peak process memory.

Synthetic data only. No enterprise-scale extrapolation is implied by
these numbers; they bound the behaviour of the implemented algorithm
on generated structures.

Usage:
  .venv/bin/python scripts/bench_relationships.py [--sizes 100,1000,10000]
      [--out reports/bench_relationships_v012.json] [--keep]
"""
from __future__ import annotations

import argparse
import json
import random
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eddie.config import ScanOptions            # noqa: E402
from eddie.db import DataStore                  # noqa: E402
from eddie.entities import discover             # noqa: E402
from eddie.scanner import Scanner               # noqa: E402

FAMILY_FILES = 10        # files per schema family
FAMILY_COLS = 8          # family-specific columns (structural evidence)
ALWAYS_COLS = ["id", "fecha", "estado"]  # ubiquitous columns
SHARE_PER_PAIR = 3       # identifier values shared by each related pair
HOT_FRACTION = 0.30      # high-frequency identifier stress
VALUES_PER_FILE = 20     # distinct identifiers per file (noise)


def build_corpus(root: Path, n_files: int, seed: int) -> None:
    rng = random.Random(seed)
    fams = max(1, n_files // FAMILY_FILES)
    for i in range(n_files):
        fam = i % fams
        d = root / f"fam{fam % 100:02d}" / f"g{fam // 100:02d}"
        d.mkdir(parents=True, exist_ok=True)
        # tiny physical file; content irrelevant (payloads are synthetic)
        (d / f"file_{i:06d}.csv").write_text(
            f"seed,{rng.randint(0, 999)}\n", encoding="utf-8")


def index_files(db: DataStore, root: Path, quiet=True) -> int:
    opt = ScanOptions(hash_mode="none", inspect_level="metadata",
                      max_workers=4, progress_every=5000)
    sid, stats = Scanner(db, opt,
                         progress=(lambda m: None) if quiet else None
                         ).scan(root)
    return sid


def attach_synthetic_analysis(db: DataStore, sid: int, seed: int) -> dict:
    """Insert structure payloads + entity hints directly (the benchmark
    measures the relationship stage, not the adapters)."""
    rng = random.Random(seed + 1)
    files = [dict(r) for r in db.conn.execute(
        "SELECT id, rel_path FROM files WHERE scan_id=? AND kind='file' "
        "ORDER BY rel_path", (sid,))]
    n = len(files)
    fams = max(1, n // FAMILY_FILES)
    # --- structure payloads
    for i, f in enumerate(files):
        fam = i % fams
        cols = ALWAYS_COLS + [f"fam{fam}_col{k}" for k in
                              range(FAMILY_COLS)]
        db.set_inspection(f["id"], "bench", "structure",
                          {"columns": [{"name": c} for c in cols],
                           "rows_estimate": 500})
    # --- entity hints
    hints = []
    hot_value = "HOT-SHARED-IDENTIFIER"
    hot_n = int(n * HOT_FRACTION)
    hot_files = rng.sample(range(n), hot_n)
    for idx in hot_files:
        hints.append((sid, "invoice_no", hot_value, files[idx]["id"],
                      json.dumps({"bench": True})))
    # related pairs: (0,1), (2,3)... within each family
    for fam in range(fams):
        members = [i for i in range(n) if i % fams == fam]
        for a, b in zip(members[0::2], members[1::2]):
            for k in range(SHARE_PER_PAIR):
                v = f"V-{fam}-{a}-{k}"
                for idx in (a, b):
                    hints.append((sid, "invoice_no", v, files[idx]["id"],
                                  json.dumps({"bench": True})))
    # noise values (unique per file: never a candidate)
    for i, f in enumerate(files):
        for k in range(VALUES_PER_FILE):
            hints.append((sid, "invoice_no", f"N-{i}-{k}", f["id"],
                          json.dumps({"bench": True})))
    db.add_entities(hints)
    return {"files": n, "hints": len(hints),
            "hot_value_files": hot_n,
            "expected_true_pairs": (n // 2)}


def run_size(n_files: int, keep: bool) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"eddie-bench-{n_files}-"))
    try:
        db = DataStore(tmp / "bench.db")
        root = tmp / "src"
        root.mkdir()
        t0 = time.monotonic()
        build_corpus(root, n_files, seed=n_files)
        sid = index_files(db, root)
        built_in = round(time.monotonic() - t0, 2)
        meta = attach_synthetic_analysis(db, sid, seed=n_files)

        opt = ScanOptions()
        t0 = time.monotonic()
        st = discover(db, sid, progress=lambda m: None,
                      limits=dict(opt.rel_limits) or None)
        secs = round(time.monotonic() - t0, 3)
        peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

        result = {
            "eligible_files": n_files,
            "fixture": meta,
            "fixture_build_seconds": built_in,
            "discover_seconds": secs,
            "status": st["status"],
            "relationships": st["relationships"],
            "kinds": st["kinds"],
            "candidate_pairs": st["index_stats"]["candidate_pairs"],
            "pairs_expanded_values":
                st["index_stats"]["pairs_expanded_values"],
            "pairs_expanded_schema":
                st["index_stats"]["pairs_expanded_schema"],
            "generic_suppressed_values":
                st["index_stats"]["generic_suppressed_values"],
            "generic_suppressed_columns":
                st["index_stats"]["generic_suppressed_columns"],
            "budget_exceeded": st["coverage"]["budget_exceeded"],
            "complete": st["coverage"]["complete"],
            "peak_rss_mb": round(peak_kb / 1024.0, 1),
            "limits": {k: st["limits"][k] for k in
                       ("max_candidate_pairs", "max_relationships",
                        "max_posting_list", "time_budget_s")},
        }
        db.close()
        return result
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="100,1000,10000")
    ap.add_argument("--out",
                    default=str(ROOT / "reports" /
                                "bench_relationships_v012.json"))
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    results = []
    for n in [int(x) for x in args.sizes.split(",")]:
        print(f"[bench] n={n} ...", file=sys.stderr, flush=True)
        r = run_size(n, args.keep)
        results.append(r)
        print(json.dumps(r, indent=2))
    out = {
        "release": "v0.1.2",
        "note": ("Synthetic generated fixtures. Measures the bounded "
                 "index-driven relationship stage only. NOT an "
                 "enterprise-scale performance claim: real corpora "
                 "differ in identifier density, file count and I/O."),
        "results": results,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[bench] wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

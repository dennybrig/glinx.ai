#!/usr/bin/env python3
"""CD3-012 bounded scale benchmark for the SOPHiE knowledge fabric.

Deterministic synthetic load (fixed seed, SYN-BENCH-* keys) sized to a
tier, then p50/p95/p99 latency for the real query hot paths — the same
SQL shapes QueryAPI uses. Gates are ABSOLUTE ceilings measured on THIS
machine class (aarch64): they exist to catch regressions (a missing
index turning a point lookup into a scan), not to advertise cloud
numbers. Bounded by construction: max tier 1M, max iters 2000.

Usage:
  python3 scripts/bench_scale.py --db /path/scratch/bench.db --tier 100k
Exit 0 = RESULT: PASS, 2 = gate exceeded, 4 = bad usage.
"""
from __future__ import annotations

import argparse
import hashlib
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sophie.storage.db import Store  # noqa: E402

ENT = "SYN-MR"
ETYPES = ("Supplier", "Product", "Customer", "Order", "Invoice",
          "Warehouse")
TIERS = {"10k": 10_000, "100k": 100_000, "1M": 1_000_000}
SEED = 20261208

# p95 ceilings in ms, per tier: entity, facts, 2-hop, queue, queue-worst,
# fts10. Deliberately loose vs observed µs-level lookups; they catch
# plan regressions, not noise.
GATES = {
    "10k":  [3, 3, 6, 25, 25, 25],
    "100k": [5, 5, 10, 50, 50, 50],
    "1M":   [10, 10, 25, 150, 150, 150],
}


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def generate(store: Store, n: int) -> dict:
    """Insert n entities + 3n facts + ~2n relationships + n/10 documents
    (3 passages each) + 1% candidate rels. Deterministic. Returns stats
    incl. insert throughput."""
    con = store.con
    now = store.now()
    con.execute("INSERT OR IGNORE INTO enterprise(id,name,created_at)"
                " VALUES(?,?,?)", (ENT, "Synthetic MR", now))
    t0 = time.perf_counter()

    def chunked(seq, size=20_000):
        for i in range(0, len(seq), size):
            yield seq[i:i + size]

    for c in chunked([(ENT, ETYPES[i % 6], f"SYN-BENCH-{i:09d}",
                       f"Bench entity {i}", "active", now, now)
                      for i in range(n)]):
        con.executemany(
            "INSERT INTO entity(enterprise_id,etype,canonical_key,"
            "display_name,status,first_seen,updated_at)"
            " VALUES(?,?,?,?,?,?,?)", c)
    con.commit()
    ent_done = time.perf_counter()

    facts, rels, cands = [], [], []
    rng = random.Random(SEED)
    for i in range(n):
        eid = i + 1  # entity rowids are 1..n in insert order
        for a in range(3):
            facts.append((ENT, eid, f"b_attr_{a}", f'"v{i}-{a}"',
                          "text", "value", "current", 1, now))
        dst = (i * 7 + 3) % n + 1
        rels.append((ENT, "BENCH_LINKS", eid, dst, "verified",
                     "bench", None, 1, now))
        if rng.random() < 0.01:
            dst2 = (i * 13 + 5) % n + 1
            cands.append((ENT, "BENCH_MAYBE", eid, dst2, "candidate",
                          "bench", round(rng.random(), 3), 1, now))
    for c in chunked(facts):
        con.executemany(
            "INSERT INTO fact(enterprise_id,entity_id,attr,value_json,"
            "value_type,value_status,status,generation,observed_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)", c)
    for c in chunked(rels + cands):
        con.executemany(
            "INSERT INTO relationship(enterprise_id,rel_type,src_entity,"
            "dst_entity,status,method,score,generation,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)", c)
    con.commit()
    graph_done = time.perf_counter()

    # documents + passages + FTS (n/10 docs, 3 passages each)
    ndocs = max(1, n // 10)
    docs, passgs, fts = [], [], []
    pid = 0
    for d in range(ndocs):
        key = f"bench/doc_{d:08d}.md"
        docs.append((ENT, key, 1, "md", f"Bench doc {d}", 128,
                     _sha(key), now, "bench", "current"))
    for c in chunked(docs):
        con.executemany(
            "INSERT INTO document(enterprise_id,doc_key,version,doc_type,"
            "title,bytes,content_sha256,ingested_at,extractor,status)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)", c)
    did0 = con.execute("SELECT MIN(id) FROM document").fetchone()[0]
    for d in range(ndocs):
        did = did0 + d
        for o in range(3):
            pid += 1
            kw = f"benchkw{(d * 3 + o) % 2000}"
            txt = (f"bench passage {pid} keyword {kw} "
                   + "lorem ipsum synthetique " * 12)
            passgs.append((did0 + d, ENT, o, "paragraph", 0, len(txt),
                           txt, _sha(txt)))
            fts.append((pid, ENT, did, txt))
    for c in chunked(passgs):
        con.executemany(
            "INSERT INTO doc_passage(document_id,enterprise_id,ordinal,"
            "kind,start_char,end_char,text,text_sha256)"
            " VALUES(?,?,?,?,?,?,?,?)", c)
    for c in chunked(fts):
        con.executemany(
            "INSERT INTO passage_fts(passage_id,enterprise_id,"
            "document_id,text) VALUES(?,?,?,?)", c)
    con.commit()
    total = time.perf_counter() - t0
    rows = n + len(facts) + len(rels) + len(cands) + ndocs + pid \
        + pid
    return {"entities": n, "facts": len(facts),
            "relationships": len(rels) + len(cands), "documents": ndocs,
            "passages": pid, "seconds": round(total, 2),
            "entity_phase_s": round(ent_done - t0, 2),
            "graph_phase_s": round(graph_done - ent_done, 2),
            "rows_per_sec": int(rows / total)}


def _timeit(fn, iters: int) -> list[float]:
    ts = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) * 1000.0)
    return ts


def run_ops(store: Store, n: int, iters: int) -> list[dict]:
    con = store.con
    rng = random.Random(SEED + 1)
    picks = [rng.randrange(n) + 1 for _ in range(iters)]
    ent_idx = [p - 1 for p in picks]  # rowid p is generation index p-1
    kws = [f"benchkw{rng.randrange(2000)}" for _ in range(iters)]
    out = []

    def op_entity(i):
        e = ent_idx[i]
        con.execute(
            "SELECT id, display_name FROM entity WHERE enterprise_id=?"
            " AND etype=? AND canonical_key=?",
            (ENT, ETYPES[e % 6], f"SYN-BENCH-{e:09d}")).fetchone()

    def op_facts(i):
        con.execute(
            "SELECT id, attr, value_json FROM fact WHERE enterprise_id=?"
            " AND entity_id=? AND status='current' ORDER BY attr",
            (ENT, picks[i])).fetchall()

    def op_two_hop(i):
        rows = con.execute(
            "SELECT rel_type, dst_entity FROM relationship"
            " WHERE enterprise_id=? AND src_entity=?"
            "  AND status='verified' LIMIT 20",
            (ENT, picks[i])).fetchall()
        if rows:
            con.execute(
                "SELECT rel_type, dst_entity FROM relationship"
                " WHERE enterprise_id=? AND src_entity=?"
                "  AND status='verified' LIMIT 20",
                (ENT, rows[0]["dst_entity"])).fetchall()

    def op_queue(_i):
        con.execute(
            "SELECT id, rel_type, src_entity, dst_entity, score"
            " FROM relationship WHERE enterprise_id=?"
            " AND status='candidate' ORDER BY id LIMIT 50",
            (ENT,)).fetchall()

    def op_queue_worst(_i):
        # worst case for the queue shape: predicate matches almost
        # nothing, so early-termination cannot save the scan
        con.execute(
            "SELECT id, rel_type FROM relationship WHERE enterprise_id=?"
            " AND status='candidate' AND rel_type='BENCH_ABSENT'"
            " ORDER BY id LIMIT 50",
            (ENT,)).fetchall()

    def op_fts(i):
        con.execute(
            "SELECT passage_id, bm25(passage_fts) s FROM passage_fts"
            " WHERE passage_fts MATCH ? ORDER BY s LIMIT 10",
            (kws[i],)).fetchall()

    for name, fn in (("entity_by_key", op_entity),
                     ("facts_current", op_facts),
                     ("traverse_2hop", op_two_hop),
                     ("review_queue", op_queue),
                     ("review_queue_worst", op_queue_worst),
                     ("fts_top10", op_fts)):
        for _ in range(20):  # warm the page cache
            fn(0)
        ts = _timeit(lambda: fn(rng.randrange(iters))
                     if name in ("entity_by_key", "facts_current",
                                 "traverse_2hop", "fts_top10")
                     else fn(0), iters)
        ts.sort()
        out.append({
            "op": name,
            "p50_ms": round(statistics.median(ts), 3),
            "p95_ms": round(ts[int(0.95 * (len(ts) - 1))], 3),
            "p99_ms": round(ts[int(0.99 * (len(ts) - 1))], 3)})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True)
    ap.add_argument("--tier", default="100k", choices=sorted(TIERS))
    ap.add_argument("--iters", type=int, default=200)
    args = ap.parse_args(argv)
    if not 1 <= args.iters <= 2000:
        print("iters must be 1..2000 (bounded by design)")
        return 4
    dbp = Path(args.db)
    if dbp.exists():
        print(f"refusing to overwrite {dbp} (evidence discipline)")
        return 4
    n = TIERS[args.tier]
    store = Store(dbp)
    gen = generate(store, n)
    ops = run_ops(store, n, args.iters)
    size_mb = round(dbp.stat().st_size / 1e6, 1)
    print(f"tier={args.tier} iters={args.iters} seed={SEED} "
          f"machine=local")
    print("load:", {k: v for k, v in gen.items()})
    print(f"db_size_mb={size_mb}")
    failures = []
    for row, ceiling in zip(ops, GATES[args.tier]):
        ok = row["p95_ms"] <= ceiling
        if not ok:
            failures.append(row["op"])
        print(f"{row['op']:<20} p50={row['p50_ms']:>8} "
              f"p95={row['p95_ms']:>8} p99={row['p99_ms']:>8} "
              f"gate_p95<={ceiling:>6} {'OK' if ok else 'VIOLATED'}")
    store.close()
    if failures:
        print(f"RESULT: FAIL ({', '.join(failures)} exceeded p95 gate)")
        return 2
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

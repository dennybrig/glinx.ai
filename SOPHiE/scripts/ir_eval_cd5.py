"""CD5-006 lexical retrieval evaluation: measured, split, A/B.

Scores the CD5 labeled set (_IR_QUERIES_CD5.json) with P@5, R@5,
MRR@10 and nDCG@5 at DOCUMENT level, reports negative-query false
positives and identifier-safety behaviour, and A/B-compares the raw
FTS baseline (GLINX_LEX_EXPAND=0) against the controlled bilingual
lexicon expansion. Expansion is dictionary lookup — the report labels
it as such; it is not semantic retrieval.

Usage:  python3 scripts/ir_eval_cd5.py <fabric.db> [--enterprise SYN-MR]
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sophie.query.api import QueryAPI           # noqa: E402
from sophie.storage.db import Store              # noqa: E402

LABELS = ROOT / "synthetic" / "documents" / "_IR_QUERIES_CD5.json"


def doc_ranking(hits) -> list[str]:
    out, seen = [], set()
    for h in hits:
        dk = h.get("doc_key")
        if dk and dk not in seen:
            seen.add(dk)
            out.append(dk)
    return out


def metrics(ranked: list[str], relevant: set[str]) -> dict:
    rel_at = [i for i, d in enumerate(ranked, start=1) if d in relevant]
    p5 = len([i for i in rel_at if i <= 5]) / 5.0
    r5 = (len([i for i in rel_at if i <= 5]) / len(relevant)
          if relevant else 0.0)
    mrr = (1.0 / rel_at[0]) if rel_at and rel_at[0] <= 10 else 0.0
    dcg = sum(1.0 / math.log2(i + 1) for i in rel_at[:5])
    idcg = sum(1.0 / math.log2(i + 1)
               for i in range(1, min(len(relevant), 5) + 1))
    ndcg5 = dcg / idcg if idcg else 0.0
    return {"p_at_5": p5, "recall_at_5": r5, "mrr": mrr,
            "ndcg_at_5": ndcg5}


def aggregate(rows) -> dict:
    keys = ("p_at_5", "recall_at_5", "mrr", "ndcg_at_5")
    agg = {k: statistics.fmean(r[k] for r in rows) for k in keys}
    agg["n"] = len(rows)
    return agg


def run(api: QueryAPI, queries, latency: bool = False):
    rows = []
    lats = []
    for q in queries:
        t0 = time.perf_counter()
        env = api.search_documents(q["query"], limit=10)
        lats.append((time.perf_counter() - t0) * 1000)
        hits = (env.get("data") or {}).get("results") or []
        m = metrics(doc_ranking(hits), set(q["relevant"]))
        m["id"] = q["id"]
        m["locale"] = q["locale"]
        rows.append(m)
    return rows, lats


def main(argv):
    db = Path(argv[0])
    ent = "SYN-MR"
    if "--enterprise" in argv:
        ent = argv[argv.index("--enterprise") + 1]
    spec = json.loads(LABELS.read_text())
    out = {"labels": str(LABELS.name),
           "note": ("document-level metrics; expansion is a controlled "
                    "bilingual DICTIONARY (versioned, disclosed), not "
                    "semantic embeddings"),
           "runs": {}}
    for mode in ("baseline_raw", "expanded"):
        os.environ["GLINX_LEX_EXPAND"] = "0" if mode == (
            "baseline_raw") else "1"
        store = Store(db)
        api = QueryAPI(store, ent)
        runres = {}
        allrows = []
        for split in ("train", "dev", "heldout"):
            rows, lats = run(api, spec[split])
            agg = aggregate(rows)
            agg["median_latency_ms"] = round(
                statistics.median(lats), 2)
            runres[split] = agg
            if split == "heldout":
                allrows = rows
        # negatives: any passage returned is a false positive
        fp = []
        for n in spec["negatives"]:
            env = api.search_documents(n["query"], limit=10)
            hits = (env.get("data") or {}).get("results") or []
            if hits:
                fp.append({"id": n["id"],
                           "top": hits[0].get("doc_key")})
        idsafe = []
        for x in spec["identifier_safety"]:
            env = api.search_documents(x["query"], limit=10)
            hits = (env.get("data") or {}).get("results") or []
            idsafe.append({"id": x["id"],
                           "returned": len(hits),
                           "ok": (len(hits) == 0)
                           == x["expect_no_results"]})
        runres["negatives_false_positives"] = fp
        runres["identifier_safety"] = idsafe
        runres["heldout_detail"] = allrows
        out["runs"][mode] = runres
    print(json.dumps(out, indent=1))
    b = out["runs"]["baseline_raw"]["heldout"]
    e = out["runs"]["expanded"]["heldout"]
    print(f"\nheldout baseline: P@5={b['p_at_5']:.3f} "
          f"R@5={b['recall_at_5']:.3f} MRR={b['mrr']:.3f} "
          f"nDCG@5={b['ndcg_at_5']:.3f}")
    print(f"heldout expanded: P@5={e['p_at_5']:.3f} "
          f"R@5={e['recall_at_5']:.3f} MRR={e['mrr']:.3f} "
          f"nDCG@5={e['ndcg_at_5']:.3f}")
    ok = all(s["ok"] for m in out["runs"].values()
             for s in m["identifier_safety"])
    print(f"identifier safety: {'OK' if ok else 'VIOLATION'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

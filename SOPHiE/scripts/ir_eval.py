"""CD3-010 IR evaluation framework (deterministic, document-level).

Scores retrieval against the HAND-LABELED relevance set in
synthetic/documents/_IR_QUERIES.json (labels predate any run; never
derived from retrieval output). Reports recall@5, MRR and MAP@10 per
modality configuration and enforces the declared gates.

Usage:  python3 scripts/ir_eval.py <fabric.db> [--embed]
        [--enterprise SYN-MR] [--provider hash-stub]

--embed embeds current passages with the (non-semantic, structural)
stub provider first, so the hybrid run exercises the real fusion path.
Cross-language queries are report-only: no model is authorized, so
lexical retrieval honestly cannot be expected to cross EN/ES — the
script reports them separately and never gates on them.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sophie.query.api import QueryAPI           # noqa: E402
from sophie.storage.db import Store              # noqa: E402

LABELS = ROOT / "synthetic" / "documents" / "_IR_QUERIES.json"


def doc_ranking(hits) -> list[str]:
    """Passage hits -> document ranking (first appearance wins)."""
    out, seen = [], set()
    for h in hits:
        dk = h.get("doc_key")
        if dk and dk not in seen:
            seen.add(dk)
            out.append(dk)
    return out


def metrics(ranked: list[str], relevant: set[str], k: int = 5) -> dict:
    recall = (len([d for d in ranked[:k] if d in relevant])
              / len(relevant)) if relevant else 0.0
    rr = 0.0
    for i, d in enumerate(ranked[:10], start=1):
        if d in relevant:
            rr = 1.0 / i
            break
    ap, tp = 0.0, 0
    for i, d in enumerate(ranked[:10], start=1):
        if d in relevant:
            tp += 1
            ap += tp / i
    map10 = ap / min(len(relevant), 10) if relevant else 0.0
    return {"recall_at_5": recall, "mrr": rr, "map_at_10": map10}


def run_queries(api: QueryAPI, queries, mode: str, provider: str) -> dict:
    agg = {"recall_at_5": [], "mrr": [], "map_at_10": []}
    per = {}
    for q in queries:
        if mode == "lexical":
            env = api.search_documents(q["query"], limit=20)
        else:
            env = api.search_hybrid(q["query"], limit=20,
                                    provider=provider)
        hits = (env.get("data") or {}).get("results") or []
        m = metrics(doc_ranking(hits), set(q["relevant"]))
        per[q["id"]] = m
        for key in agg:
            agg[key].append(m[key])
    mean = {key: (sum(v) / len(v) if v else 0.0)
            for key, v in agg.items()}
    return {"mean": mean, "per_query": per}


def main(argv):
    db = Path(argv[0])
    rest = argv[1:]
    ent = "SYN-MR"
    provider = "hash-stub"
    do_embed = "--embed" in rest
    if "--enterprise" in rest:
        ent = rest[rest.index("--enterprise") + 1]
    if "--provider" in rest:
        provider = rest[rest.index("--provider") + 1]
    spec = json.loads(LABELS.read_text())
    queries = spec["queries"]
    gated = [q for q in queries if not q.get("cross_language")]
    xlang = [q for q in queries if q.get("cross_language")]

    store = Store(db)
    try:
        api = QueryAPI(store, ent)
        runs = {"lexical": run_queries(api, gated, "lexical", provider)}
        if do_embed:
            from sophie.documents.embeddings import (EmbeddingError,
                                                     embed_passages)
            try:
                st = embed_passages(store, ent, provider)
                print(f"embed[{provider}]: {st['embedded']} passage(s), "
                      f"semantic={st.get('semantic', False)} "
                      "(structural stub - NOT semantic intelligence)")
                runs["hybrid"] = run_queries(api, gated, "hybrid",
                                             provider)
            except EmbeddingError as e:
                print(f"hybrid run skipped: {e}")
        for q in xlang:
            env = api.search_documents(q["query"], limit=20)
            m = metrics(doc_ranking(
                (env.get("data") or {}).get("results") or []),
                set(q["relevant"]))
            print(f"report-only cross-language {q['id']}: "
                  f"recall@5={m['recall_at_5']:.2f} "
                  f"mrr={m['mrr']:.2f} "
                  "(NOT gated: no authorized model; lexical cannot "
                  "cross EN/ES by design)")
    finally:
        store.close()

    ok = True
    for name, res in runs.items():
        mn = res["mean"]
        g = spec["gates"].get(name, {})
        line = (f"{name:8s}: recall@5={mn['recall_at_5']:.3f} "
                f"mrr={mn['mrr']:.3f} "
                f"map@10={mn['map_at_10']:.3f} "
                f"(gated queries: {len(gated)})")
        if g:
            passed = (mn["mrr"] >= g.get("mrr_min", 0)
                      and mn["recall_at_5"] >= g.get("recall_at_5_min", 0))
            ok = ok and passed
            line += (f" gate mrr>={g.get('mrr_min')} "
                     f"recall@5>={g.get('recall_at_5_min')} "
                     f"-> {'PASS' if passed else 'FAIL'}")
        print(line)
        for qid, m in res["per_query"].items():
            print(f"    {qid}: recall@5={m['recall_at_5']:.2f} "
                  f"mrr={m['mrr']:.2f} map@10={m['map_at_10']:.2f}")
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    if not sys.argv[1:]:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))

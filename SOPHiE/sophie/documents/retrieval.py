"""Model-independent hybrid retrieval (CD3-010).

Fuses independent result rankings with Reciprocal Rank Fusion (RRF):

    score(d) = sum over modalities of  1 / (k + rank_d)

RRF needs no score calibration between modalities, so a lexical rank
and a dense rank from ANY provider — now or after a future model is
authorized — combine without touching each other's scales. Fusion is
purely structural: it can never invent a passage that appeared in no
modality's ranking, and every fused row keeps its per-modality ranks
so a human can see WHY it surfaced.

With one modality (today's honest default: lexical only, no authorized
model) fusion is identity — and the envelope says so explicitly.
"""
from __future__ import annotations

RRF_K = 60


def rrf_fuse(rankings: dict[str, list[int]], k: int = RRF_K,
             limit: int | None = None) -> list[dict]:
    """Fuse {modality: [ids in rank order]} into one deterministic list.

    Returns [{id, rrf_score, ranks: {modality: rank}}] sorted by
    (score desc, id asc) — no ties by luck: ties break on id, always.
    Empty modality lists are recorded, contribute nothing, and are
    visible in the output's per-modality info."""
    if k < 1:
        raise ValueError("RRF k must be >= 1")
    scores: dict[int, float] = {}
    ranks: dict[int, dict[str, int]] = {}
    for modality, ids in rankings.items():
        seen = set()
        for rank, pid in enumerate(ids, start=1):
            if pid in seen:      # a modality listing twice is a bug;
                continue         # first occurrence wins, not silent dup
            seen.add(pid)
            scores[pid] = scores.get(pid, 0.0) + 1.0 / (k + rank)
            ranks.setdefault(pid, {})[modality] = rank
    fused = [{"id": pid,
              "rrf_score": round(s, 12),
              "ranks": ranks[pid]}
             for pid, s in scores.items()]
    fused.sort(key=lambda r: (-r["rrf_score"], r["id"]))
    return fused[:limit] if limit else fused


def modality_summary(rankings: dict[str, list[int]]) -> dict:
    return {m: {"returned": len(v)} for m, v in rankings.items()}

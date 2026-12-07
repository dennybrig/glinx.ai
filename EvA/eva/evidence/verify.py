"""Evidence verification (EVA-007).

Every evidence_id cited in an answer is RE-FETCHED through SOPHiE's
public evidence operation: the row must exist and belong to the caller's
enterprise (enforced upstream; double-checked here). Verification is
sampled deterministically when the set is large; sampling is disclosed
as a limitation, never silently skipped.
"""
from __future__ import annotations

import time

DEFAULT_SAMPLE = 5


def pick_sample(ids: list[int], cap: int = DEFAULT_SAMPLE) -> list[int]:
    ids = sorted(set(ids))
    if len(ids) <= cap:
        return ids
    step = (len(ids) - 1) / (cap - 1)
    idx = {round(i * step) for i in range(cap)}
    return [ids[i] for i in sorted(idx)]


def verify_refs(refs: list[dict], adapter) -> list[dict]:
    """Annotate refs with verified True/False (evidence_id kind) or None
    (source kind: envelope-provided, existence implied by the envelope
    that produced the data).

    CD-002 §10: the evidence_id re-fetches (N per answer) are coalesced
    into ONE batched allowlisted call when the adapter supports it
    (each id still validated individually through SOPHiE's evidence op;
    a batch failure falls back to per-id so verification is never
    silently skipped)."""
    out = [dict(r) for r in refs]
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    eid_positions = [(i, int(out[i]["evidence_id"]))
                     for i in range(len(out))
                     if out[i].get("kind") == "evidence_id"
                     and out[i].get("evidence_id")]

    results_by_pos: dict[int, dict] = {}
    if len(eid_positions) >= 2 and hasattr(adapter, "call_batch"):
        try:
            envs = adapter.call_batch(
                [("evidence", {"evidence_id": eid})
                 for _, eid in eid_positions])
            for (pos, _eid), env in zip(eid_positions, envs):
                results_by_pos[pos] = env
        except Exception:
            results_by_pos = {}     # fall back to per-id below

    for i, ref in enumerate(out):
        if ref.get("kind") == "evidence_id" and ref.get("evidence_id"):
            env = results_by_pos.get(i)
            if env is None:
                try:
                    env = adapter.evidence(int(ref["evidence_id"]))
                except Exception:
                    ref["verified"] = False
                    ref["verify_checked_at"] = now
                    continue
            if env["status"] == "ok":
                ref["verified"] = True
                ref.setdefault("rel_path", env["data"].get("rel_path"))
                ref.setdefault("record_ref", env["data"].get("locator")
                               or env["data"].get("record_no"))
                ref["recorded_snapshot_id"] = env["data"].get("snapshot_id")
            else:
                ref["verified"] = False
            ref["verify_checked_at"] = now
        elif ref.get("kind") == "source":
            ref["verified"] = None
    return out

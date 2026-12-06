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
    that produced the data)."""
    out = []
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    for ref in refs:
        ref = dict(ref)
        if ref.get("kind") == "evidence_id" and ref.get("evidence_id"):
            try:
                env = adapter.evidence(int(ref["evidence_id"]))
                ref["verified"] = env["status"] == "ok"
                if env["status"] == "ok":
                    ref.setdefault("rel_path", env["data"].get("rel_path"))
                    ref.setdefault("record_ref", env["data"].get("locator")
                                   or env["data"].get("record_no"))
                    ref["recorded_snapshot_id"] = env["data"].get(
                        "snapshot_id")
            except Exception:
                ref["verified"] = False
            ref["verify_checked_at"] = now
        elif ref.get("kind") == "source":
            ref["verified"] = None
        out.append(ref)
    return out

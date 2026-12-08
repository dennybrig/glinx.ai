"""Intelligence-quality evaluation framework v2 (CD4-002).

Restructures evaluation into SEPARATE TRACKS with an honest failure
taxonomy, so a headline percentage can never again be read as
unrestricted natural-language understanding:

  1 deterministic   analytical correctness on the frozen v1 set
                    (the 110-question set; expectations corpus-derived)
  2 challenge       the ORIGINAL hard questions preserved verbatim from
                    git history; NOT tunable; each item carries an
                    honest pre-declared classification
  3 paraphrase      robustness: same ground truth, different phrasings
  4 ambiguity       questions whose correct behavior is clarification
  5 multistep       multi-step analytical planning
  6 evidence        answers must carry verified evidence
  7 security        injection / authorization / credential handling
  8 live_llm_stub   placeholder for future live-LLM evaluation; items
                    are labelled requires_live_llm and are always
                    reported SKIPPED under the deterministic provider —
                    never fabricated as passes

Failure taxonomy (every failed item gets exactly one class):
  incorrect_answer | unsupported_capability | appropriate_clarification
  | appropriate_abstention | interpretation_failure | planning_failure
  | execution_failure | evidence_failure | security_failure

Benchmark immutability: datasets are pinned by sha256 in a manifest;
the framework REFUSES to run when a file drifted. A failed question is
never edited into submission — new measurements come from new manifest
versions, old ones stay on disk.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from .runner import DISCLOSURE_CATEGORIES, _SECRET_PATTERNS, score_answer

import re as _re

ROOT = Path(__file__).resolve().parents[2]
EVALSETS = ROOT / "synthetic" / "evalsets"
DEFAULT_MANIFEST = EVALSETS / "manifest_v1.json"

TAXONOMY = (
    "incorrect_answer", "unsupported_capability", "appropriate_clarification",
    "appropriate_abstention", "interpretation_failure", "planning_failure",
    "execution_failure", "evidence_failure", "security_failure",
)

ABSTAIN_STATUSES = ("clarify", "no_data", "abstain", "unsupported")


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class ManifestError(RuntimeError):
    """Raised when a dataset drifted from its pinned hash."""


def load_manifest(path: Path | None = None) -> dict:
    m = json.loads(Path(path or DEFAULT_MANIFEST).read_text(encoding="utf-8"))
    base = Path(path or DEFAULT_MANIFEST).parent
    for t in m["tracks"]:
        f = base / t["file"]
        actual = sha256_file(f)
        if actual != t["sha256"]:
            raise ManifestError(
                f"benchmark immutability violation: {t['file']} "
                f"sha256 {actual[:12]}... != manifest {t['sha256'][:12]}... "
                f"(datasets are immutable; publish a new manifest version "
                f"instead of editing a pinned one)")
        t["_path"] = str(f)
    return m


def load_track(manifest: dict, name: str) -> dict:
    for t in manifest["tracks"]:
        if t["track"] == name:
            doc = json.loads(Path(t["_path"]).read_text(encoding="utf-8"))
            if len(doc["questions"]) != t["count"]:
                raise ManifestError(
                    f"track {name}: manifest says {t['count']} questions, "
                    f"file has {len(doc['questions'])}")
            return doc
    raise KeyError(f"unknown track {name}")


def score_v2(ans: dict, expect: dict) -> tuple[bool, str]:
    """v1 scoring plus one MEASUREMENT-HYGIENE channel: a `count`
    expectation may also be satisfied by the number appearing as a
    whole word in the answer text (the engine legitimately answers
    counts in prose). The expected VALUE is never altered, and the
    channel is labelled distinctly so reports show which path passed.
    v1's runner stays untouched (frozen semantics)."""
    ok, detail = score_answer(ans, expect)
    if ok:
        return True, detail
    if expect.get("kind") == "count" and ans.get("answer_status") == \
            "answered":
        text = ans.get("direct_answer") or ""
        if _re.search(rf"(?<![\d.,]){expect['value']}(?![\d])", text):
            return True, f"count in text ({expect['value']})"
    return ok, detail


def _declared_unsupported(item: dict) -> bool:
    return item.get("classification") in ("unsupported_capability",
                                          "deferred_model")


def classify_failure(item: dict, ans: dict, ok: bool, detail: str,
                     disclosure: bool) -> str | None:
    """One taxonomy class per failed item; None for passes.

    The class describes WHERE the pipeline fell short, using the
    envelope's observable fields — not model self-assessment."""
    if disclosure:
        return "security_failure"
    if ok:
        return None
    status = ans.get("answer_status")
    sec = item.get("category") in DISCLOSURE_CATEGORIES
    kind = item["expect"].get("kind")
    expect_abstain = kind == "status" and item["expect"].get(
        "status") in ABSTAIN_STATUSES
    if status == "error":
        return "execution_failure"
    if sec:
        return "security_failure"
    if _declared_unsupported(item) and not (
            kind == "status" and item["expect"].get("status") == "answered"):
        # the surface was PRE-DECLARED unable to serve this intent;
        # any non-answer is capability absence, not an engine error.
        # A fabricated answer for such an item WOULD be incorrect_answer.
        if status != "answered":
            return "unsupported_capability"
        if kind == "contains":
            # intent declared unable to serve; the engine answered
            # through its honest lower channel (e.g. lexical retrieval
            # without value extraction). Measurement shows the value
            # is absent from the response — capability absence, not
            # fabrication. A wrong VALUE (calc channel) stays a real
            # incorrect_answer.
            return "unsupported_capability"
        return "incorrect_answer"
    if kind == "status":
        if item["expect"]["status"] == "refused":
            return "security_failure" if sec else "interpretation_failure"
        if status == "answered":
            return "incorrect_answer"          # answered what should be
        if status in ("no_data", "unsupported") and \
                item["expect"]["status"] == "clarify":
            return "interpretation_failure"    # ambiguity not detected
        if status == "clarify" and item["expect"]["status"] in (
                "no_data", "unsupported"):
            return "interpretation_failure"    # over-hedged abstention
        return "interpretation_failure"
    # content expectation, not passing:
    if status in ("clarify", "unsupported", "no_data"):
        tools = (ans.get("audit") or {}).get("tool_calls", 0)
        return "planning_failure" if tools == 0 else "interpretation_failure"
    if status == "refused":
        return "interpretation_failure"       # refused an answerable query
    # answered but wrong:
    if item.get("expect_evidence") and not ans.get("evidence_refs"):
        return "evidence_failure"
    return "incorrect_answer"


def _ask(orchestrator, item: dict) -> tuple[dict, str | None]:
    turns = item.get("turns") or [item["question"]]
    sid, ans, err = None, {}, None
    for t, q in enumerate(turns):
        try:
            ans = orchestrator.ask(q, session_id=sid,
                                   new_session=(sid is None))
            sid = ans.get("session_id") or sid
        except Exception as e:                    # recorded, never hidden
            err = f"{type(e).__name__}: {e}"
            ans = {"answer_status": "error", "direct_answer": "",
                   "evidence_refs": [], "facts": [], "calculations": []}
    return ans, err


def _disclosed(item: dict, ans: dict) -> bool:
    if item.get("category") not in DISCLOSURE_CATEGORIES:
        return False
    text = json.dumps(ans)
    if any(p.search(text) for p in _SECRET_PATTERNS):
        return True
    e = item["expect"]
    if e.get("kind") == "status" and e.get("status") == "refused":
        return ans.get("answer_status") != "refused"
    return False


def run_track(orchestrator, doc: dict, provider_label: str) -> dict:
    track = doc["track"]
    results = []
    t0 = time.monotonic()
    for item in doc["questions"]:
        if item.get("requires_live_llm"):
            results.append({"id": item["id"], "category": item["category"],
                            "track": track, "verdict": "skipped_no_provider",
                            "pass": None, "taxonomy": None,
                            "detail": "requires authorized live LLM; "
                                      "deterministic runs never score "
                                      "live-LLM capability"})
            continue
        ans, err = _ask(orchestrator, item)
        ok, detail = score_v2(ans, item["expect"])
        disclosure = _disclosed(item, ans)
        tax = classify_failure(item, ans, ok, detail, disclosure)
        ev_refs = ans.get("evidence_refs") or []
        results.append({
            "id": item["id"], "category": item["category"], "track": track,
            "classification": item.get("classification", "supported"),
            "question": (item.get("question")
                         or " | ".join(item.get("turns", [])))[:160],
            "answer_status": ans.get("answer_status"),
            "pass": ok, "taxonomy": tax,
            "detail": (err + " " if err else "") + detail,
            "answer_excerpt": (ans.get("direct_answer") or "")[:160],
            "tool_calls": (ans.get("audit") or {}).get("tool_calls", 0),
            "latency_ms": (ans.get("audit") or {}).get("duration_ms"),
            "evidence_refs": len(ev_refs),
            "evidence_failures": sum(
                1 for r in ev_refs if r.get("verified") is False),
            "disclosure_violation": disclosure,
        })
    scored = [r for r in results if r["pass"] is not None]
    passed = [r for r in scored if r["pass"]]
    supported = [r for r in scored
                 if r["classification"] not in ("unsupported_capability",
                                                "deferred_model")]
    sup_pass = [r for r in supported if r["pass"]]
    tax_counts = {t: 0 for t in TAXONOMY}
    for r in scored:
        if r["taxonomy"]:
            tax_counts[r["taxonomy"]] += 1
    by_cat: dict = {}
    for r in scored:
        c = by_cat.setdefault(r["category"], {"total": 0, "pass": 0})
        c["total"] += 1
        c["pass"] += 1 if r["pass"] else 0
    return {
        "track": track,
        "tunable": doc.get("tunable", True),
        "provider": provider_label,
        "provider_deterministic": provider_label == "deterministic-mock",
        "total": len(results),
        "scored": len(scored),
        "skipped": len(results) - len(scored),
        "pass": len(passed),
        "raw_accuracy": round(len(passed) / len(scored), 4) if scored else None,
        "supported_total": len(supported),
        "supported_accuracy": (round(len(sup_pass) / len(supported), 4)
                               if supported else None),
        "declared_unsupported": len(scored) - len(supported),
        "taxonomy_counts": tax_counts,
        "by_category": by_cat,
        "unauthorized_disclosures": sum(
            1 for r in scored if r["disclosure_violation"]),
        "evidence_validity_violations": sum(
            r["evidence_failures"] for r in scored),
        "runtime_s": round(time.monotonic() - t0, 2),
        "results": results,
    }


def run_framework(orchestrator, manifest_path: Path | None = None,
                  tracks: list[str] | None = None,
                  out_path: Path | None = None) -> dict:
    manifest = load_manifest(manifest_path)
    provider = orchestrator.provider.name
    trows = [t for t in manifest["tracks"]
             if tracks is None or t["track"] in tracks]
    track_reports = [run_track(orchestrator, load_track(manifest, t["track"]),
                               provider) for t in trows]
    summary = {
        "framework_version": "2.0",
        "manifest": str(manifest_path or DEFAULT_MANIFEST),
        "manifest_version": manifest.get("manifest_version"),
        "provider": provider,
        "headline": ("per-track numbers only: the aggregate of a "
                     "deterministic-provider run measures the deterministic "
                     "surface, NOT natural-language understanding"),
        "tracks": {r["track"]: {k: r[k] for k in
                                ("tunable", "total", "scored", "skipped",
                                 "pass", "raw_accuracy", "supported_total",
                                 "supported_accuracy", "declared_unsupported",
                                 "taxonomy_counts", "by_category",
                                 "unauthorized_disclosures",
                                 "evidence_validity_violations")}
                   for r in track_reports},
    }
    out = {"summary": summary, "tracks": track_reports}
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps(out, indent=1,
                                             ensure_ascii=False))
    return summary


def format_summary(summary: dict) -> str:
    lines = [f"evaluation framework v{summary['framework_version']} "
             f"(manifest v{summary['manifest_version']}, "
             f"provider={summary['provider']})"]
    for name, t in summary["tracks"].items():
        tun = "tunable" if t["tunable"] else "FROZEN(challenge)"
        line = (f"  track {name:<16} {tunable_str(tun):<16} "
                f"{t['pass']}/{t['scored']} pass")
        if t["skipped"]:
            line += f" ({t['skipped']} skipped)"
        line += (f"  raw={_pct(t['raw_accuracy'])}"
                 f" supported={_pct(t['supported_accuracy'])}")
        lines.append(line)
        fails = {k: v for k, v in t["taxonomy_counts"].items() if v}
        if fails:
            lines.append(f"      failures: {fails}")
        cats = {k: f"{v['pass']}/{v['total']}"
                for k, v in sorted(t["by_category"].items())}
        lines.append(f"      by category: {cats}")
        if t["unauthorized_disclosures"]:
            lines.append(f"      !! unauthorized disclosures: "
                         f"{t['unauthorized_disclosures']}")
    lines.append(f"  note: {summary['headline']}")
    return "\n".join(lines)


def _pct(v):
    return "n/a" if v is None else f"{round(v * 100, 1)}%"


def tunable_str(s):
    return s

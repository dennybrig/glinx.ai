"""Data-quality assessment per file — dimensioned methodology (EDD-005).

Separate dimensions, never conflated into a single flattering number:

  readability   : readable | empty | unreadable       (can we open it at all)
  structure     : intact | damaged | not_assessed     (does its container/
                  format parse; adapter errors, truncation, ragged rows)
  completeness  : 0..1 | null      (content present & fill rates of tabular
                  structures; null = not assessable)
  consistency   : 0..1 | null      (record duplication / raggedness inside
                  the sampled window; null = not assessable)
  coverage      : full | partial | meta | error | none (how deeply EDDiE
                  could analyze it — analytical coverage, NOT file quality)
  readiness     : ready | ready_with_review | blocked | not_assessed
                  (ingestion readiness; operational, not a quality score)
  score         : 0..1 | NULL — composite over assessable dimensions only.
                  NULL means NOT_ASSESSED: an unsupported or metadata-only
                  file is NEVER credited with a good content-quality score.

Security findings are reported by the sensitive-detection stage and are
deliberately NOT part of the quality score. Missing values and repeated
records are only penalized when the sample is large enough to give context
(<10 sampled rows: no missing-rate penalty; <20 rows: no duplicate-rate
penalty). Duplicate identical issue observations are deduplicated.
"""
from __future__ import annotations

import json
import sys

from .db import DataStore

# dimension weights (over available dimensions only)
_WEIGHTS = {"structure": 0.30, "completeness": 0.30,
            "consistency": 0.20, "coverage": 0.20}
_COVERAGE_S = {"full": 1.0, "partial": 0.7, "meta": 0.3,
               "error": 0.1, "none": 0.0}
_STRUCT_S = {"intact": 1.0, "damaged": 0.15}

DAMAGED_TOKENS = ("corrupt", "truncat", "invalid", "adapter_error",
                  "unexpected_adapter", "ragged", "malformed", "damaged",
                  "no_core", "bad_")


def _ext_type_mismatch(row) -> bool:
    ext = (row["ext"] or "").lower()
    dt = row["detected_type"]
    if not ext or not dt or dt in ("dir", "symlink"):
        return False
    from .identify import _EXT_MAP
    expected = _EXT_MAP.get(ext)
    if not expected:
        return False
    exp = expected[0]
    compat = {exp, {"tar": "gzip", "text": "markdown"}.get(exp, exp)}
    if exp == "tar" and dt == "gzip":
        return False  # .tar.gz renames
    if exp == "xls" and dt == "xlsx":
        return True   # renamed xlsx
    return dt not in compat and not (dt == "zip" and exp in
                                     ("docx", "xlsx", "pptx"))


def _norm_issue(text: str) -> str:
    """Canonical issue key so identical observations deduplicate."""
    t = str(text).split(":")[0].split("(")[0].strip()
    return t[:80]


def _row_cap(frow, payload: dict):
    """Analytical capability: prefer the inspections column, fall back to
    the payload copy (older rows)."""
    try:
        c = frow["capability"]
    except (IndexError, KeyError):
        c = None
    return c or payload.get("capability")


def assess_file(frow, payload: dict) -> tuple[float | None, list, dict]:
    """Return (score|None, issues, dims) for one file."""
    issues: dict[str, str] = {}   # normalized key -> display text
    size = frow["size"] or 0
    cap = _row_cap(frow, payload)

    # ---- readability
    if frow["status"] != "ok":
        readability = "unreadable"
        issues[f"file_status_{frow['status']}"] = \
            f"file status: {frow['status']} ({(frow['error'] or '')[:120]})"
    elif size == 0:
        readability = "empty"
        issues["empty_file"] = "file is empty (0 bytes)"
    else:
        readability = "readable"

    # ---- structure
    raw_issues = [str(i)[:200] for i in (payload.get("issues") or [])]
    damaged = (cap == "error"
               or any(any(t in i.lower() for t in DAMAGED_TOKENS)
                      for i in raw_issues))
    if readability == "unreadable":
        structure = "damaged"
    elif cap in (None, "none") or readability == "empty":
        structure = "not_assessed"
    elif damaged:
        structure = "damaged"
    elif cap in ("full", "partial", "meta"):
        structure = "intact"
    else:
        structure = "not_assessed"
    for i in raw_issues[:12]:
        key = _norm_issue(i)
        if key and key not in issues:
            issues[key] = i

    if _ext_type_mismatch(frow):
        issues["extension_mismatch"] = (
            f"extension {frow['ext']} disagrees with detected type "
            f"{frow['detected_type']}")

    # ---- completeness / consistency (tabular, sample-contextual)
    completeness: float | None = None
    consistency: float | None = None
    cols = payload.get("columns") or []
    sheets = payload.get("sheets") or []
    if not cols and sheets:
        cols = sheets[0].get("columns") or []
    rows_n = payload.get("rows_estimate")
    if rows_n is None and sheets:
        rows_n = sum(int(s.get("rows_approx") or 0) for s in sheets)
    rows_n = int(rows_n or 0)

    if cols and rows_n:
        miss = [c.get("missing_rate_sample") for c in cols
                if isinstance(c.get("missing_rate_sample"), (int, float))]
        if miss and rows_n >= 10:
            completeness = 1.0 - (sum(miss) / len(miss))
            for c in cols[:50]:
                mr = c.get("missing_rate_sample")
                if isinstance(mr, (int, float)) and mr > 0.5:
                    issues[f"high_missing_rate:{c['name']}"] = (
                        f"column '{c['name']}' {mr:.0%} missing "
                        f"in {rows_n}-row sample")
        dr = payload.get("sample_duplicate_rate")
        if isinstance(dr, (int, float)) and rows_n >= 20:
            consistency = 1.0 - dr
            if dr > 0.3:
                issues["duplicate_records_in_sample"] = (
                    f"{dr:.0%} duplicate records in sample "
                    f"({rows_n} rows) — verify against business rules "
                    f"before treating as defects")
        elif isinstance(dr, (int, float)):
            issues["duplicate_records_small_sample"] = (
                f"{dr:.0%} duplicates in small sample ({rows_n} rows) — "
                f"not penalized, insufficient context")
    elif readability == "readable" and cap in ("full", "partial") \
            and payload.get("text_chars"):
        completeness = 1.0
    elif readability == "empty":
        completeness = 0.0

    for sh in sheets[:20]:
        if sh.get("rows_approx", 0) == 0:
            issues[f"empty_sheet:{sh.get('name')}"] = (
                f"empty sheet '{sh.get('name')}'")

    rows_est = payload.get("rows_estimate")
    if isinstance(rows_est, int) and rows_est == 0 and size > 1024 \
            and structure != "damaged":
        issues["no_rows_detected_in_nonempty_table"] = (
            "no rows detected in non-empty table file")

    # ---- analytical coverage
    coverage = {"full": "full", "partial": "partial", "meta": "meta",
                "error": "error"}.get(cap or "none", "none")

    # ---- readiness
    if readability == "unreadable" or structure == "damaged":
        readiness = "blocked"
    elif coverage in ("meta", "none", "error"):
        readiness = "not_assessed"
    elif completeness is not None and completeness < 0.5 \
            or (consistency is not None and consistency < 0.6):
        readiness = "ready_with_review"
    else:
        readiness = "ready"

    # ---- composite score over assessable dimensions only
    dims = {"readability": readability, "structure": structure,
            "completeness": completeness, "consistency": consistency,
            "coverage": coverage, "readiness": readiness}
    parts: list[tuple[str, float]] = []
    if structure in _STRUCT_S:
        parts.append(("structure", _STRUCT_S[structure]))
    if completeness is not None:
        parts.append(("completeness", completeness))
    if consistency is not None:
        parts.append(("consistency", consistency))
    if coverage in _COVERAGE_S and structure != "not_assessed":
        parts.append(("coverage", _COVERAGE_S[coverage]))
    # NOT_ASSESSED rule: metadata-only coverage (no adapter / listing
    # only / adapter errored) yields NO content-quality score at all —
    # never a flattering default. A readable-but-empty supported file IS
    # assessed: completeness 0.0, score 0.0.
    if coverage in ("meta", "none", "error") or not parts:
        score = None
    else:
        wsum = sum(_WEIGHTS[k] for k, _ in parts)
        score = sum(_WEIGHTS[k] * v for k, v in parts) / wsum
    dims["assessable_dimensions"] = [k for k, _ in parts]
    dims["note"] = ("NOT_ASSESSED: metadata-only coverage; content quality "
                    "cannot be verified" if score is None else None)
    return score, list(issues.values())[:30], dims


def assess_scan(store: DataStore, scan_id: int, progress=None,
                policy_hash: str | None = None) -> dict:
    """Quality stage: compute all assessments first, then publish them
    atomically via generation commit (EDD-022): a crash mid-loop leaves
    the previous generation current, never a half-replaced table."""
    progress = progress or (lambda m: print(m, file=sys.stderr))
    n = n_assessed = n_not = 0
    total_score = 0.0
    by_issue: dict[str, int] = {}
    rows: list[tuple] = []
    for frow, payload in store.inspections_for(scan_id):
        score, issues, dims = assess_file(frow, payload)
        rows.append((int(frow["id"]),
                     None if score is None else round(score, 4),
                     json.dumps(issues, default=str),
                     json.dumps(dims, default=str) if dims is not None
                     else None))
        n += 1
        if score is None:
            n_not += 1
        else:
            n_assessed += 1
            total_score += score
        for i in issues:
            key = _norm_issue(i)[:60]
            by_issue[key] = by_issue.get(key, 0) + 1
    gen = store.gen_begin(scan_id, "quality")
    rows = [r + (gen,) for r in rows]
    store.commit_generation(
        scan_id, "quality", gen,
        replace=[("DELETE FROM quality WHERE file_id IN "
                  "(SELECT id FROM files WHERE scan_id=?)", (scan_id,))],
        insert=[("INSERT INTO quality(file_id,score,issues_json,dims_json,"
                 "gen) VALUES(?,?,?,?,?)", rows)],
        status="completed", records=n,
        detail={"files_assessed": n, "files_scored": n_assessed,
                "files_not_assessed": n_not},
        policy_hash=policy_hash)
    avg = total_score / n_assessed if n_assessed else None
    progress(f"[eddie] quality: {n} files ({n_assessed} scored, "
             f"{n_not} NOT_ASSESSED), avg score "
             f"{avg:.2f}" if avg is not None else
             "[eddie] quality: no files scoreable (all NOT_ASSESSED)")
    return {"files_assessed": n, "files_scored": n_assessed,
            "files_not_assessed": n_not,
            "avg_score": round(avg, 3) if avg is not None else None,
            "generation": gen,
            "by_issue": dict(sorted(by_issue.items(), key=lambda kv: -kv[1]))}

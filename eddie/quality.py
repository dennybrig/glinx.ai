"""Data quality assessment per file from scan + inspection evidence."""
from __future__ import annotations

import sys
from pathlib import Path

from .db import DataStore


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
    # aliases that are compatible
    compat = {exp, {"tar": "gzip", "text": "markdown"}.get(exp, exp)}
    if exp == "tar" and dt == "gzip":
        return False  # .tar.gz renames
    if exp == "xls" and dt == "xlsx":
        return True   # renamed xlsx
    return dt not in compat and not (dt == "zip" and exp in
                                     ("docx", "xlsx", "pptx"))


def assess_scan(store: DataStore, scan_id: int, progress=None) -> dict:
    progress = progress or (lambda m: print(m, file=sys.stderr))
    store.clear_derived  # no-op guard; cleared separately for entities
    n = 0
    by_issue: dict[str, int] = {}
    total_score = 0.0
    for frow, payload in store.inspections_for(scan_id):
        issues: list[str] = []
        if frow["status"] != "ok":
            issues.append(f"file_status_{frow['status']}")
        if payload.get("capability") == "error":
            issues.extend(payload.get("issues", [])[:5])
        else:
            issues.extend(str(i)[:200] for i in payload.get("issues", [])[:8])
        size = frow["size"] or 0
        if size == 0:
            issues.append("empty_file")
        if _ext_type_mismatch(frow):
            issues.append("extension_mismatch "
                          f"(ext={frow['ext']} detected={frow['detected_type']})")
        # tabular specifics
        cols = payload.get("columns") or []
        for c in cols[:50]:
            mr = c.get("missing_rate_sample")
            if isinstance(mr, (int, float)) and mr > 0.5:
                issues.append(f"high_missing_rate column '{c['name']}' "
                              f"{mr:.0%}")
        dr = payload.get("sample_duplicate_rate")
        if isinstance(dr, (int, float)) and dr > 0.3:
            issues.append(f"duplicate_records_in_sample {dr:.0%}")
        sheets = payload.get("sheets") or []
        for sh in sheets[:20]:
            if sh.get("rows_approx", 0) == 0:
                issues.append(f"empty_sheet '{sh.get('name')}'")
            for c in (sh.get("columns") or [])[:50]:
                mr = c.get("missing_rate_sample")
                if isinstance(mr, (int, float)) and mr > 0.5:
                    issues.append(
                        f"high_missing_rate sheet '{sh.get('name')}' "
                        f"column '{c['name']}' {mr:.0%}")
        rows_est = payload.get("rows_estimate")
        if isinstance(rows_est, int) and rows_est == 0 and size > 1024:
            issues.append("no_rows_detected_in_nonempty_table")
        # score: 1 - penalties, floor 0.05
        penalty = 0.0
        for i in issues:
            if "encrypted" in i or "corrupt" in i or "invalid" in i or \
               "error" in i or "mismatch" in i:
                penalty += 0.35
            elif "missing_rate" in i or "duplicate" in i or "ragged" in i:
                penalty += 0.15
            else:
                penalty += 0.05
        score = max(0.05, min(1.0, 1 - penalty))
        store.add_quality(int(frow["id"]), score, issues[:30])
        n += 1
        total_score += score
        for i in issues:
            key = i.split(" ")[0].split(":")[0][:60]
            by_issue[key] = by_issue.get(key, 0) + 1
    store.conn.commit()
    progress(f"[eddie] quality: assessed {n} files, avg score "
             f"{total_score / n if n else 0:.2f}")
    return {"files_assessed": n,
            "avg_score": round(total_score / n, 3) if n else None,
            "by_issue": dict(sorted(by_issue.items(), key=lambda kv: -kv[1]))}

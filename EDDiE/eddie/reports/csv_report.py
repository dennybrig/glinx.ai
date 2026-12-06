"""CSV report: one file per section (machine-friendly, flat tables)."""
from __future__ import annotations

import csv
from pathlib import Path


def _write(path: Path, rows: list[dict]) -> int:
    if not rows:
        path.write_text("no_items\n", encoding="utf-8")
        return 0
    fields: list[str] = []
    for r in rows:
        for k in r:
            if k not in fields:
                fields.append(k)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (str(v) if isinstance(v, (list, dict)) else v)
                        for k, v in r.items()})
    return len(rows)


def render(model: dict, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rep = model["report"]
    secs = rep["sections"]
    written = []

    def emit(name: str, rows: list[dict]):
        p = out_dir / f"{name}.csv"
        _write(p, rows)
        written.append(p)

    meta = {k: v for k, v in rep.items()
            if not isinstance(v, (dict, list))}
    meta.update(rep["scan"])
    meta.update(rep["summary"])
    emit("summary", [meta])
    emit("formats", secs["format_distribution"]["items"])
    emit("directories", secs["directories"]["items"])
    emit("largest_files", secs["largest_files"]["items"])
    emit("spreadsheets", [
        {k: v for k, v in s.items() if k != "columns"} | {
            "columns_n": len(s.get("columns") or [])}
        for s in secs["spreadsheets"]["items"]])
    emit("databases", [
        {k: v for k, v in s.items() if k != "tables"} | {
            "tables_n": len(s.get("tables") or [])}
        for s in secs["databases"]["items"]])
    emit("email_collections", secs["email_collections"]["items"])
    emit("categories", secs["business_categories"]["items"])
    emit("erp_related", secs["erp_related"]["items"])
    emit("duplicates", secs["duplicates"]["groups"] and [
        {**{k: v for k, v in g.items() if k != "paths"},
         "paths": " | ".join(g["paths"][:20])}
        for g in secs["duplicates"]["groups"]] or [])
    emit("worst_quality", [
        {**{k: v for k, v in w.items() if k != "issues"},
         "issues": " | ".join(map(str, w.get("issues", [])))}
        for w in secs["quality"]["worst_files"]])
    emit("sensitive_totals", [
        {"type": k, "count": v} for k, v in
        secs["sensitive_information"]["totals_by_type"].items()])
    emit("inaccessible", secs["inaccessible_files"]["items"])
    emit("unsupported", secs["unsupported_formats"]["items"])
    emit("relationships", [
        {**{k: v for k, v in r.items() if k != "detail"},
         "detail": str(r.get("detail"))[:300]}
        for r in secs["relationships"]["items"]])
    emit("ingestion_complexity", secs["ingestion_complexity"]["items"])
    emit("ingestion_priorities", secs["ingestion_priorities"]["items"])
    return written

"""Markdown report renderer (EDD-010)."""
from __future__ import annotations

from ..util import human_size


def _table(rows: list[dict], cols: list[str], max_rows: int = 40,
           show_total: int | None = None) -> str:
    total = show_total if show_total is not None else len(rows)
    rows = rows[:max_rows]
    if not rows:
        return "_No items._\n"
    cols = [c for c in cols if any(c in r for r in rows)]
    out = ["| " + " | ".join(cols) + " |",
           "|" + "|".join("---" for _ in cols) + "|"]
    for r in rows:
        vals = []
        for c in cols:
            v = r.get(c, "")
            s = str(v).replace("|", "\\|").replace("\n", " ")
            vals.append(s[:80])
        out.append("| " + " | ".join(vals) + " |")
    if total > len(rows):
        out.append(f"\n_showing {len(rows)} of {total}_")
    return "\n".join(out) + "\n"


def _status_note(block: dict, what="This section") -> str | None:
    st = block.get("stage_status") or block.get("items") is not None \
        and "COMPLETED"
    if block.get("stage_status") == "NOT_EXECUTED":
        return (f"_{what}: stage NOT EXECUTED — results unknown "
                "(absence here does not mean 'clean')._")
    if block.get("stage_status") == "failed":
        return f"_{what}: stage FAILED — {block.get('error','')}_"
    if block.get("stage_status") == "completed_partial":
        return f"_{what}: stage completed with partial results._"
    return None


def render(model: dict) -> str:
    rep = model["report"]
    s = rep["summary"]
    sc = rep["scan"]
    secs = rep["sections"]
    L: list[str] = []
    A = L.append
    A(f"# EDDiE Discovery Report — scan {sc['scan_id']}")
    A("")
    A(f"**{rep['product']} v{rep['product_version']}** — {rep['tagline']}  ")
    A(f"Powered by {rep['platform']}. Generated {rep['generated_at']}.")
    A("")
    prov = rep.get("provenance") or {}
    if prov:
        gens = prov.get("analytical_generations") or {}
        gens_txt = ", ".join(
            f"{k}={g if g is not None else 'NONE'}"
            for k, g in gens.items())
        stale_txt = ", ".join(prov.get("stale_stages") or []) or "none"
        A(f"_Inventory generation: scan {prov['inventory_scan_id']} · "
          f"analytical generations: {gens_txt or 'none committed'} · "
          f"stale stages: {stale_txt}_")
        A("")
    A("## Analytical pipeline stages")
    A("")
    A(_table(secs["stages"]["items"],
             ["stage", "stage_status", "records", "finished_at", "stale"]))
    if s.get("pipeline_partial"):
        A("> **Pipeline is PARTIAL** — some stages failed or never ran; "
          "affected sections are marked below.\n")
    A("## Executive summary")
    A("")
    A(f"- **Authorized source:** `{sc['source_root']}` (scan status: {sc['status']})")
    A(f"- **Discovery window:** {sc['started_at']} → {sc['finished_at'] or 'in progress'} "
      f"({sc['duration_seconds']}s)")
    rd = sc.get("latest_run_deltas") or {}
    A(f"- **Inventory (VERIFIED):** {s['files']} files "
      f"({s['unique_contents']} unique contents), {human_size(s['bytes'])} "
      f"in {s['directories']} directories, {s['symlinks']} symlink(s)")
    if rd.get("new") is not None:
        A(f"- **Latest run:** {rd.get('new', 0)} new, "
          f"{rd.get('changed', 0)} changed, "
          f"{rd.get('unchanged', 0)} unchanged, "
          f"{rd.get('gone', 0)} gone, {rd.get('errors', 0)} errors")
    A(f"- **Inspected:** {s['inspected']} of {s['files']} files; "
      f"{s['error_files']} unreadable/inaccessible")
    dup = secs["duplicates"]
    A(f"- **Exact duplicate groups (full SHA-256):** "
      f"{dup['groups_total']} ({human_size(dup['wasted_bytes'])} redundant); "
      f"{dup['probable_groups_partial_hash']} probable (partial hash only)")
    qsec = secs["quality"]
    qavg = qsec["avg_score"]
    A(f"- **Data quality:** avg {qavg if qavg is not None else 'n/a'} over "
      f"{qsec['files_scored']} scored files; "
      f"**{qsec['files_not_assessed']} NOT_ASSESSED** (metadata-only / "
      "unsupported — never credited as good)")
    ent = secs["entities"]
    A(f"- **Entities:** {ent['unique_entities']} unique entities from "
      f"{ent['mentions']} mentions "
      f"({ent.get('protected_unique_entities', 0)} protected "
      "pseudonym/redaction identities) (INFERRED from sampled key columns)")
    rel = secs["relationships"]
    bk = rel.get("by_kind") or {}
    bk_txt = ", ".join(f"{k}: {v}" for k, v in sorted(bk.items())) or "none"
    A(f"- **Candidate relationships:** {rel['total']} ({bk_txt}) (INFERRED; "
      "references and join candidates, not verified links)")
    sens = secs["sensitive_information"]
    A(f"- **Sensitive-information hits:** {sens['files_flagged']} files; "
      f"{sum(sens['totals_by_type'].values())} masked hits "
      "(bounded window, NOT an exhaustive DLP scan)")
    top_cats = ", ".join(f"{c['category']} ({c['n']})"
                         for c in secs["business_categories"]["items"][:6])
    A(f"- **Dominant business categories (INFERRED):** {top_cats or 'none classified'}")
    A("")
    A("> Sections are labeled **VERIFIED** (measured from source), "
      "**INFERRED** (heuristic, evidence-backed), **UNKNOWN** or "
      "**NOT_EXECUTED** (stage never ran — unknown, not zero).")
    A("")
    A("## Format distribution (VERIFIED)")
    A(_table(secs["format_distribution"]["items"],
             ["detected_type", "n", "bytes"]))
    A("## Directory structure (VERIFIED, top level)")
    A(_table(secs["directories"]["items"], ["dir", "n", "bytes"]))
    A("## Spreadsheets detected (VERIFIED structure)")
    A(_table(secs["spreadsheets"]["items"],
             ["path", "format", "rows_estimate", "capabilities"]))
    A("## Databases detected (VERIFIED structure)")
    A(_table(secs["databases"]["items"],
             ["path", "format", "table_count", "tool"]))
    ec = secs["email_collections"]
    A("## Email collections (VERIFIED)  ")
    A(f"*.eml files: {ec['eml_count']}; messages inside mbox archives: "
      f"{ec['mbox_message_count']}*")
    A(_table(ec["items"], ["path", "kind", "messages", "subject"],
             show_total=ec.get("items_total")))
    A("## Potential ERP-related information (INFERRED)")
    A(f"_{secs['erp_related'].get('definition', '')}_")
    A(_table(secs["erp_related"]["items"], ["rel_path", "confidence"]))
    A("## Business information categories (INFERRED)")
    A("_Multi-label; 'uncategorized' = ambiguous (insufficient evidence), "
      "not an error._")
    A(_table(secs["business_categories"]["items"],
             ["category", "n", "avg_conf"]))
    A("## Duplicates — physical files vs unique content (VERIFIED)")
    A(_table([{k: v for k, v in g.items() if k not in ("paths",)}
              for g in dup["groups"]],
             ["copies", "size", "canonical_path", "sha256"],
             show_total=dup.get("groups_total")))
    if dup.get("probable_groups_partial_hash"):
        A(f"_{dup['probable_groups_partial_hash']} more probable groups match "
          "on partial (head+tail) hash only — probable, not proof._")
    A("## Data quality observations")
    A(f"_{qsec['methodology']}_")
    if qsec["readiness_distribution"]:
        rd_txt = ", ".join(f"{k}: {v}" for k, v in
                           sorted(qsec["readiness_distribution"].items()))
        A(f"_Ingestion readiness distribution — {rd_txt}_")
    A(_table(qsec["worst_files"], ["score", "rel_path", "issues"]))
    A("## Potential sensitive information (INFERRED; masked counts only)")
    st = sens["totals_by_type"]
    A(_table([{"type": k, "count": v} for k, v in st.items()],
             ["type", "count"]))
    cov = sens.get("coverage") or {}
    if cov:
        A(f"_Coverage: {cov.get('files_scanned', 'n/a')} files scanned, "
          f"{cov.get('files_unassessed', 'n/a')} unassessed, "
          f"{cov.get('failures', 0)} failures (protection "
          f"{cov.get('protection_version', 'n/a')}); {cov.get('note', '')}_")
    A("## Entities (INFERRED)")
    A(f"_{ent['explanation']}_")
    if ent.get("protection"):
        A(f"_{ent['protection']}._")
    A(_table(ent["by_type"], ["etype", "unique_values", "mentions"]))
    A("## Unsupported / metadata-only formats (VERIFIED)")
    A("_Content quality for these files is NOT_ASSESSED._")
    A(_table(secs["unsupported_formats"]["items"], ["detected_type", "n"]))
    A("## Inaccessible files (VERIFIED)")
    A(_table(secs["inaccessible_files"]["items"], ["error_type", "n"]))
    A("## Candidate relationships between datasets (INFERRED)")
    A(f"_{rel['interpretation']}_")
    A(_table(rel["items"],
             ["path_a", "path_b", "kind", "basis", "shared_values",
              "score", "card"],
             show_total=rel.get("total")))
    A("## Estimated ingestion complexity (INFERRED)")
    A(_table(secs["ingestion_complexity"]["items"],
             ["support", "files", "bytes", "ingestion_complexity"]))
    A("## Recommended ingestion priorities (INFERRED)")
    A(_table(secs["ingestion_priorities"]["items"],
             ["category", "priority_score", "files", "bytes"]))
    A("## Dataset ingestion recommendations (INFERRED)")
    ir = secs["ingestion_recommendations"]
    A(_table([{**r, "why_txt": "; ".join(r["why"]),
               "blockers_txt": "; ".join(r["blockers"]) or "—",
               "prereq_txt": "; ".join(r["prerequisites"]) or "—"}
              for r in ir["items"]],
             ["action", "path", "score", "blockers_txt", "prereq_txt"],
             show_total=ir.get("items_total")))
    A("## Recommended next steps for GLINX")
    A("")
    A("1. Ingest `ingest_first` datasets first; enforce prerequisites "
      "listed per dataset (PII controls for `restricted_ingest`).")
    A("2. Ingest only canonical copies of duplicates; keep location "
      "provenance from the contents table.")
    A("3. Validate INFERRED classifications and candidate relationships "
      "with domain owners before entity-resolution rules are built.")
    A("4. Plan converters for metadata-only/unsupported formats before "
      "requiring their content downstream.")
    A("5. Re-run failed stages (shown in the stages table) before "
      "treating their sections as final.")
    A("")
    A("## Explicit uncertainties and limitations")
    A("")
    for lim in rep["limitations"]:
        A(f"- {lim}")
    A("")
    A(f"---\n*{rep['product']} {rep['product_version']} · {rep['platform']} · "
      "All source content treated as untrusted data; all HTML/CSV output "
      "escaped.*")
    return "\n".join(L)

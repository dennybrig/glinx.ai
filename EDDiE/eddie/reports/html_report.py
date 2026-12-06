"""Self-contained HTML dashboard. EDDiE brand, powered by GLINX.

EVERY value derived from discovered sources is html.escape()'d. No
JavaScript, no external assets: safe to open from file:// and email.
"""
from __future__ import annotations

import html as _html

from ..util import human_size

CSS = """
:root{--bg:#0b1220;--panel:#111a2c;--panel2:#0e1626;--ink:#e8eefb;--mut:#8fa3c4;
--teal:#2dd4bf;--amber:#fbbf24;--rose:#fb7185;--line:#22304a;--brand:#38bdf8}
*{box-sizing:border-box}
body{margin:0;background:linear-gradient(180deg,#0a0f1c 0%,#0b1220 100%);
color:var(--ink);font:14px/1.55 "Segoe UI",system-ui,-apple-system,sans-serif}
.wrap{max-width:1200px;margin:0 auto;padding:28px 22px 60px}
header{display:flex;align-items:baseline;gap:14px;border-bottom:2px solid var(--teal);
padding-bottom:14px;margin-bottom:6px;flex-wrap:wrap}
header h1{font-size:26px;margin:0;letter-spacing:1px}
header .sub{color:var(--mut)}
.badge{background:#0f2b2a;color:var(--teal);border:1px solid var(--teal);
border-radius:20px;padding:2px 10px;font-size:12px}
.badge.inf{color:var(--amber);border-color:#7a5b12;background:#241d0a}
.badge.ver{color:var(--teal);border-color:#155e54;background:#0a2420}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));
gap:12px;margin:20px 0}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;
padding:14px 16px}
.kpi .v{font-size:24px;font-weight:600;color:var(--brand)}
.kpi .l{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.6px}
section{background:var(--panel);border:1px solid var(--line);border-radius:12px;
padding:18px 20px;margin:18px 0}
section h2{margin:0 0 4px;font-size:17px}
section .note{color:var(--mut);font-size:12px;margin:0 0 12px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{color:var(--mut);text-align:left;font-weight:600;text-transform:uppercase;
font-size:11px;letter-spacing:.5px;border-bottom:1px solid var(--line);padding:6px 8px}
td{border-bottom:1px solid #182541;padding:6px 8px;vertical-align:top;
word-break:break-word;max-width:520px}
tr:hover td{background:#13203a}
.bar{background:linear-gradient(90deg,var(--teal),#11897b);height:10px;
border-radius:5px;min-width:2px}
.barwrap{background:#1a2740;border-radius:5px;width:100%;max-width:260px}
.ok{color:#6ee7b7}.warn{color:var(--amber)}.bad{color:var(--rose)}
footer{color:var(--mut);margin-top:30px;font-size:12px;text-align:center}
ul{margin:6px 0 0 18px;padding:0}li{margin:4px 0;color:#c6d4ec}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
"""


def e(v, maxlen: int = 220) -> str:
    s = "" if v is None else str(v)
    s = s.replace("\x00", "")
    if len(s) > maxlen:
        s = s[:maxlen] + "…"
    return _html.escape(s, quote=True)


def _table(rows, cols, max_rows=50):
    if not rows:
        return '<p class="note">No items.</p>'
    cols = [c for c in cols if any(c in r for r in rows)]
    th = "".join(f"<th>{e(c)}</th>" for c in cols)
    body = []
    for r in rows[:max_rows]:
        tds = "".join(f"<td>{e(r.get(c, ''))}</td>" for c in cols)
        body.append(f"<tr>{tds}</tr>")
    more = (f'<p class="note">… {len(rows) - max_rows} more '
            f"(see JSON/CSV export)</p>") if len(rows) > max_rows else ""
    return (f'<table><thead><tr>{th}</tr></thead><tbody>'
            f"{'' .join(body)}</tbody></table>{more}")


def _bar_chart(items, label_key, value_key, fmt=lambda v: str(v), max_rows=14):
    items = items[:max_rows]
    if not items:
        return '<p class="note">No items.</p>'
    mx = max((i.get(value_key) or 0) for i in items) or 1
    rows = []
    for i in items:
        v = i.get(value_key) or 0
        w = int(v / mx * 100)
        rows.append(
            f"<tr><td>{e(i.get(label_key))}</td>"
            f'<td style="width:300px"><div class="barwrap">'
            f'<div class="bar" style="width:{max(2, w)}%"></div></div></td>'
            f"<td class='mono'>{e(fmt(v))}</td></tr>")
    return ("<table><tbody>" + "".join(rows) + "</tbody></table>")


def render(model: dict) -> str:
    rep = model["report"]
    s = rep["summary"]
    sc = rep["scan"]
    secs = rep["sections"]
    dup = secs["duplicates"]
    qavg = secs["quality"]["avg_score"]
    qcls = "ok" if (qavg or 0) >= 0.8 else ("warn" if (qavg or 0) >= 0.5 else "bad")

    def badge(level: str) -> str:
        cls = {"VERIFIED": "ver", "INFERRED": "inf"}.get(level, "inf")
        return f'<span class="badge {cls}">{e(level)}</span>'

    def section(title, level, note, body):
        return (f"<section><h2>{e(title)} {badge(level)}</h2>"
                f'<p class="note">{e(note)}</p>{body}</section>')

    cats = secs["business_categories"]["items"]
    fmt = secs["format_distribution"]["items"]
    prio = secs["ingestion_priorities"]["items"]
    sens = secs["sensitive_information"]["totals_by_type"]

    parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EDDiE Discovery Report — scan {sc['scan_id']}</title>
<style>{CSS}</style></head><body><div class="wrap">
<header>
<h1>EDDiE</h1><span class="sub">Enterprise Data Discovery Engine</span>
<span class="badge">powered by GLINX</span>
<span class="sub">v{e(rep['product_version'])} · report generated
{e(rep['generated_at'])}</span>
</header>
<p style="color:var(--mut);margin:2px 0 0">Discover what your enterprise knows.</p>

<div class="kpis">
<div class="kpi"><div class="v">{s['files']}</div><div class="l">Files discovered</div></div>
<div class="kpi"><div class="v">{human_size(s['bytes'])}</div><div class="l">Storage analyzed</div></div>
<div class="kpi"><div class="v">{s['directories']}</div><div class="l">Directories</div></div>
<div class="kpi"><div class="v">{s['error_files']}</div><div class="l">Inaccessible / errors</div></div>
<div class="kpi"><div class="v">{len(dup['groups'])}</div><div class="l">Duplicate groups</div></div>
<div class="kpi"><div class="v"><span class="{qcls}">{qavg if qavg is not None else 'n/a'}</span></div><div class="l">Avg quality score</div></div>
</div>

<section><h2>Discovery scope {badge('VERIFIED')}</h2>
<table><tbody>
<tr><td>Authorized source</td><td class="mono">{e(sc['source_root'])}</td></tr>
<tr><td>Scan status</td><td>{e(sc['status'])}</td></tr>
<tr><td>Started / finished</td><td>{e(sc['started_at'])} → {e(sc['finished_at'] or 'in progress')}</td></tr>
<tr><td>Duration</td><td>{e(sc['duration_seconds'])} s</td></tr>
<tr><td>Symlinks (recorded, escape-refused)</td><td>{s['symlinks']}</td></tr>
</tbody></table></section>
"""]

    parts.append(section("Format distribution", "VERIFIED",
                         "Detected by file signature where possible; extension used as fallback.",
                         _bar_chart(fmt, "detected_type", "n")))
    parts.append(section("Largest files", "VERIFIED",
                         "Individual files with the greatest size.",
                         _table(secs["largest_files"]["items"],
                                ["rel_path", "detected_type", "size"], 20)))
    parts.append(section("Largest information collections", "VERIFIED",
                         "Top-level directories by total bytes.",
                         _bar_chart(secs["directories"]["items"], "dir", "bytes",
                                    human_size)))
    parts.append(section("Spreadsheets detected", "VERIFIED (structure)",
                         "Sheets, estimated rows and column names read without modifying files.",
                         _table(secs["spreadsheets"]["items"],
                                ["path", "format", "rows_estimate"], 30)))
    parts.append(section("Databases detected", "VERIFIED (structure)",
                         "SQLite opened read-only; SQL dumps parsed structurally, never executed.",
                         _table(secs["databases"]["items"],
                                ["path", "format", "table_count", "tool"], 30)))
    ec = secs["email_collections"]
    parts.append(section("Email collections", "VERIFIED",
                         f"EML messages: {ec['eml_count']} · messages inside MBOX: "
                         f"{ec['mbox_message_count']} · message bodies treated as "
                         "untrusted data.",
                         _table(ec["items"], ["path", "kind", "messages", "subject"], 30)))
    parts.append(section("Potential ERP-related information", "INFERRED",
                         "Filenames/paths matching known ERP product and system tokens.",
                         _table(secs["erp_related"]["items"], ["rel_path"], 30)))
    parts.append(section("Business information categories", "INFERRED",
                         "Rule-based classification; every assignment carries evidence "
                         "and confidence (see JSON export).",
                         _bar_chart(cats, "category", "n")))
    parts.append(section("Potential duplicate files", "VERIFIED",
                         f"Exact SHA-256 matches. Redundant storage: "
                         f"{human_size(dup['wasted_bytes'])}. Partial-hash matches "
                         f"({dup['probable_groups_partial_hash']}) flagged separately.",
                         _table([{**{k: v for k, v in g.items() if k != "paths"},
                                "first_path": (g["paths"] or [""])[0]}
                                for g in dup["groups"]],
                                ["copies", "size", "first_path"], 25)))
    parts.append(section("Data quality observations", "VERIFIED evidence",
                         "Worst-scoring files; penalties from corruption, missing "
                         "values, duplicates and structural issues.",
                         _table([{**w, "issues": " | ".join(map(str, w.get("issues", [])))}
                                 for w in secs["quality"]["worst_files"]],
                                ["score", "rel_path", "issues"], 20)))
    parts.append(section("Potential sensitive information", "INFERRED",
                         "Pattern counts on bounded windows. Values are masked and "
                         "never stored; review before granting agent access.",
                         _table([{"type": k, "count": v} for k, v in sens.items()],
                                ["type", "count"])))
    parts.append(section("Unsupported / metadata-only formats", "VERIFIED",
                         "Identified but requiring future adapters for deep parsing.",
                         _table(secs["unsupported_formats"]["items"],
                                ["detected_type", "n"])))
    parts.append(section("Inaccessible files", "VERIFIED",
                         "Errors recorded per file without aborting the scan.",
                         _table(secs["inaccessible_files"]["items"],
                                ["error_type", "n"])))
    parts.append(section("Potential relationships between datasets", "INFERRED",
                         "Shared identifier values and shared column schemas.",
                         _table(secs["relationships"]["items"],
                                ["path_a", "path_b", "basis", "score"], 30)))
    parts.append(section("Estimated ingestion complexity", "INFERRED",
                         "By current adapter support level.",
                         _table(secs["ingestion_complexity"]["items"],
                                ["support", "files", "bytes",
                                 "ingestion_complexity"])))
    parts.append(section("Recommended ingestion priorities", "INFERRED",
                         "Business value × volume × classification confidence.",
                         _bar_chart(prio, "category", "priority_score")))
    parts.append(f"""<section><h2>Recommended next steps for GLINX</h2>
<ul>
<li>Ingest high-priority structured datasets first (customers, suppliers, products, orders, inventory).</li>
<li>Deduplicate on SHA-256 before semantic ingestion to save embedding work.</li>
<li>Validate INFERRED categories with business owners before entity-resolution rules.</li>
<li>Plan converters for metadata-only formats (PDF text, legacy Office, PST, 7z/RAR).</li>
<li>Review sensitive-information findings before agent access is granted.</li>
</ul></section>
<section><h2>Explicit uncertainties and limitations</h2><ul>
{"".join(f"<li>{e(x)}</li>" for x in rep['limitations'])}
</ul></section>
<footer>EDDiE {e(rep['product_version'])} · GLINX · sources opened read-only ·
all displayed content HTML-escaped · no JavaScript</footer>
</div></body></html>""")
    return "".join(parts)

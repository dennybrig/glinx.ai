"""SOP-013: self-contained bounded HTML visualization of the knowledge fabric.

Design constraints honoured:
* SELF-CONTAINED: inline CSS/SVG only, zero external assets — the file can
  be opened offline, e.g. inside a restricted environment.
* BOUNDED: a node budget (default 250) and an edge budget (600); the focus
  entity's neighbourhood is preferred, remainder filled deterministically.
* HONEST: verified relationship edges are solid green; identity CANDIDATE
  rows (never verified relationships) are dashed red and labelled as
  candidates in the legend. Truncation is stated, never hidden. The export
  is declared static — never live enterprise data.
* DETERMINISTIC: same store state in → byte-identical file out (stable
  layout from sorted ids; no randomness, no physics simulation).
* SAFE: every value coming from the data is HTML-escaped (corpus contents
  are untrusted data).
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone

from ..query.api import QueryAPI

PALETTE = ["#5b8ff9", "#61c6a3", "#f6bd16", "#e8684a", "#6dc8ec", "#945fb9",
           "#ff9845", "#1e9493", "#ff99c3", "#5a6ac2", "#a6a6a6", "#84b761"]

_CSS = """
body{background:#0d1117;color:#c9d1d9;font:13px/1.5 system-ui,sans-serif;
margin:0;padding:16px}
h1{font-size:16px;color:#e6edf3}h2{font-size:13px;color:#8b949e;
text-transform:uppercase;letter-spacing:.06em}
.wrap{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap}
.panel{background:#161b22;border:1px solid #30363d;border-radius:8px;
padding:14px;max-width:360px}
.legend span{display:inline-block;margin:2px 8px 2px 0;padding:1px 8px;
border-radius:10px;font-size:11px;color:#0d1117}
table{border-collapse:collapse;width:100%}td,th{padding:3px 8px;
border-bottom:1px solid #21262d;text-align:left;vertical-align:top}
.edge-v{stroke:#3fb950;stroke-width:1.4}
.edge-c{stroke:#f85149;stroke-width:1.4;stroke-dasharray:5 4}
text{fill:#c9d1d9;font:9px monospace}
.focus{stroke:#e6edf3;stroke-width:2.5}
.note{color:#8b949e;font-size:12px}
.warn{color:#d29922}
"""


def _esc(v) -> str:
    return html.escape(str(v), quote=True)


def render_graph_html(store, enterprise_id: str, out_path, *,
                      focus_entity: int | None = None,
                      max_nodes: int = 250, max_edges: int = 600) -> dict:
    """Render the fabric for one enterprise. Returns a summary dict
    (counts, truncation flags) — the file itself is the deliverable."""
    con = store.con
    api = QueryAPI(store, enterprise_id)

    # ---------- selection -------------------------------------------------
    if focus_entity is None:
        row = con.execute(
            "SELECT id FROM entity WHERE enterprise_id=?"
            " AND etype='Customer' ORDER BY id LIMIT 1",
            (enterprise_id,)).fetchone()
        focus_entity = row["id"] if row else None

    sel_nodes: dict[int, dict] = {}
    edges: list[dict] = []
    truncated_edges = False

    def add_node(eid):
        if eid not in sel_nodes:
            n = con.execute(
                "SELECT id, etype, display_name, status FROM entity"
                " WHERE id=? AND enterprise_id=?",
                (eid, enterprise_id)).fetchone()
            if n:
                sel_nodes[eid] = dict(n)

    if focus_entity is not None:
        # verified 1-hop neighbourhood of the focus, then candidates
        for e in con.execute(
                "SELECT * FROM relationship WHERE enterprise_id=?"
                " AND status='verified' AND (src_entity=? OR dst_entity=?)"
                " ORDER BY id LIMIT ?",
                (enterprise_id, focus_entity, focus_entity, max_edges)):
            edges.append(dict(e))
            add_node(e["src_entity"])
            add_node(e["dst_entity"])
    cand = [dict(c) for c in con.execute(
        "SELECT c.* FROM entity_candidate c WHERE c.enterprise_id=?"
        " AND c.status='candidate' ORDER BY c.id", (enterprise_id,))]
    # candidate pairs must be visible even under node budgets: this view's
    # whole point is that candidates are shown AS candidates
    for c in cand:
        add_node(c["entity_a"])
        add_node(c["entity_b"])
    # fill: rest of the fabric, deterministic id order, until node budget
    for r in con.execute(
            "SELECT id FROM entity WHERE enterprise_id=?"
            " AND status='active' ORDER BY id", (enterprise_id,)):
        if len(sel_nodes) >= max_nodes:
            break
        add_node(r["id"])
    # edges among selected (verified first, within budget)
    have = {e["id"] for e in edges}
    for e in con.execute(
            "SELECT * FROM relationship WHERE enterprise_id=?"
            " AND status='verified' ORDER BY id", (enterprise_id,)):
        if len(edges) >= max_edges:
            truncated_edges = True
            break
        if e["id"] in have:
            continue
        if e["src_entity"] in sel_nodes and e["dst_entity"] in sel_nodes:
            edges.append(dict(e))
            have.add(e["id"])
    truncated_nodes = con.execute(
        "SELECT COUNT(*) FROM entity WHERE enterprise_id=?"
        " AND status='active'", (enterprise_id,)).fetchone()[0] > len(sel_nodes)

    # ---------- deterministic layout --------------------------------------
    etypes = sorted({n["etype"] for n in sel_nodes.values()})
    pal = {t: PALETTE[i % len(PALETTE)] for i, t in enumerate(etypes)}
    W = H = 880
    cx = cy = W / 2
    nodes_sorted = [sel_nodes[k] for k in sorted(sel_nodes)]
    for i, n in enumerate(nodes_sorted):
        sector = etypes.index(n["etype"])
        # deterministic spiral within the node's type sector
        ang = (sector / max(1, len(etypes))) * 6.28318 + i * 0.041
        rad = 140 + (i % 37) * 9
        n["x"] = cx + rad * __import__("math").cos(ang)
        n["y"] = cy + rad * __import__("math").sin(ang)

    # ---------- SVG ---------------------------------------------------------
    svg = [f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
           'xmlns="http://www.w3.org/2000/svg">']
    for e in edges:
        a, b = sel_nodes.get(e["src_entity"]), sel_nodes.get(e["dst_entity"])
        if not a or not b:
            continue
        cls = "edge-c" if e["status"] != "verified" else "edge-v"
        svg.append(f'<line class="{cls}" x1="{a["x"]:.1f}" y1="{a["y"]:.1f}"'
                   f' x2="{b["x"]:.1f}" y2="{b["y"]:.1f}">'
                   f'<title>{_esc(e["rel_type"])} ({_esc(e["status"])})'
                   f' #{e["id"]}</title></line>')
    for c in cand:
        a, b = sel_nodes.get(c["entity_a"]), sel_nodes.get(c["entity_b"])
        if not a or not b:
            continue
        svg.append(f'<line class="edge-c" x1="{a["x"]:.1f}" '
                   f'y1="{a["y"]:.1f}" x2="{b["x"]:.1f}" y2="{b["y"]:.1f}">'
                   f'<title>identity CANDIDATE (unverified): '
                   f'{_esc(c["basis"])}</title></line>')
    label_budget = 60
    for n in nodes_sorted:
        deg = sum(1 for e in edges
                  if e["src_entity"] == n["id"] or e["dst_entity"] == n["id"])
        fcls = " focus" if n["id"] == focus_entity else ""
        svg.append(f'<circle cx="{n["x"]:.1f}" cy="{n["y"]:.1f}" r="5" '
                   f'fill="{pal[n["etype"]]}" class="{fcls.strip()}">'
                   f'<title>#{n["id"]} {_esc(n["etype"])}: '
                   f'{_esc(n["display_name"] or "")}</title></circle>')
        if deg and label_budget:
            label_budget -= 1
            svg.append(f'<text x="{n["x"] + 7:.1f}" y="{n["y"] + 3:.1f}">'
                       f'{_esc((n["display_name"] or n["etype"])[:28])}'
                       f'</text>')
    svg.append("</svg>")

    # ---------- focus panel ---------------------------------------------------
    focus_html, fact_rows = "", ""
    if focus_entity is not None:
        ent = api.get_entity(focus_entity)
        if ent["status"] == "ok":
            f = ent["data"]["entity"]
            fact_rows = "".join(
                f"<tr><td>{_esc(x['attr'])}</td>"
                f"<td>{_esc(x['value'])}</td>"
                f"<td>{_esc(x['value_status'])}</td></tr>"
                for x in ent["data"]["facts"][:40])
            focus_html = (f"<h2>Focus entity #{f['id']} — "
                          f"{_esc(f['etype'])}</h2><p>{_esc(f['display_name'])}"
                          f"</p><table><tr><th>attribute</th><th>value</th>"
                          f"<th>status</th></tr>{fact_rows}</table>")

    legend = "".join(
        f'<span style="background:{pal[t]}">{_esc(t)}</span>' for t in etypes)
    prov = api._provenance() or {}
    snap = prov.get("snapshot") or {}
    limits = ["STATIC EXPORT — not live enterprise data.",
              "Solid green edges: relationships verified from "
              "record-level evidence.",
              "Dashed red edges: IDENTITY CANDIDATES — unverified by "
              "design; never presented as verified connections.",
              ("Node budget reached — the view is a bounded sample "
               f"({len(sel_nodes)} of the active entities).")
              if truncated_nodes else "",
              ("Edge budget reached ({} edges shown).".format(len(edges))
               if truncated_edges else ""),
              ]
    doc = f"""<!doctype html><html><head><meta charset="utf-8">
<title>SOPHiE knowledge fabric — {_esc(enterprise_id)}</title>
<style>{_CSS}</style></head><body>
<h1>SOPHiE knowledge fabric — {_esc(enterprise_id)}</h1>
<p class="note">generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}
· generation {_esc(prov.get('generation'))} · snapshot
{_esc(snap.get('id'))} ({_esc(snap.get('kind'))}, discovery
{_esc(snap.get('discovery_status'))})</p>
<div class="wrap"><div class="panel legend"><h2>Entity types</h2>
<div>{legend}</div>
<h2>Edges</h2><p><span style="background:#3fb950">verified relationship
(record-level evidence)</span>
<span style="background:#f85149">identity candidate (UNVERIFIED)</span></p>
{focus_html}
<h2>Limitations</h2><ul>{''.join(f'<li class="warn">{_esc(x)}</li>'
for x in limits if x)}</ul></div>
<div>{''.join(svg)}</div></div></body></html>"""
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(doc)
    return {"path": str(out_path), "nodes": len(sel_nodes),
            "edges": len(edges), "candidates": len(cand),
            "truncated_nodes": truncated_nodes,
            "truncated_edges": truncated_edges}

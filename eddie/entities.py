"""Entity and relationship discovery (pre-knowledge-graph preparation).

Entities come from adapter hints (key columns, tables). Relationships are
derived from (a) shared identifier values across files and (b) shared
column-schema signatures. This deliberately does NOT build a knowledge
graph: it emits structured hints future GLINX engines can consume.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict

from .db import DataStore

MAX_VALUE_FILES = 12       # files considered per shared identifier value
MAX_RELATIONSHIPS = 2000
MIN_SCHEMA_COLS = 3


def discover(store: DataStore, scan_id: int, progress=None) -> dict:
    progress = progress or (lambda m: print(m, file=sys.stderr))
    # ---- entity summary
    ent_by_value: dict[tuple[str, str], set[int]] = defaultdict(set)
    ent_count = 0
    for row in store.conn.execute(
            "SELECT etype,value,file_id FROM entities "
            "WHERE scan_id=? AND value IS NOT NULL AND value<>''", (scan_id,)):
        ent_by_value[(row["etype"], row["value"].strip().lower())].add(
            row["file_id"])
        ent_count += 1
    entity_types: dict[str, set[str]] = defaultdict(set)
    for (etype, _val) in ent_by_value:
        entity_types[etype] = entity_types.get(etype, set())
    type_totals = dict(store.conn.execute(
        "SELECT etype, COUNT(DISTINCT value) FROM entities "
        "WHERE scan_id=? GROUP BY etype", (scan_id,)).fetchall())

    # ---- relationships from shared identifier values
    pair_shared: dict[tuple[int, int], dict] = {}
    for (etype, value), file_ids in ent_by_value.items():
        ids = sorted(file_ids)[:MAX_VALUE_FILES]
        if len(ids) < 2:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                key = (ids[i], ids[j])
                d = pair_shared.setdefault(
                    key, {"count": 0, "examples": [], "etypes": set()})
                d["count"] += 1
                d["etypes"].add(etype)
                if len(d["examples"]) < 10:
                    d["examples"].append(f"{etype}={value}")

    rel_rows = []
    for (fa, fb), d in sorted(pair_shared.items(),
                              key=lambda kv: -kv[1]["count"])[:MAX_RELATIONSHIPS]:
        rel_rows.append((scan_id, fa, fb, "shared_ids",
                         min(1.0, 0.4 + 0.1 * d["count"]),
                         json.dumps({"shared_values": d["count"],
                                     "entity_types": sorted(d["etypes"]),
                                     "examples": d["examples"]})))

    # ---- relationships from shared column-schema signatures
    schemas: dict[int, set[str]] = {}
    for frow, payload in store.inspections_for(scan_id):
        cols = payload.get("columns")
        if not cols and payload.get("sheets"):
            cols = payload["sheets"][0].get("columns") if payload["sheets"] else None
        if cols:
            names = {str(c.get("name", "")).lower() for c in cols if c.get("name")}
            if len(names) >= MIN_SCHEMA_COLS:
                schemas[int(frow["id"])] = names
    pair_schema: dict[tuple[int, int], set[str]] = defaultdict(set)
    files = list(schemas)
    for i in range(len(files)):
        for j in range(i + 1, len(files)):
            inter = schemas[files[i]] & schemas[files[j]]
            if len(inter) >= MIN_SCHEMA_COLS:
                pair_schema[(files[i], files[j])] = inter
    existing = {(r[0], r[1]) for r in rel_rows and ()}  # keep ids stable below
    extra = 0
    for (fa, fb), inter in sorted(pair_schema.items(),
                                  key=lambda kv: -len(kv[1])):
        if any(r[1] == fa and r[2] == fb for r in rel_rows):
            continue  # already related via shared ids
        rel_rows.append((scan_id, fa, fb, "shared_schema",
                         min(0.9, 0.3 + 0.05 * len(inter)),
                         json.dumps({"shared_columns": sorted(inter)[:20],
                                     "count": len(inter)})))
        extra += 1
        if extra >= MAX_RELATIONSHIPS // 2:
            break
    if rel_rows:
        store.add_relationships(rel_rows)
    progress(f"[eddie] entity/relationship discovery: "
             f"{ent_count} entity mentions, {len(rel_rows)} candidate "
             f"relationships")
    return {"entity_mentions": ent_count,
            "entity_types": {k: v for k, v in sorted(type_totals.items())},
            "relationships": len(rel_rows)}

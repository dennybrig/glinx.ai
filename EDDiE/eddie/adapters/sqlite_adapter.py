"""SQLite database inspection - READ-ONLY.

The database is opened with URI mode=ro. Only fixed statements authored
here are executed (catalog reads and COUNT(*)); content-derived SQL is
never executed.
"""
from __future__ import annotations

import sqlite3
from urllib.request import pathname2url

from . import Adapter, AdapterError, FileContext
from .tabular import KEY_NAME_RES

COUNT_DB_SIZE_CAP = 2 * 1024**3  # skip COUNT(*) above this db size


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class SqliteAdapter(Adapter):
    id = "sqlite"
    types = frozenset({"sqlite"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        ctx.validate_for_path_use()   # EDD-016 (sqlite URI needs a path)
        uri = f"file:{pathname2url(str(ctx.path))}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5)
        except sqlite3.DatabaseError as e:
            raise AdapterError(f"cannot open as sqlite (read-only): {e}")
        tables, views = [], []
        try:
            rows = conn.execute(
                "SELECT type,name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
            n_indexes = 0
            do_counts = ctx.size <= COUNT_DB_SIZE_CAP
            counted = 0
            for ttype, name, sql in rows:
                if ttype == "index":
                    n_indexes += 1
                    continue
                entry: dict = {"name": name}
                if ttype == "view":
                    entry["definition_head"] = (sql or "")[:500]
                    views.append(entry)
                    continue
                # columns / pk / fk / indexes via fixed PRAGMAs
                cols = conn.execute(
                    f"PRAGMA table_info({q(name)})").fetchall()
                entry["columns"] = [
                    {"name": c[1], "type": c[2] or "", "notnull": bool(c[3]),
                     "pk": bool(c[5])} for c in cols]
                fks = conn.execute(
                    f"PRAGMA foreign_key_list({q(name)})").fetchall()
                entry["foreign_keys"] = [
                    {"from": f[3], "table": f[2], "to": f[4]} for f in fks]
                idxs = conn.execute(
                    f"PRAGMA index_list({q(name)})").fetchall()
                entry["indexes"] = [i[1] for i in idxs]
                if do_counts and counted < ctx.opt.sqlite_count_cap:
                    try:
                        entry["row_count"] = conn.execute(
                            f"SELECT COUNT(*) FROM {q(name)}").fetchone()[0]
                        counted += 1
                    except sqlite3.DatabaseError as e:
                        entry["row_count"] = None
                        issues.append(f"count_failed: {name}: {str(e)[:80]}")
                # relation targets from column names (same heuristics as tabular)
                for c in entry["columns"]:
                    low = (c["name"] or "").lower()
                    for etype, rx in KEY_NAME_RES.items():
                        if rx.search(low) and ("id" in low or "no" in low
                                               or "clave" in low or "code" in low):
                            c["relation_to"] = etype
                tables.append(entry)
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
            if ctx.size < 64 * 1024 * 1024:  # quick integrity for small dbs
                try:
                    ok = conn.execute("PRAGMA quick_check").fetchone()[0]
                    if ok != "ok":
                        issues.append(f"quick_check: {str(ok)[:200]}")
                except sqlite3.DatabaseError as e:
                    issues.append(f"quick_check_error: {str(e)[:120]}")
        except sqlite3.DatabaseError as e:
            raise AdapterError(f"sqlite catalog read failed: {e}")
        finally:
            conn.close()
        entity_hints: list[dict] = []
        for t in tables:
            for c in t.get("columns", []):
                if "relation_to" in c:
                    entity_hints.append({"etype": c["relation_to"],
                                         "column": f"{t['name']}.{c['name']}"})
        return {"tables": tables[:200], "table_count": len(tables),
                "views": views[:50], "view_count": len(views),
                "index_count": n_indexes,
                "user_version": user_version,
                "counts_computed_for": counted,
                "entity_hints": entity_hints,
                "issues": issues,
                "open_mode": "read-only"}

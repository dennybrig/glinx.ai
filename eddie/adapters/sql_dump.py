"""SQL dump inspection: structure recognition ONLY.

SQL dumps are never executed or restored. We read a bounded head window
and count recognizable DDL/DML statements and table names.
"""
from __future__ import annotations

import re

from ..util import decode_bytes
from . import Adapter, FileContext
from .tabular import KEY_NAME_RES

CREATE_TABLE_RE = re.compile(rb"CREATE\s+(?:TEMPORARY\s+|TEMP\s+)?TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+[`\"\[]?([\w.$-]{1,80})", re.I)
CREATE_INDEX_RE = re.compile(rb"CREATE\s+(?:UNIQUE\s+)?INDEX", re.I)
INSERT_RE = re.compile(rb"INSERT\s+INTO", re.I)
COPY_RE = re.compile(rb"^COPY\s+[\w.]+", re.I | re.M)
ALTER_RE = re.compile(rb"ALTER\s+TABLE", re.I)
PROCEDURE_RE = re.compile(rb"CREATE\s+(?:OR\s+REPLACE\s+)?(?:PROCEDURE|FUNCTION|TRIGGER)", re.I)


class SqlDumpAdapter(Adapter):
    id = "sql_dump"
    types = frozenset({"sql_dump"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        head = ctx.head(min(ctx.size, 1024 * 1024))
        text, enc = decode_bytes(head)
        tool = None
        low = text.lower()
        if "mysqldump" in low:
            tool = "mysqldump"
        elif "pg_dump" in low:
            tool = "pg_dump"
        elif "expdp" in low or "oracle data pump" in low or low.startswith("-- export file"):
            tool = "oracle_export (suspected)"
        elif low.startswith("copy ") or "\\connect" in low:
            tool = "postgres (suspected)"
        tables = []
        seen = set()
        for m in CREATE_TABLE_RE.finditer(head):
            name = m.group(1).decode("latin-1", "replace")
            if name.lower() not in seen:
                seen.add(name.lower())
                tables.append(name)
        entity_hints = []
        for t in tables[:100]:
            for etype, rx in KEY_NAME_RES.items():
                if rx.search(t):
                    entity_hints.append({"etype": etype, "column": t})
                    break
        if re.search(rb"\bGRANT\s+|\bPASSWORD\s*=|\bIDENTIFIED\s+BY\b|"
                     rb"\bCONTRASE(?:NA|\xC3\x91A)\s*=|\bPASSWD\s*=",
                     head, re.I):
            issues.append("dump_contains_grant_or_password_statements "
                          "(values not recorded)")
        truncated = ctx.size > len(head)
        return {"tool": tool,
                "encoding": enc,
                "create_tables_in_head": len(CREATE_TABLE_RE.findall(head)),
                "create_indexes_in_head": len(CREATE_INDEX_RE.findall(head)),
                "inserts_in_head": len(INSERT_RE.findall(head)),
                "copy_statements_in_head": len(COPY_RE.findall(head)),
                "alters_in_head": len(ALTER_RE.findall(head)),
                "procedures_triggers_in_head": len(PROCEDURE_RE.findall(head)),
                "tables": tables[:200],
                "tables_truncated": len(seen) > 200 or truncated,
                "head_window_bytes": len(head),
                "entity_hints": entity_hints,
                "issues": issues,
                "note": "dump parsed structurally only; never executed"}

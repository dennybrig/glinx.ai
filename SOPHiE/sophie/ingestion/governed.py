"""Publish a complete operator manifest as one transaction. Failed sources close to Ask."""

from __future__ import annotations

import csv
import io
import re

from ..knowledge.bindings import NAME, digest, packed, scalar, schema
from ..security.authz import ROLES
from ..security.policy import scrub_record

MAX_ROWS = 2000


class MappingRequired(ValueError):
    pass


def _records(file, kind, binding, observed):
    if kind == "sophie_snapshot":
        for locator, row in file.rows:
            observed.update(row)
            yield locator, row
        return
    text = file.data.decode("utf-8-sig")
    if kind == "csv":
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)) or len(fields) > 64 or not all(fields):
            raise MappingRequired("ambiguous header")
        observed.update(fields)
        for number, row in enumerate(reader, start=1):
            if None in row or None in row.values():
                raise ValueError("malformed delimited record")
            yield f"{file.name}#record={number}", row
    elif kind == "markdown":
        blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip())
        metadata = {}
        for line in blocks[0].splitlines():
            key, sep, value = line.partition(":")
            if not sep or key.strip() in metadata:
                raise MappingRequired("document header requires unique metadata fields")
            metadata[key.strip()] = value.strip()
        observed.update([*metadata, "@passage", "@text"])
        doc_key = metadata.get(binding.get("document_key", "")) if binding else None
        for number, paragraph in enumerate(blocks[1:], start=1):
            yield (
                f"{file.name}#passage={number}",
                {
                    **metadata,
                    "@passage": f"{doc_key}/{number}" if doc_key else None,
                    "@text": paragraph,
                },
            )
    else:
        raise MappingRequired("adapter requires registration")


def _prepare(src, files, coverage, state, binding):
    definition = schema(binding) if binding else {}
    identities = [
        (f.name, f.digest, f.extraction_digest)
        if src["kind"] == "sophie_snapshot"
        else (f.name, f.digest)
        for f in files
    ]
    version = digest([src["id"], src["kind"], binding, identities])
    counts = dict(coverage, parsed_records=0, mapped_records=0, queryable_records=0)
    rows = []
    observed = set()
    if state == "ready":
        try:
            for file in files:
                file_columns = set()
                expected = (
                    {desc["column"] for desc in binding["fields"].values()}
                    if binding
                    else set()
                )
                for locator, raw in _records(file, src["kind"], binding, file_columns):
                    counts["parsed_records"] += 1
                    if counts["parsed_records"] > MAX_ROWS:
                        raise ValueError("source row limit reached")
                    if not binding or not expected <= raw.keys():
                        state = "mapping_required"
                        continue
                    original, _ = scrub_record({col: raw[col] for col in expected})
                    values = {
                        name: scalar(original[f["column"]], definition["fields"][name])
                        for name, f in binding["fields"].items()
                    }
                    key = values[definition["key"]]
                    if key is None:
                        raise ValueError("missing record key")
                    rows.append(
                        (
                            str(key),
                            packed(values),
                            locator,
                            file.digest,
                            packed(original),
                        )
                    )
                    counts["mapped_records"] += 1
                observed.update(file_columns)
                if not binding or not expected <= file_columns:
                    state = "mapping_required"
            if not binding:
                state = "mapping_required"
        except MappingRequired:
            state = "mapping_required"
        except (UnicodeError, ValueError, csv.Error, OverflowError):
            state = "partial"
    counts["columns"] = sorted(observed)
    if state != "ready":
        rows.clear()
    counts["queryable_records"] = len(rows)
    return version, definition, counts, rows, state


def publish(store, manifest, discover):
    """discover(source) must read only the explicit source directory.

    Acquire the publication lock before observing the bounded exports so concurrent
    retries cannot apply an older observation after a newer publication.
    """
    tenant = manifest["enterprise"]
    sources = manifest["sources"]
    if not tenant.startswith("SYN-") or len(sources) > 32:
        raise ValueError("this connector supports bounded synthetic manifests")
    if len({src["id"] for src in sources}) != len(sources):
        raise ValueError("duplicate source registration")
    current = set()
    results = []
    with store.con as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "INSERT OR IGNORE INTO enterprise(id,name) VALUES(?,?)", (tenant, tenant)
        )
        for src in sources:
            sid = src["id"]
            if not NAME.fullmatch(sid) or not set(src["roles"]) <= set(ROLES):
                raise ValueError("invalid source identity or role")
            binding = manifest["bindings"].get(src.get("binding"))
            files, coverage, state = discover(src)
            version, definition, counts, rows, state = _prepare(
                src, files, coverage, state, binding
            )
            dataset = binding["dataset"] if binding else ""
            current.add(sid)
            con.execute(
                """INSERT INTO governed_source VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(enterprise,source_id) DO UPDATE SET label=excluded.label,
                   dataset=excluded.dataset, kind=excluded.kind, version=excluded.version,
                   state=excluded.state, schema_json=excluded.schema_json,
                   coverage_json=excluded.coverage_json, checked_at=excluded.checked_at""",
                (
                    tenant,
                    sid,
                    src["label"],
                    dataset,
                    src["kind"],
                    version,
                    state,
                    packed(definition),
                    packed(counts),
                    store.now(),
                ),
            )
            con.execute(
                "INSERT OR IGNORE INTO governed_publication VALUES(?,?,?,?,?,?)",
                (
                    tenant,
                    sid,
                    version,
                    packed(binding),
                    packed([{"name": f.name, "sha256": f.digest} for f in files]),
                    store.now(),
                ),
            )
            con.execute(
                "DELETE FROM governed_grant WHERE enterprise=? AND source_id=?",
                (tenant, sid),
            )
            con.executemany(
                "INSERT INTO governed_grant VALUES(?,?,?)",
                [(tenant, sid, role) for role in sorted(set(src["roles"]))],
            )
            con.executemany(
                "INSERT OR IGNORE INTO governed_record VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    (digest([tenant, sid, version, row[2]]), tenant, sid, version, *row)
                    for row in rows
                ),
            )
            results.append({"id": sid, "state": state, "version": version, **counts})
        for (sid,) in con.execute(
            "SELECT source_id FROM governed_source WHERE enterprise=?", (tenant,)
        ).fetchall():
            if sid not in current:
                con.execute(
                    "DELETE FROM governed_grant WHERE enterprise=? AND source_id=?",
                    (tenant, sid),
                )
                con.execute(
                    "UPDATE governed_source SET state='retired' WHERE enterprise=? AND source_id=?",
                    (tenant, sid),
                )
    return results

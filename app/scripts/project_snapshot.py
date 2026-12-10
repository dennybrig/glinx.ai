"""Project explicitly authorized legacy datasets into a separate governed fabric."""

import argparse
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from publish_exports import Store, publish
from sophie.ingestion.governed import MAX_ROWS
from sophie.knowledge.bindings import digest


@dataclass
class ExtractedFile:
    name: str
    digest: str
    rows: list
    extraction_digest: str


def project(legacy, fabric, manifest_path, snapshot):
    original, target = Path(legacy).resolve(), Path(fabric).resolve()
    if original == target or (target.exists() and original.samefile(target)):
        raise ValueError("choose a separate destination fabric")
    manifest = json.loads(Path(manifest_path).read_text())
    tenant = manifest["enterprise"]
    with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        selected = source.execute(
            "SELECT * FROM source_snapshot WHERE enterprise_id=? AND id=?",
            (tenant, snapshot),
        ).fetchone()
        if selected is None:
            raise ValueError("snapshot unavailable for this enterprise")

        def discover(registration):
            if registration["kind"] != "sophie_snapshot":
                raise ValueError("legacy projection requires a snapshot registration")
            meta = {
                "discovered_files": 0,
                "readable_files": 0,
                "bytes": 0,
                "legacy_snapshot": snapshot,
                "snapshot_taken_at": selected["taken_at"],
                "partial_snapshot": selected["kind"] == "partial"
                or selected["discovery_status"] != "completed",
            }
            rows = source.execute(
                "SELECT * FROM dataset WHERE snapshot_id=? AND rel_path=?",
                (snapshot, registration["file"]),
            ).fetchall()
            if not rows and registration.get("content_sha256"):
                rows = source.execute(
                    "SELECT * FROM dataset WHERE snapshot_id=? AND sha256=?",
                    (snapshot, registration["content_sha256"]),
                ).fetchall()
            meta["discovered_files"] = len(rows)
            if not rows:
                return [], meta, "inaccessible"
            if len(rows) != 1:
                return [], meta, "mapping_required"
            ds = rows[0]
            meta["bytes"] = ds["size"]
            coverage = source.execute(
                "SELECT status,extracted FROM coverage WHERE dataset_id=? AND stage='extract'"
                " ORDER BY id DESC LIMIT 1",
                (ds["id"],),
            ).fetchone()
            if ds["status"] != "ok" or not coverage or coverage["status"] != "complete":
                return [], meta, "partial"
            if ds["size"] > 2 * 1024 * 1024 or coverage["extracted"] > MAX_ROWS:
                return [], meta, "partial"
            records = []
            for row in source.execute(
                "SELECT locator,payload_json FROM extracted_record WHERE dataset_id=? AND status='ok'"
                " ORDER BY record_no LIMIT ?",
                (ds["id"], MAX_ROWS + 1),
            ):
                records.append((row["locator"], json.loads(row["payload_json"])))
            if len(records) != coverage["extracted"]:
                return [], meta, "partial"
            meta["readable_files"] = 1
            file = ExtractedFile(ds["rel_path"], ds["sha256"], records, digest(records))
            return [file], meta, "ready"

        with closing(Store(target)) as store:
            return publish(store, manifest, discover)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--legacy", required=True)
    p.add_argument("--fabric", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--snapshot", required=True, type=int)
    args = p.parse_args()
    result = project(args.legacy, args.fabric, args.manifest, args.snapshot)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if all(s["state"] == "ready" for s in result) else 4)

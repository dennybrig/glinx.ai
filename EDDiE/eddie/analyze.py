"""Inspection pipeline: run format adapters over scanned files.

Reads pending files from SQLite in bounded batches, dispatches to the
adapter registry, stores size-bounded payloads and collects entity hints.

EDD-016: all source access flows through SafeRoot (descriptor-relative,
no-follow, fd-validated); a file replaced between discovery and
inspection is refused, recorded and NEVER inspected.
EDD-018: entity hint values pass through the unified protection policy
before persistence; `value` is a protected identity key (pseudonym /
redaction / plain business identifier), `display` is a lossy label.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from .adapters import AdapterError, FileContext, get_adapter, load_builtin
from .config import ScanOptions
from .db import DataStore
from .safefile import SafeAccessError, SafeRoot
from .sensitive import (PROTECTION_VERSION, protect_identity, scrub_payload,
                        scrub_text)

INSPECT_LEVELS = ("none", "metadata", "sample")


def analyze_scan(store: DataStore, scan_id: int, opt: ScanOptions,
                 progress=None) -> dict:
    load_builtin()
    progress = progress or (lambda m: print(m, file=sys.stderr))
    scan = store.get_scan(scan_id)
    if scan is None:
        raise ValueError(f"unknown scan {scan_id}")
    root = Path(scan["source_root"])
    safe = SafeRoot(root)
    stats = {"inspected": 0, "errors": 0, "no_adapter": 0, "skipped": 0,
             "security_refused": 0, "source_changed": 0, "by_adapter": {}}
    t0 = time.monotonic()
    ent_rows: list[tuple] = []

    for frow in store.uninspected_files(scan_id):
        if opt.inspect_level == "none":
            stats["skipped"] += 1
            continue
        ctx = FileContext(path=root / frow["rel_path"],
                          rel_path=frow["rel_path"],
                          detected_type=frow["detected_type"] or "unknown",
                          size=frow["size"] or 0,
                          opt=opt,
                          safe_root=safe,
                          expected=safe.validate_row(frow))
        adapter = get_adapter(ctx)
        if adapter is None:
            payload = {"adapter": "none", "capability": "meta",
                       "note": f"no adapter for type '{ctx.detected_type}'",
                       "entity_hints": [], "issues": ["no_adapter_available"]}
            store.set_inspection(int(frow["id"]), "none", "meta",
                                 scrub_payload(payload))
            stats["no_adapter"] += 1
            continue
        try:
            payload = adapter.run(ctx)
            if opt.inspect_level == "metadata" and "metadata_only" not in payload:
                # metadata-only mode: strip deep payload, keep envelope
                payload = {k: v for k, v in payload.items()
                           if k in ("adapter", "capability", "path", "size",
                                    "issues", "entity_hints", "category_hints")}
                payload["metadata_only"] = True
            cap = payload.get("capability", adapter.capability)
            store.set_inspection(int(frow["id"]), adapter.id, cap,
                                 scrub_payload(payload))
            stats["inspected"] += 1
            aid = adapter.id
            stats["by_adapter"][aid] = stats["by_adapter"].get(aid, 0) + 1
            for hint in payload.get("entity_hints", []) or []:
                etype = hint.get("etype")
                if not etype:
                    continue
                column = str(hint.get("column", ""))[:128]
                for val in (hint.get("values") or [None])[:50]:
                    raw = str(val)[:128]
                    kind, stored, display = protect_identity(
                        raw, column=column, etype=etype)
                    ent_rows.append(
                        (scan_id, etype, stored, int(frow["id"]),
                         json.dumps({"column": column,
                                     "display": display,
                                     "protection": kind,
                                     "protection_version":
                                         PROTECTION_VERSION},
                                    default=str),
                         kind, display))
        except SafeAccessError as e:
            # EDD-016: replacement / symlink substitution / special file
            # discovered at use time. Record as security evidence; do
            # not read, do not derive anything.
            payload = {"adapter": adapter.id, "capability": "error",
                       "error": f"safe_access: {e.kind}",
                       "entity_hints": [],
                       "issues": [f"safe_access:{e.kind}"]}
            store.set_inspection(int(frow["id"]), adapter.id, "error",
                                 scrub_payload(payload))
            store.log_event(scan_id, "warn", "safe_access_refused",
                            f"{frow['rel_path']}: {e.kind}"[:500])
            stats["errors"] += 1
            stats["security_refused"] += 1
            if e.kind == "source_changed":
                stats["source_changed"] += 1
        except AdapterError as e:
            payload = {"adapter": adapter.id, "capability": "error",
                       "error": str(e)[:400], "entity_hints": [],
                       "issues": [f"adapter_error: {str(e)[:300]}"]}
            store.set_inspection(int(frow["id"]), adapter.id, "error",
                                 scrub_payload(payload))
            stats["errors"] += 1
        except MemoryError:
            store.log_event(scan_id, "error", "memory_pressure",
                            f"memory pressure inspecting {frow['rel_path']}")
            raise
        except Exception as e:  # noqa: BLE001 - one bad file must not stop scan
            payload = {"adapter": adapter.id, "capability": "error",
                       "error": f"unexpected: {type(e).__name__}: {e}"[:400],
                       "entity_hints": [],
                       "issues": ["unexpected_adapter_error"]}
            store.set_inspection(int(frow["id"]), adapter.id, "error",
                                 scrub_payload(payload))
            # exception messages can carry source content: scrub before log
            store.log_event(scan_id, "error", "adapter_crash",
                            scrub_text(f"{frow['rel_path']}: "
                                       f"{type(e).__name__}: {e}")[:500])
            stats["errors"] += 1
        if (stats["inspected"] + stats["errors"]) % 200 == 0:
            progress(f"[eddie] inspected {stats['inspected']} files "
                     f"({stats['errors']} errors)")
    if ent_rows:
        store.add_entities(ent_rows[:20000])
    dt = time.monotonic() - t0
    stats["seconds"] = round(dt, 2)
    progress(f"[eddie] inspection done: {stats['inspected']} inspected, "
             f"{stats['errors']} errors, {stats['no_adapter']} without adapter "
             f"in {dt:.1f}s")
    return stats

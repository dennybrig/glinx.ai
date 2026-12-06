"""Ontology loading + validation (SOP-004)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ONTOLOGY_PATH = Path(__file__).resolve().parents[2] / "schema" / "glinx_enterprise_ontology_v1.json"


class OntologyError(Exception):
    pass


def load_ontology(path: Path | None = None) -> dict:
    onto = json.loads((path or ONTOLOGY_PATH).read_text(encoding="utf-8"))
    validate_ontology(onto)
    return onto


def validate_ontology(onto: dict) -> list[str]:
    """Structural validation; raises OntologyError on any violation."""
    errs: list[str] = []
    ents = onto.get("entity_types", {})
    if not ents:
        errs.append("no entity_types")
    for name, spec in ents.items():
        parent = spec.get("parent")
        if parent is not None and parent not in ents:
            errs.append(f"entity {name}: unknown parent {parent!r}")
    for rname, r in onto.get("relationship_types", {}).items():
        for side in ("src", "dst"):
            t = r[side]
            if t != "any" and t not in ents:
                errs.append(f"relationship {rname}: unknown {side} type {t!r}")
        card = r.get("cardinality", "N:M")
        if card not in ("1:1", "1:N", "N:1", "N:M"):
            errs.append(f"relationship {rname}: bad cardinality {card!r}")
    # cycle check on parent hierarchy
    for name in ents:
        seen = set()
        cur = name
        while cur is not None:
            if cur in seen:
                errs.append(f"parent cycle at {name}")
                break
            seen.add(cur)
            cur = ents.get(cur, {}).get("parent")
    if errs:
        raise OntologyError("; ".join(errs))
    return errs


def ancestors(onto: dict, etype: str) -> list[str]:
    out, cur = [], etype
    while cur:
        out.append(cur)
        cur = onto["entity_types"].get(cur, {}).get("parent")
    return out


def effective_attributes(onto: dict, etype: str) -> dict:
    attrs: dict = {}
    for t in reversed(ancestors(onto, etype)):
        attrs.update(onto["entity_types"][t].get("attributes", {}))
    return attrs


def is_type_of(onto: dict, etype: str, ancestor: str) -> bool:
    return ancestor in ancestors(onto, etype)


def register_ontology(store, onto: dict, path: str = ""):
    digest = hashlib.sha256(json.dumps(onto, sort_keys=True).encode()).hexdigest()
    with store.con:
        store.con.execute(
            "INSERT OR IGNORE INTO ontology(name,version,digest,loaded_at,path)"
            " VALUES(?,?,?,?,?)",
            (onto["name"], onto["version"], digest, store.now(), path))

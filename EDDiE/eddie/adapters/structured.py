"""JSON / JSONL / XML inspection (bounded, no external entity resolution)."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import Counter

from . import Adapter, AdapterError, FileContext
from .tabular import infer_type


def _py_type_name(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "unknown"


class JsonAdapter(Adapter):
    id = "json"
    types = frozenset({"json"})
    capability = "full"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        if ctx.size > ctx.opt.json_parse_limit:
            text, enc = ctx.text_head(4096)
            return {"top_type": "unknown", "parsed": False,
                    "note": "file exceeds json_parse_limit; head-only",
                    "head": text[:512], "encoding": enc, "issues": issues}
        raw = ctx.head(min(ctx.size, ctx.opt.json_parse_limit, 32 * 1024 * 1024))
        from ..util import decode_bytes
        text, enc = decode_bytes(raw)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise AdapterError(f"invalid JSON at line {e.lineno} col {e.colno}")
        payload: dict = {"parsed": True, "encoding": enc, "issues": issues,
                         "entity_hints": []}
        if isinstance(data, dict):
            payload["top_type"] = "object"
            payload["keys"] = list(data.keys())[:200]
            payload["keys_truncated"] = len(data) > 200
            payload["nested_types"] = {k: _py_type_name(v)
                                       for k, v in list(data.items())[:200]}
        elif isinstance(data, list):
            payload["top_type"] = "array"
            payload["length"] = len(data)
            objs = [d for d in data[:ctx.opt.sample_rows] if isinstance(d, dict)]
            if objs:
                keys: list[str] = []
                seen = set()
                for o in objs:
                    for k in o:
                        if k not in seen:
                            seen.add(k)
                            keys.append(k)
                payload["record_keys"] = keys[:200]
                payload["field_types"] = {
                    k: _py_type_name(o.get(k)) for o in objs[:1] for k in keys[:200]}
            else:
                payload["element_types"] = list(
                    Counter(_py_type_name(d) for d in data[:ctx.opt.sample_rows]))
        else:
            payload["top_type"] = _py_type_name(data)
        return payload


class JsonlAdapter(Adapter):
    id = "jsonl"
    types = frozenset({"jsonl"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        lines = 0
        parsed = 0
        bad = 0
        keys: list[str] = []
        seen = set()
        field_types: dict[str, Counter] = {}
        for chunk in ctx.iter_bytes(ctx.opt.sample_bytes * 8):
            for line in chunk.split(b"\n"):
                line = line.strip()
                if not line:
                    continue
                lines += 1
                try:
                    obj = json.loads(line)
                    parsed += 1
                    if isinstance(obj, dict):
                        for k, v in obj.items():
                            if k not in seen:
                                seen.add(k)
                                keys.append(k)
                            field_types.setdefault(k, Counter())[_py_type_name(v)] += 1
                except json.JSONDecodeError:
                    bad += 1
            if lines >= ctx.opt.sample_rows * 10:
                issues.append("sample_truncated")
                break
        if ctx.size > 0 and parsed == 0:
            raise AdapterError("no valid JSONL records in sample")
        if bad:
            issues.append(f"invalid_lines_in_sample: {bad}")
        return {"sampled_lines": lines, "parsed": parsed,
                "keys": keys[:200],
                "field_types": {k: dict(c) for k, c in list(field_types.items())[:200]},
                "entity_hints": [], "issues": issues}


class XmlAdapter(Adapter):
    id = "xml"
    types = frozenset({"xml"})
    capability = "partial"

    def inspect(self, ctx: FileContext) -> dict:
        issues: list[str] = []
        count = 0
        root = None
        tags: Counter = Counter()
        attrs: Counter = Counter()
        namespaces: set[str] = set()
        capped = False
        try:
            for ev, el in ET.iterparse(ctx.open_ro(), events=("start", "end")):
                if ev == "start":
                    if root is None:
                        root = el.tag
                    if count == 0 and el.text is None:
                        pass
                else:
                    count += 1
                    tag = el.tag.split("}")[-1]
                    uri = el.tag.split("}")[0][1:] if "}" in el.tag else ""
                    if uri:
                        namespaces.add(uri)
                    tags[tag] += 1
                    for a in el.keys():
                        attrs[a.split("}")[-1]] += 1
                    el.clear()
                    if count >= 50_000:
                        capped = True
                        break
        except ET.ParseError as e:
            raise AdapterError(f"invalid XML at line {getattr(e, 'line', '?')}")
        if capped:
            issues.append("element_count_truncated_at_50000")
        return {"root_element": root,
                "element_count": count,
                "element_count_truncated": capped,
                "namespaces": sorted(namespaces)[:20],
                "top_elements": tags.most_common(50),
                "attribute_names": [a for a, _ in attrs.most_common(100)],
                "entity_hints": [], "issues": issues}

"""CD5-004: closed set-algebra engine over UPSTREAM PLAN RESULTS.

Pure, deterministic, side-effect-free local operations — no transport,
no fabric access. Values are governed plan data (lists/dicts already
validated upstream); the output is always
{"value": [...], "count": n, "method": "..."} with the value list
deduplicated and DETERMINISTICALLY SORTED (stable answers).

Paths support '*' as an iteration wildcard:
  "results.*.doc_mentions.*.source_id"
walks lists and dicts alike; a missing branch yields nothing (silence =
absence, never None entries).

`where` is a flat equality filter applied to the CONTAINER dict that
holds the final field (e.g. {"etype": "Supplier"} keeps only supplier
mentions). Anything unverifiable is simply not collected.
"""
from __future__ import annotations

MAX_ITEMS = 200


class SetOpError(ValueError):
    pass


def _expand(obj, segs):
    """Yield every node reachable along segs ('*' iterates a list)."""
    if not segs:
        yield obj
        return
    seg, rest = segs[0], segs[1:]
    if seg == "*":
        if isinstance(obj, list):
            for it in obj:
                yield from _expand(it, rest)
        elif isinstance(obj, dict):
            for it in obj.values():
                yield from _expand(it, rest)
        return
    if isinstance(obj, dict) and seg in obj:
        yield from _expand(obj[seg], rest)


def _field_of(container, field: str, where: dict | None):
    if not isinstance(container, dict):
        return None
    if where:
        for k, v in where.items():
            if str(container.get(k)).lower() != str(v).lower():
                return None
    v = container.get(field)
    return v if isinstance(v, (str, int)) and str(v) else None


def _parse_where(where):
    """`where` arrives as flat "key=value" strings (validator allows
    only scalars and {'from': ...} dicts inside step args)."""
    out: dict[str, str] = {}
    if not where:
        return out
    if isinstance(where, dict):
        return {str(k): str(v) for k, v in where.items()}
    for item in where:
        s = str(item)
        if "=" not in s:
            raise SetOpError(f"where item must be 'key=value': {s!r}")
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _collect_values(obj, path: str, where: dict):
    segs = [s for s in str(path).split(".") if s]
    if not segs:
        raise SetOpError("path must not be empty")
    field = segs[-1]
    walk = segs[:-1] or ["*"]
    out = []
    for node in _expand(obj, walk):
        v = _field_of(node, field, where)
        if v is not None:
            out.append(str(v))
    return out


def collect(sets: list | None = None, data=None, path: str = "",
            where: list | None = None, limit: int = MAX_ITEMS, **_):
    """Project one field out of one or several upstream results."""
    sources = []
    if data is not None:
        sources.append(data)
    for s in sets or []:
        if s is not None:
            sources.append(s)
    w = _parse_where(where)
    vals: list[str] = []
    seen: set[str] = set()
    for src in sources:
        for v in _collect_values(src, path, w):
            if v not in seen:
                seen.add(v)
                vals.append(v)
    vals = sorted(vals)[: max(1, int(limit))]
    return {"value": vals, "count": len(vals),
            "method": f"collect(path={path!r}, where={sorted(w.items())}, "
                      f"deduped+sorted)"}


def intersect(left=None, right=None, limit: int = MAX_ITEMS, **_):
    a = [str(x) for x in (left or [])]
    b = {str(x) for x in (right or [])}
    vals = sorted({x for x in a if x in b})[: max(1, int(limit))]
    return {"value": vals, "count": len(vals),
            "method": "set intersection (deduped, sorted); empty means "
                      "NO item appears in both inputs — it does not "
                      "prove the sources are unrelated"}


def difference(left=None, right=None, limit: int = MAX_ITEMS, **_):
    a = [str(x) for x in (left or [])]
    b = {str(x) for x in (right or [])}
    vals = sorted({x for x in a if x not in b})[: max(1, int(limit))]
    return {"value": vals, "count": len(vals),
            "method": "set difference left \\ right (deduped, sorted)"}


def union(left=None, right=None, limit: int = MAX_ITEMS, **_):
    vals = sorted({str(x) for x in (left or [])}
                  | {str(x) for x in (right or [])})[: max(1, int(limit))]
    return {"value": vals, "count": len(vals),
            "method": "set union (deduped, sorted)"}


def passthrough(items=None, **_):
    """Static list into the step-result chain (for governed foreach
    sources built from validated plan args, e.g. a referenced-product
    group recalled from conversation state). Order PRESERVED
    (salience/recency order of the reference), duplicates dropped."""
    vals: list[str] = []
    seen: set[str] = set()
    for v in items or []:
        s = str(v)
        if s not in seen:
            seen.add(s)
            vals.append(s)
    return {"value": vals, "count": len(vals),
            "method": "passthrough (reference order preserved, "
                      "duplicates dropped)"}


SET_OPS = {
    "collect": collect,
    "intersect": intersect,
    "difference": difference,
    "union": union,
    "passthrough": passthrough,
}

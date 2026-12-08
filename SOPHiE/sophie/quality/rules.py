"""Enterprise data-quality intelligence (CD4-006).

Deterministic, versioned rules over the fabric's OWN persisted
knowledge (facts, entities, relationships, evidence, datasets,
registry). A finding never modifies source data; unfamiliar information
is never called incorrect without a rule and evidence. Findings are
idempotent per (enterprise, rule@version, dataset, record) so repeated
assessments cannot spam duplicates within a generation.

Rule registry is CODE (versioned with the software); the dq_rule table
is the runtime view (seeded on assess) and the place where rules are
enabled/disabled per fabric — configuration, not redefinition.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timezone

from ..storage.db import Store  # type: ignore  # noqa: F401 (typing only)

SEVERITIES = ("info", "low", "medium", "high")
CAP = 50


def _fid(ent, rule, ver, dataset, record):
    canon = f"{ent}|{rule}|{ver}|{dataset or ''}|{record or ''}"
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- rules
def _orphan_relationship(store, ent, p):
    """Entities of p['etype'] with NO outgoing relationship p['rel_type']."""
    rows = store.con.execute(
        "SELECT e.id, e.canonical_key FROM entity e WHERE"
        " e.enterprise_id=? AND e.etype=? AND NOT EXISTS"
        " (SELECT 1 FROM relationship r WHERE r.src_entity=e.id"
        "  AND r.rel_type=? AND r.enterprise_id=?) ORDER BY e.id",
        (ent, p["etype"], p["rel_type"], ent)).fetchall()
    return [{"rule": "orphan_relationship", "dataset": None,
             "record": r["canonical_key"],
             "severity": p["severity"],
             "evidence": {"entity_id": r["id"],
                          "canonical_key": r["canonical_key"],
                          "missing_relationship": p["rel_type"],
                          "business_implication":
                              p.get("implication",
                                    f"{p['etype']} cannot be attributed"
                                    " downstream")}}
            for r in rows]


def _null_empty_fact(store, ent, p):
    rows = store.con.execute(
        "SELECT e.etype, f.attr, COUNT(*) n FROM fact f JOIN entity e"
        " ON e.id=f.entity_id WHERE f.enterprise_id=? AND e.etype=?"
        " AND f.attr=? AND f.status='current' AND f.value_status IN"
        " ('null','empty','missing') GROUP BY 1,2",
        (ent, p["etype"], p["attr"])).fetchall()
    return [{"rule": "null_empty_fact", "dataset": None,
             "record": f"{r['etype']}.{r['attr']}",
             "severity": p["severity"],
             "evidence": {"etype": r["etype"], "attr": r["attr"],
                          "affected_facts": r["n"],
                          "suggested_investigation":
                              "confirm whether values are truly absent"
                              " or extraction lost them"}}
            for r in rows if r["n"] > 0]


def _duplicate_records(store, ent, p):
    rows = store.con.execute(
        "SELECT d.rel_path, er.row_hash, COUNT(*) n FROM"
        " extracted_record er JOIN dataset d ON d.id=er.dataset_id"
        " WHERE er.status='ok' GROUP BY er.dataset_id, er.row_hash"
        " HAVING n>1 ORDER BY n DESC LIMIT ?", (CAP,)).fetchall()
    return [{"rule": "duplicate_records", "dataset": r["rel_path"],
             "record": f"row_hash:{r['row_hash'][:12]}",
             "severity": p["severity"],
             "evidence": {"rel_path": r["rel_path"],
                          "row_hash": r["row_hash"],
                          "copies": r["n"],
                          "business_implication":
                              "identical rows may double-count totals"}}
            for r in rows]


def _empty_dataset(store, ent, p):
    rows = store.con.execute(
        "SELECT d.id, d.rel_path FROM dataset d WHERE d.status='ok'"
        " AND NOT EXISTS (SELECT 1 FROM extracted_record er"
        "  WHERE er.dataset_id=d.id) ORDER BY d.rel_path").fetchall()
    return [{"rule": "empty_dataset", "dataset": r["rel_path"],
             "record": None, "severity": p["severity"],
             "evidence": {"rel_path": r["rel_path"],
                          "business_implication":
                              "declared-ok dataset contributed nothing"}}
            for r in rows]


def _mixed_currency(store, ent, p):
    rows = store.con.execute(
        "SELECT e.etype, f.attr, f.currency, COUNT(*) n FROM fact f"
        " JOIN entity e ON e.id=f.entity_id WHERE f.enterprise_id=?"
        " AND e.etype=? AND f.attr=? AND f.status='current'"
        " AND f.currency IS NOT NULL AND f.currency != ''"
        " GROUP BY 1,2,3", (ent, p["etype"], p["attr"])).fetchall()
    by_key: dict = {}
    for r in rows:
        by_key.setdefault((r["etype"], r["attr"]), []).append(
            (r["currency"], r["n"]))
    return [{"rule": "mixed_currency", "dataset": None,
             "record": f"{k[0]}.{k[1]}", "severity": p["severity"],
             "evidence": {"etype": k[0], "attr": k[1],
                          "currencies": [{"code": c, "facts": n}
                                         for c, n in v],
                          "business_implication":
                              "aggregates over mixed currencies are"
                              " unreliable without conversion"}}
            for k, v in sorted(by_key.items()) if len(v) > 1]


def _stale_source(store, ent, p):
    from ..sources import registry
    days = {"daily": 1, "weekly": 7, "monthly": 30}
    out = []
    for s in registry.list_sources(store, ent):
        freq = (s.get("refresh_frequency") or "").lower()
        window = next((d for k, d in days.items() if k in freq), None)
        stamp = s.get("last_sync_at") or s.get("last_observed_at")
        if window is None or not stamp:
            continue            # not configured -> NO unfounded claim
        try:
            last = datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
        age = (datetime.now(timezone.utc).replace(tzinfo=None)
               - last).days
        if age > window * p.get("factor", 2):
            out.append({"rule": "stale_source", "dataset": None,
                        "record": s["source_key"],
                        "severity": p["severity"],
                        "evidence": {"source_key": s["source_key"],
                                     "refresh_frequency": freq,
                                     "last_sync_at": stamp,
                                     "age_days": age,
                                     "expectation_days":
                                         window * p.get("factor", 2),
                                     "business_implication":
                                         "answers built on this source"
                                         " may lag reality"}})
    return out


def _unresolved_conflicts(store, ent, p):
    rows = store.con.execute(
        "SELECT cr.entity_id, cr.attr, e.canonical_key FROM"
        " conflict_resolution cr JOIN entity e ON e.id=cr.entity_id"
        " WHERE cr.enterprise_id=? AND cr.resolved=0 ORDER BY cr.id"
        " LIMIT ?", (ent, CAP)).fetchall()
    return [{"rule": "unresolved_conflict", "dataset": None,
             "record": f"{r['canonical_key']}.{r['attr']}",
             "severity": p["severity"],
             "evidence": {"entity_id": r["entity_id"],
                          "canonical_key": r["canonical_key"],
                          "attr": r["attr"],
                          "business_implication":
                              "sources disagree; no trustworthy value"
                              " until governed"}}
            for r in rows]


def _suspicious_count_change(store, ent, p):
    rows = store.con.execute(
        "SELECT d.rel_path, d.id, COUNT(er.id) n FROM dataset d"
        " LEFT JOIN extracted_record er ON er.dataset_id=d.id"
        " GROUP BY d.id ORDER BY d.rel_path, d.id").fetchall()
    by_path: dict = {}
    for r in rows:
        by_path.setdefault(r["rel_path"], []).append((r["id"], r["n"]))
    out = []
    thr = float(p.get("threshold", 0.5))
    for rel, seq in sorted(by_path.items()):
        if len(seq) < 2:
            continue
        prev_n = seq[-2][1]
        curr_n = seq[-1][1]
        if prev_n > 0 and abs(curr_n - prev_n) / prev_n > thr:
            out.append({"rule": "suspicious_count_change",
                        "dataset": rel, "record": None,
                        "severity": p["severity"],
                        "evidence": {"rel_path": rel,
                                     "previous_rows": prev_n,
                                     "current_rows": curr_n,
                                     "threshold": thr,
                                     "note": "change may be legitimate"
                                             " (real growth); flag for"
                                             " confirmation"}})
    return out


def _invalid_date(store, ent, p):
    rows = store.con.execute(
        "SELECT e.canonical_key, f.attr, f.value_json FROM fact f"
        " JOIN entity e ON e.id=f.entity_id WHERE f.enterprise_id=?"
        " AND f.status='current' AND f.attr LIKE '%_date' AND"
        " f.value_type='date' ORDER BY f.id LIMIT 5000",
        (ent,)).fetchall()
    bad = []
    for r in rows:
        v = json.loads(r["value_json"])
        if v in (None, "", "null"):
            continue
        try:
            datetime.strptime(str(v)[:10], "%Y-%m-%d")
        except ValueError:
            bad.append({"rule": "invalid_date", "dataset": None,
                        "record": f"{r['canonical_key']}.{r['attr']}",
                        "severity": p["severity"],
                        "evidence": {"canonical_key":
                                     r["canonical_key"],
                                     "attr": r["attr"],
                                     "observed_value": str(v)[:40]}})
            if len(bad) >= CAP:
                break
    return bad


# rule_id -> (version, description, default params, check)
RULES: dict[str, tuple[int, str, dict, Callable[..., list]]] = {
    "orphan_relationship": (1, "entity without a required outgoing"
                            " relationship",
                            {"severity": "medium"}, _orphan_relationship),
    "null_empty_fact": (1, "current fact whose value is null/empty/"
                           "missing", {"severity": "low"},
     _null_empty_fact),
    "duplicate_records": (1, "identical extracted rows within one"
                             " dataset", {"severity": "medium"},
                          _duplicate_records),
    "empty_dataset": (1, "dataset marked ok but extracted nothing",
                      {"severity": "medium"}, _empty_dataset),
    "mixed_currency": (1, "same entity attribute carries multiple"
                          " currencies", {"severity": "high"},
                       _mixed_currency),
    "stale_source": (1, "registered source silent beyond refresh"
                        " expectation", {"severity": "medium"},
                     _stale_source),
    "unresolved_conflict": (1, "conflicting assertions awaiting"
                               " governance", {"severity": "high"},
                            _unresolved_conflicts),
    "suspicious_count_change": (1, "row count swing between snapshot"
                                   " deliveries", {"severity": "medium"},
                                _suspicious_count_change),
    "invalid_date": (1, "date-typed value unparsable as ISO date",
                     {"severity": "medium"}, _invalid_date),
}

# Concrete instantiations evaluated by default (params carry the
# subject of each rule; the rule itself stays generic + reusable).
DEFAULT_INSTANCES = [
    ("orphan_relationship", {"etype": "PurchaseOrder",
                             "rel_type": "PO_PLACED_WITH",
                             "implication": "purchasing record has no"
                             " identifiable supplier",
                             "severity": "high"}),
    ("orphan_relationship", {"etype": "SalesOrder",
                             "rel_type": "PLACED",
                             "implication": "sales order has no"
                             " identifiable customer",
                             "severity": "high"}),
    ("orphan_relationship", {"etype": "Invoice",
                             "rel_type": "INVOICE_FOR_ORDER",
                             "implication": "invoice cannot be matched"
                             " to an order",
                             "severity": "medium"}),
    ("null_empty_fact", {"etype": "Customer", "attr": "city",
                         "severity": "low"}),
    ("mixed_currency", {"etype": "SalesOrder", "attr": "amount_total",
                        "severity": "high"}),
    ("mixed_currency", {"etype": "PurchaseOrder",
                        "attr": "amount_total", "severity": "high"}),
    ("duplicate_records", {"severity": "medium"}),
    ("empty_dataset", {"severity": "medium"}),
    ("stale_source", {"severity": "medium", "factor": 2}),
    ("unresolved_conflict", {"severity": "high"}),
    ("suspicious_count_change", {"severity": "medium",
                                 "threshold": 0.5}),
    ("invalid_date", {"severity": "medium"}),
]


def _seed_rules(store):
    now = _now()
    with store.con:
        for rid, (ver, desc, params, _fn) in RULES.items():
            cur = store.con.execute(
                "SELECT enabled FROM dq_rule WHERE rule_id=? AND"
                " version=?", (rid, ver)).fetchone()
            if cur is None:
                store.con.execute(
                    "INSERT INTO dq_rule(rule_id,version,description,"
                    "params_json,enabled,updated_at) VALUES(?,?,?,?,1,?)",
                    (rid, ver, desc, json.dumps(params), now))


def assess(store, ent: str, *, rule_id: str | None = None) -> dict:
    """Evaluate enabled rule instances; upsert findings idempotently."""
    _seed_rules(store)
    enabled = {r["rule_id"]: r for r in store.con.execute(
        "SELECT rule_id, enabled FROM dq_rule").fetchall()}
    gen = store.con.execute(
        "SELECT COALESCE(MAX(generation),0) FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()[0]
    now = _now()
    findings = []
    skipped = []
    for rid, params in DEFAULT_INSTANCES:
        if rule_id and rid != rule_id:
            continue
        ver, _desc, _dp, fn = RULES[rid]
        if enabled.get(rid) and not enabled[rid]["enabled"]:
            skipped.append(rid)
            continue
        merged = dict(params)
        findings.extend(fn(store, ent, merged) or [])
    new = 0
    with store.con:
        for f in findings:
            fid = _fid(ent, f["rule"], RULES[f["rule"]][0],
                       f.get("dataset"), f.get("record"))
            cur = store.con.execute(
                "SELECT 1 FROM dq_finding WHERE finding_id=?",
                (fid,)).fetchone()
            if cur is None:
                store.con.execute(
                    "INSERT INTO dq_finding(finding_id,enterprise_id,"
                    "rule_id,rule_version,source_dataset,record_ref,"
                    "severity,evidence_json,generation,detected_at,"
                    "status) VALUES(?,?,?,?,?,?,?,?,?,?,'open')",
                    (fid, ent, f["rule"], RULES[f["rule"]][0],
                     f.get("dataset"), f.get("record"), f["severity"],
                     json.dumps(f["evidence"], ensure_ascii=False,
                                default=str), gen, now))
                new += 1
    by_rule: dict = {}
    by_sev: dict = {}
    for f in findings:
        by_rule[f["rule"]] = by_rule.get(f["rule"], 0) + 1
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
    return {"assessed": [i[0] for i in DEFAULT_INSTANCES
                         if not rule_id or i[0] == rule_id],
            "skipped_disabled": sorted(set(skipped)),
            "findings_total": len(findings), "findings_new": new,
            "by_rule": by_rule, "by_severity": by_sev,
            "generation": gen,
            "limitations": ["findings never modify source data",
                            "unfamiliar values are not classified as"
                            " incorrect without a rule",
                            "findings are idempotent per rule+target;"
                            " resolution is an explicit human action"]}


def findings(store, ent: str, *, status: str | None = None,
             rule_id: str | None = None,
             severity: str | None = None, limit: int = 50) -> dict:
    q = ("SELECT * FROM dq_finding WHERE enterprise_id=?")
    a: list = [ent]
    for col, val in (("status", status), ("rule_id", rule_id),
                     ("severity", severity)):
        if val:
            q += f" AND {col}=?"
            a.append(val)
    q += " ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium'"\
         " THEN 1 WHEN 'low' THEN 2 ELSE 3 END, detected_at LIMIT ?"
    a.append(max(1, min(int(limit), 500)))
    rows = store.con.execute(q, a).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["evidence"] = json.loads(d.pop("evidence_json"))
        out.append(d)
    return {"findings": out, "count": len(out)}


def set_status(store, ent: str, finding_id: str, status: str, *,
               actor: str, note: str | None = None) -> dict:
    if status not in ("open", "acknowledged", "resolved", "dismissed"):
        raise ValueError("status must be open|acknowledged|resolved|"
                         "dismissed")
    if not (isinstance(actor, str) and actor.strip()):
        raise ValueError("actor is mandatory")
    r = store.con.execute("SELECT 1 FROM dq_finding WHERE finding_id=?"
                          " AND enterprise_id=?",
                          (finding_id, ent)).fetchone()
    if r is None:
        return {"ok": False, "refusal": "finding not found"}
    with store.con:
        store.con.execute(
            "UPDATE dq_finding SET status=?, resolution_note=?,"
            " resolved_at=? WHERE finding_id=?",
            (status, note, _now() if status in ("resolved",
                                                "dismissed") else None,
             finding_id))
    return {"ok": True, "finding_id": finding_id, "status": status,
            "actor": actor.strip()}


def summary(store, ent: str) -> dict:
    rows = store.con.execute(
        "SELECT rule_id, severity, status, COUNT(*) n FROM dq_finding"
        " WHERE enterprise_id=? GROUP BY 1,2,3 ORDER BY 1",
        (ent,)).fetchall()
    gen = store.con.execute(
        "SELECT COALESCE(MAX(generation),0) FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()[0]
    return {"by_rule": [{"rule_id": r["rule_id"],
                         "severity": r["severity"],
                         "status": r["status"], "count": r["n"]}
                        for r in rows],
            "open_total": sum(r["n"] for r in rows
                              if r["status"] == "open"),
            "generation": gen,
            "rules_available": sorted(RULES),
            "note": "assess must be run after sync/build; findings"
                    " reflect the generation they were detected in"}

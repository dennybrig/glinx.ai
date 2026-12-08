"""Business anomaly & discrepancy detection (CD4-007).

Deterministic, explainable detectors that answer business questions —
distinct from CD4-006 data-quality rules (data defects) although both
persist findings in dq_finding under the "anom." rule namespace.
Every finding carries: category, severity, record-level evidence, and a
suggested investigation. An anomaly is a SIGNAL FOR HUMAN
INVESTIGATION — never a conclusion of fraud, misconduct or failure.

Categories (closed set):
  verified_discrepancy   sources demonstrably disagree (conflict ledger)
  rule_violation         business rule broken (e.g. negative quantity)
  statistical_anomaly    observed value outside deterministic band
  candidate_anomaly      weak/unconfirmed attribution signal
  incomplete_information required reference cannot be identified
  legitimate_exception   rule hit explicitly approved away (never a
                         finding; recorded in the scan report)
"""
from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import datetime, timezone

from ..quality.rules import _fid  # stable finding ids
from ..storage.db import Store  # noqa: F401 (typing)

CATEGORIES = ("verified_discrepancy", "rule_violation",
              "statistical_anomaly", "candidate_anomaly",
              "incomplete_information")
CAP = 200
EXC_META = "anomaly_exceptions"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unwrap(v):
    while isinstance(v, str) and v[:1] in ('"', "{", "["):
        try:
            v = json.loads(v)
        except ValueError:
            break
    return v


def _num(v):
    v = _unwrap(v)
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _key(store_sql_alias):
    return store_sql_alias


# record key = raw business id via confirmed alias, else canonical key
_ALIAS = ("COALESCE((SELECT MIN(a.normalized_value) FROM entity_alias"
          " a WHERE a.entity_id=e.id AND a.decision='confirmed'),"
          " e.canonical_key)")

# ------------------------------------------------------------ detectors
def det_unattributed(store, ent, p):
    out = []
    for etype, rel, subject in (
            ("SalesOrder", "PLACED", "customer"),
            ("PurchaseOrder", "PO_PLACED_WITH", "supplier"),
            ("Invoice", "INVOICE_FOR_ORDER", "order")):
        rows = store.con.execute(
            f"SELECT {_ALIAS} rec, e.id FROM entity e WHERE"
            " e.enterprise_id=? AND e.etype=? AND NOT EXISTS"
            " (SELECT 1 FROM relationship r WHERE r.src_entity=e.id"
            "  AND r.rel_type=? AND r.enterprise_id=?"
            "  AND r.status IN ('verified','candidate'))"
            " ORDER BY rec LIMIT ?", (ent, etype, rel, ent,
                                      CAP)).fetchall()
        for r in rows:
            out.append({
                "rule": "anom.unattributed_transaction",
                "category": "incomplete_information",
                "record": r["rec"], "severity": "high",
                "evidence": {
                    "entity_type": etype, "record": r["rec"],
                    "missing_reference": subject,
                    "business_implication":
                        f"transaction cannot be attributed to a"
                        f" {subject}",
                    "suggested_investigation":
                        f"identify the {subject} or correct the"
                        " reference in the source system"}})
    return out


def det_negative_value(store, ent, p):
    out = []
    for etype, attr in (("SalesOrderLine", "quantity"),
                        ("InventoryRecord", "quantity_available")):
        rows = store.con.execute(
            f"SELECT {_ALIAS} rec, f.value_json FROM fact f JOIN"
            " entity e ON e.id=f.entity_id WHERE f.enterprise_id=?"
            " AND e.etype=? AND f.attr=? AND f.status='current' AND"
            " REPLACE(f.value_json, '\"', '') GLOB '-*'"
            " ORDER BY rec LIMIT ?", (ent, etype, attr,
                                      CAP)).fetchall()
        for r in rows:
            n = _num(r["value_json"])
            if n is not None and n < 0:
                out.append({
                    "rule": "anom.negative_value",
                    "category": "rule_violation",
                    "record": r["rec"], "severity": "high",
                    "evidence": {
                        "entity_type": etype, "attr": attr,
                        "record": r["rec"], "value": n,
                        "business_implication":
                            "negative quantities distort totals and"
                            " may indicate data or process errors",
                        "suggested_investigation":
                            "confirm whether this is a legitimate"
                            " return/adjustment (register exception)"
                            " or a data error"}})
    return out


def det_conflicting_value(store, ent, p):
    rows = store.con.execute(
        f"SELECT {_ALIAS} rec, cr.attr, cr.winner_value_json FROM"
        " conflict_resolution cr JOIN entity e ON e.id=cr.entity_id"
        " WHERE cr.enterprise_id=? AND cr.resolved=0 AND cr.attr IN"
        " ('amount_total','quantity','amount_subtotal')"
        " ORDER BY rec LIMIT ?", (ent, CAP)).fetchall()
    return [{
        "rule": "anom.conflicting_value",
        "category": "verified_discrepancy",
        "record": f"{r['rec']}.{r['attr']}", "severity": "high",
        "evidence": {
            "record": r["rec"], "attr": r["attr"],
            "policy_winner": _unwrap(r["winner_value_json"]),
            "business_implication":
                "sources demonstrably disagree on this business"
                " value; aggregates using it are unsafe until"
                " governed",
            "suggested_investigation":
                " review conflict ledger and decide authoritative"
                " source"}} for r in rows]


def det_unverified_attribution(store, ent, p):
    rows = store.con.execute(
        f"SELECT {_ALIAS} rec, r.rel_type FROM relationship r JOIN"
        " entity e ON e.id=r.src_entity WHERE r.enterprise_id=?"
        " AND r.status='candidate' AND r.rel_type IN ('PLACED',"
        " 'PO_PLACED_WITH') ORDER BY rec LIMIT ?",
        (ent, CAP)).fetchall()
    return [{
        "rule": "anom.unverified_attribution",
        "category": "candidate_anomaly",
        "record": r["rec"], "severity": "medium",
        "evidence": {
            "record": r["rec"], "relationship": r["rel_type"],
            "business_implication":
                "attribution rests on a near-match candidate, not a"
                " verified identifier",
            "suggested_investigation":
                "confirm or reject the candidate in governed review"
                }
        } for r in rows]


def _months(store, ent, metric):
    """(month -> value) over current SalesOrder facts. metric:
    'count' or 'sum_amount'."""
    if metric == "count":
        rows = store.con.execute(
            "SELECT f.value_json v FROM fact f JOIN entity e ON"
            " e.id=f.entity_id WHERE f.enterprise_id=? AND"
            " e.etype='SalesOrder' AND f.attr='order_date' AND"
            " f.status='current'", (ent,)).fetchall()
        vals = [str(_unwrap(r["v"]))[:7] for r in rows
                if _unwrap(r["v"]) not in (None, "")]
        agg: dict = defaultdict(int)
        for m in vals:
            agg[m] += 1
        return dict(agg)
    pairs = store.con.execute(
        "SELECT d.value_json d, a.value_json a FROM fact d JOIN"
        " entity e ON e.id=d.entity_id JOIN fact a ON"
        " a.entity_id=e.id AND a.attr='amount_total' AND"
        " a.status='current' WHERE d.enterprise_id=? AND"
        " e.etype='SalesOrder' AND d.attr='order_date' AND"
        " d.status='current'", (ent,)).fetchall()
    agg = defaultdict(float)
    for r in pairs:
        m = str(_unwrap(r["d"]))[:7]
        n = _num(r["a"])
        if len(m) == 7 and n is not None:
            agg[m] += n
    return dict(agg)


def _swings(series, *, factor, window, min_baseline, unit):
    months = sorted(series)
    out = []
    for i, m in enumerate(months):
        prev = months[max(0, i - window):i]
        if len(prev) < min_baseline or not prev:
            continue
        base = sum(series[p] for p in prev) / len(prev)
        cur = series[m]
        if base <= 0:
            continue
        ratio = cur / base
        if ratio > factor or ratio < 1.0 / factor:
            out.append((m, cur, base, ratio))
    return out


def det_volume_swing(store, ent, p):
    series = _months(store, ent, "count")
    flagged = _swings(series, factor=float(p.get("factor", 2.5)),
                      window=int(p.get("window", 3)),
                      min_baseline=int(p.get("min_baseline", 3)),
                      unit="orders")
    return [{
        "rule": "anom.order_volume_swing",
        "category": "statistical_anomaly",
        "record": f"SalesOrder/{m}", "severity": "medium",
        "evidence": {
            "month": m, "orders": cur,
            "trailing_mean_orders": round(base, 2), "ratio":
                round(ratio, 2), "threshold_factor": p.get("factor",
                                                           2.5),
            "business_implication":
                "monthly order volume deviates from its trailing"
                " band",
            "suggested_investigation":
                "volume change may be legitimate (seasonality,"
                " promotions); confirm with the business"}
        } for m, cur, base, ratio in flagged]


def det_value_swing(store, ent, p):
    series = _months(store, ent, "sum_amount")
    flagged = _swings(series, factor=float(p.get("factor", 3.0)),
                      window=int(p.get("window", 3)),
                      min_baseline=int(p.get("min_baseline", 3)),
                      unit="value")
    return [{
        "rule": "anom.order_value_swing",
        "category": "statistical_anomaly",
        "record": f"SalesOrder/{m}", "severity": "medium",
        "evidence": {
            "month": m, "total_value": round(cur, 2),
            "trailing_mean_value": round(base, 2),
            "ratio": round(ratio, 2),
            "threshold_factor": p.get("factor", 3.0),
            "business_implication":
                "monthly order value deviates from its trailing"
                " band",
            "suggested_investigation":
                "large orders can be legitimate; verify before"
                " escalating"}
        } for m, cur, base, ratio in flagged]


RULES: dict = {
    "anom.unattributed_transaction": (
        1, "transaction whose supplier/customer/order reference"
        " cannot be identified", {}, det_unattributed),
    "anom.negative_value": (
        1, "negative business quantity", {}, det_negative_value),
    "anom.conflicting_value": (
        1, "unresolved source disagreement on a business value",
        {}, det_conflicting_value),
    "anom.unverified_attribution": (
        1, "attribution resting on an unconfirmed candidate",
        {}, det_unverified_attribution),
    "anom.order_volume_swing": (
        1, "monthly order volume outside trailing band",
        {"factor": 2.5, "window": 3, "min_baseline": 3},
        det_volume_swing),
    "anom.order_value_swing": (
        1, "monthly order value outside trailing band",
        {"factor": 3.0, "window": 3, "min_baseline": 3},
        det_value_swing),
}


# ------------------------------------------------------------ exceptions
def _exceptions(store, ent: str) -> list[dict]:
    """Enterprise-scoped view. Entries written before enterprise
    scoping existed carry no 'ent' field; they are NEVER applied to
    any enterprise (cross-tenant suppression would be a governance
    failure) and their presence is disclosed by scan()."""
    raw = store.get_meta(EXC_META)
    items = json.loads(raw) if raw else []
    return [e for e in items if e.get("ent") == ent]


def _legacy_exception_count(store) -> int:
    raw = store.get_meta(EXC_META)
    items = json.loads(raw) if raw else []
    return sum(1 for e in items if not e.get("ent"))


def add_exception(store, ent: str, rule: str, record: str, *,
                  reason: str, approved_by: str) -> dict:
    if not rule.startswith("anom."):
        raise ValueError("rule must be an anomaly rule (anom.*)")
    if not (reason or "").strip() or not (approved_by or "").strip():
        raise ValueError("legitimate exceptions require a reason and"
                         " an accountable approver")
    raw = store.get_meta(EXC_META)
    exc = json.loads(raw) if raw else []
    item = {"ent": ent, "rule": rule, "record": record,
            "reason": reason.strip(),
            "approved_by": approved_by.strip(),
            "approved_at": _now()}
    exc = [e for e in exc
           if not (e.get("ent") == ent and e["rule"] == rule
                   and e["record"] == record)]
    exc.append(item)
    with store.con:
        store.set_meta(EXC_META, json.dumps(exc))
    return {"ok": True, "exception": item}


def remove_exception(store, ent: str, rule: str, record: str) -> dict:
    raw = store.get_meta(EXC_META)
    exc = json.loads(raw) if raw else []
    keep = [e for e in exc
            if not (e.get("ent") == ent and e["rule"] == rule
                    and e["record"] == record)]
    with store.con:
        store.set_meta(EXC_META, json.dumps(keep))
    return {"ok": True, "removed": len(exc) - len(keep)}


def list_exceptions(store, ent: str) -> dict:
    legacy = _legacy_exception_count(store)
    out = {"exceptions": _exceptions(store, ent),
           "note": "legitimate business exceptions approved for"
                   " suppression; every suppression is explicit,"
                   " reasoned and attributable; scoped to this"
                   " enterprise"}
    if legacy:
        out["limitations"] = [
            f"{legacy} legacy exception record(s) predate enterprise"
            " scoping and are applied to NO enterprise (disclosed,"
            " not silently honored)"]
    return out


# ------------------------------------------------------------ scan
def scan(store, ent: str, *, rule: str | None = None) -> dict:
    exc = {(e["rule"], e["record"]) for e in _exceptions(store, ent)}
    exc_items = {(e["rule"], e["record"]): e
                 for e in _exceptions(store, ent)}
    n_legacy = _legacy_exception_count(store)
    gen = store.con.execute(
        "SELECT COALESCE(MAX(generation),0) FROM knowledge_generation"
        " WHERE stage='build' AND status='committed'").fetchone()[0]
    now = _now()
    anomalies: list[dict] = []
    suppressed: list[dict] = []
    for rid, (ver, _desc, params, fn) in RULES.items():
        if rule and rid != rule:
            continue
        for a in fn(store, ent, dict(params)) or []:
            key = (a["rule"], a["record"])
            if key in exc:
                e = exc_items[key]
                suppressed.append({
                    "rule": a["rule"], "record": a["record"],
                    "category": "legitimate_exception",
                    "reason": e["reason"],
                    "approved_by": e["approved_by"]})
                continue
            anomalies.append(a)
    new = 0
    with store.con:
        for a in anomalies:
            fid = _fid(ent, a["rule"], RULES[a["rule"]][0], None,
                       a["record"])
            if store.con.execute("SELECT 1 FROM dq_finding WHERE"
                                 " finding_id=?", (fid,)).fetchone():
                continue
            store.con.execute(
                "INSERT INTO dq_finding(finding_id,enterprise_id,"
                "rule_id,rule_version,source_dataset,record_ref,"
                "severity,evidence_json,generation,detected_at,"
                "status) VALUES(?,?,?,?,?,?,?,?,?,?,'open')",
                (fid, ent, a["rule"], RULES[a["rule"]][0], None,
                 a["record"], a["severity"],
                 json.dumps(a, ensure_ascii=False, default=str),
                 gen, now))
            new += 1
    by_cat: dict = {}
    by_rule: dict = {}
    for a in anomalies:
        by_cat[a["category"]] = by_cat.get(a["category"], 0) + 1
        by_rule[a["rule"]] = by_rule.get(a["rule"], 0) + 1
    caps = sorted(f"{r} (population hit CAP={CAP}; may be larger)"
                  for r, n in by_rule.items() if n >= CAP)
    if n_legacy:
        caps.append(
            f"{n_legacy} legacy exception record(s) predate"
            " enterprise scoping and suppress NOTHING (disclosed,"
            " not silently honored)")
    return {"anomalies_total": len(anomalies), "anomalies_new": new,
            "by_category": by_cat, "by_rule": by_rule,
            "legitimate_exceptions_suppressed": suppressed,
            "generation": gen,
            "limitations": [
                "anomalies are signals for human investigation,"
                " never conclusions of fraud or misconduct",
                "statistical detectors are deterministic threshold"
                " bands over observed data, not learned models",
                "absence from this report does not prove absence of"
                " anomalies",
                "legitimate exceptions suppress reporting only; the"
                " underlying observation is never deleted"] + caps}

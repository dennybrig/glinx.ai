"""Seed the synthetic reference workflows (CD4-008).

Idempotent: skips (workflow_id, version) already registered. These are
demonstration methodologies over the SYN-MR synthetic fabric — plans
compose ONLY allowlisted QueryAPI ops (declarative data, no code).
"""
from __future__ import annotations

from sophie.storage.db import Store
from sophie.workflows import register

ACTOR = "human:admin"

WORKFLOWS = [
    {
        "workflow_id": "data_quality_assessment",
        "version": 1,
        "name": "Enterprise data-quality assessment",
        "objective": "Summarize open data-quality findings and the "
                     "highest-severity evidence for the current "
                     "knowledge generation.",
        "purpose": "Answer 'what problems exist in our data' with "
                   "governed, rule-backed findings.",
        "params_schema": {"severity": {"type": "str"}},
        "plan": [
            {"step": "summary", "op": "dq_summary", "args": {}},
            {"step": "high", "op": "dq_findings",
             "args": {"severity": {"$param": "severity",
                                   "default": "high"},
                      "limit": 25}},
        ],
        "coverage_requirements": ["a built knowledge generation"],
        "metric_definitions": [],
        "evidence_requirements": ["every reported finding carries "
                                  "record-level evidence"],
        "known_limitations": ["absence of findings reflects enabled "
                              "rules, not proof of correctness"],
        "resource_limits": {"max_steps": 4},
    },
    {
        "workflow_id": "purchasing_concentration",
        "version": 1,
        "name": "Purchasing concentration analysis",
        "objective": "Report purchase-order value for a period and the "
                     "data-quality caveats that limit its reliability.",
        "purpose": "Concentration questions ('are we over-dependent on "
                   "one supplier') need both the number and its "
                   "trust boundary.",
        "params_schema": {"date_from": {"type": "str"},
                          "date_to": {"type": "str"}},
        "plan": [
            {"step": "po_value", "op": "metric_query",
             "args": {"metric": "purchase_order_value",
                      "date_from": {"$param": "date_from"},
                      "date_to": {"$param": "date_to"}}},
            {"step": "caveats", "op": "dq_summary", "args": {}},
        ],
        "coverage_requirements": ["Compras/ordenes_compra_2025.csv"],
        "metric_definitions": ["purchase_order_value: sum of verified "
                               "PO amount_total facts in period"],
        "evidence_requirements": ["metric result carries snapshot"],
        "known_limitations": ["supplier attribution quality is reported "
                              "by caveats, not corrected here"],
        "resource_limits": {"max_steps": 4},
    },
    {
        "workflow_id": "sales_execution_snapshot",
        "version": 1,
        "name": "Sales execution snapshot",
        "objective": "Order count, sales value and order-invoice "
                     "coverage for a period, plus unresolved-reference "
                     "risk for the same window.",
        "purpose": "One repeatable snapshot of how sales are executing "
                   "and where the data is thin.",
        "params_schema": {"date_from": {"type": "str"},
                          "date_to": {"type": "str"},
                          "gap_limit": {"type": "int", "min": 1,
                                        "max": 50}},
        "plan": [
            {"step": "orders", "op": "metric_query",
             "args": {"metric": "order_count",
                      "date_from": {"$param": "date_from"},
                      "date_to": {"$param": "date_to"}}},
            {"step": "value", "op": "metric_query",
             "args": {"metric": "sales_order_value",
                      "date_from": {"$param": "date_from"},
                      "date_to": {"$param": "date_to"}}},
            {"step": "coverage", "op": "metric_query",
             "args": {"metric": "order_invoice_coverage",
                      "date_from": {"$param": "date_from"},
                      "date_to": {"$param": "date_to"}}},
            {"step": "gaps", "op": "view_unresolved_references",
             "args": {"limit": {"$param": "gap_limit",
                                "default": 10}}},
        ],
        "coverage_requirements": ["Ventas/ordenes_venta_2025.csv",
                                  "Ventas/facturas_cliente_cfdi.csv"],
        "metric_definitions": [],
        "evidence_requirements": [],
        "known_limitations": ["static export freshness applies"],
        "resource_limits": {"max_steps": 6},
    },
]


def seed(store: Store, ent: str = "SYN-MR") -> dict:
    made, skipped = [], []
    for wf in WORKFLOWS:
        try:
            register(store, ent, wf, actor=ACTOR)
            made.append(f"{wf['workflow_id']}@{wf['version']}")
        except Exception as e:
            if "already registered" in str(e):
                skipped.append(f"{wf['workflow_id']}@{wf['version']}")
            else:
                raise
    return {"registered": made, "skipped_existing": skipped}


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--enterprise", default="SYN-MR")
    a = ap.parse_args()
    print(json.dumps(seed(Store(a.db), a.enterprise), indent=2))

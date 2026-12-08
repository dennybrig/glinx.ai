"""Bounded multi-step query planner (EVA-006)."""
from __future__ import annotations

import json
from pathlib import Path

from ..errors import PlanValidationError

ROOT = Path(__file__).resolve().parents[2]
_CONTRACT_OPS = frozenset(json.loads(
    (ROOT / "schema" / "sophie_eva_contract_v1.json").read_text()
)["operations"])
CALC_OPS = frozenset({"count", "distinct_products", "sum_order_totals",
                      "order_value_from_lines", "average", "min_max",
                      "percent_change"})

MAX_STEPS = 8
MAX_TOOL_CALLS = 10


def _s(step_id: str, tool: str, args: dict, depends: list[str],
       provides: str) -> dict:
    return {"id": step_id, "tool": tool, "args": args,
            "depends_on": depends, "provides": provides}


def build_plan(intent: str, args: dict) -> dict:
    """Map a validated intent to a step plan. Unknown intents raise."""
    a = dict(args)
    if intent == "count_orders_for_customer":
        steps = [
            _s("s1", "sophie.resolve_source_identifier",
               {"source_system": "ERP-CSV", "id_type": "Customer:ERP",
                "raw_value": a["customer_id"]}, [], "customer_entity"),
            _s("s2", "sophie.view_customer_orders",
               {"customer_id": a["customer_id"]}, [], "orders"),
            _s("s3", "sophie.traverse",
               {"entity_id": {"from": "s1.canonical_entity_id"},
                "direction": "in", "rel_types": ["PLACED"], "depth": 1,
                "limit": 200}, ["s1"], "placed_edges"),
            _s("s4", "calc.count", {"items": {"from": "s2.orders"}},
               ["s2"], "count"),
        ]
        obj = f"Count sales orders placed by customer {a['customer_id']}"
    elif intent == "list_products_for_customer":
        steps = [
            _s("s1", "sophie.view_customer_orders",
               {"customer_id": a["customer_id"]}, [], "orders"),
            _s("s2", "calc.distinct_products",
               {"orders": {"from": "s1.orders"}}, ["s1"], "products"),
        ]
        obj = f"Products purchased by customer {a['customer_id']}"
    elif intent == "total_order_value_for_customer":
        steps = [
            _s("s1", "sophie.view_customer_orders",
               {"customer_id": a["customer_id"]}, [], "orders"),
            _s("s2", "calc.sum_order_totals",
               {"orders": {"from": "s1.orders"}}, ["s1"], "total"),
        ]
        obj = f"Total order value for customer {a['customer_id']}"
    elif intent == "order_total":
        steps = [_s("s1", "sophie.view_order_total",
                    {"sales_order_no": a["sales_order_no"]}, [], "total")]
        obj = f"Verified total of sales order {a['sales_order_no']}"
    elif intent == "purchase_orders_for_supplier":
        steps = [_s("s1", "sophie.view_supplier_orders",
                    {"supplier_id": a["supplier_id"]}, [], "purchase_orders")]
        obj = f"Purchase orders for supplier {a['supplier_id']}"
    elif intent == "invoices_for_order":
        steps = [_s("s1", "sophie.view_order_invoice_trace",
                    {"sales_order_no": a["sales_order_no"]}, [], "invoices")]
        obj = f"Invoices traced from sales order {a['sales_order_no']}"
    elif intent in ("inventory_for_product", "suppliers_for_product"):
        steps = [_s("s1", "sophie.view_product_inventory",
                    {"part_no": a["part_no"]}, [], "inventory")]
        obj = f"Inventory/suppliers for product {a['part_no']}"
    elif intent == "entity_profile":
        steps = [
            _s("s1", "sophie.resolve_source_identifier",
               {"source_system": a["source_system"],
                "id_type": a["id_type"], "raw_value": a["raw_value"]},
               [], "entity_ref"),
            _s("s2", "sophie.get_entity",
               {"entity_id": {"from": "s1.canonical_entity_id"}}, ["s1"],
               "entity"),
            # SOPHiE-BUG-001 was fixed in the canonical SOPHiE
            # (glinx.ai repo): direction='both' now binds both entity
            # placeholders. One 'both' traversal replaces the old
            # in+out two-step workaround (fewer tool calls, one
            # de-duplicated edge set).
            _s("s3", "sophie.traverse",
               {"entity_id": {"from": "s1.canonical_entity_id"},
                "direction": "both", "depth": 1, "limit": 50}, ["s1"],
               "edges"),
        ]
        obj = f"Profile of {a['id_type']} {a['raw_value']}"
    elif intent == "missing_information":
        steps = [
            _s("s1", "sophie.view_unresolved_references", {"limit": 50},
               [], "gaps"),
            _s("s2", "sophie.coverage", {}, [], "coverage"),
        ]
        obj = "What information is missing or incomplete"
    elif intent == "unresolved_references":
        steps = [_s("s1", "sophie.view_unresolved_references",
                    {"limit": int(a.get("limit", 50))}, [], "gaps")]
        obj = "Unresolved business references"
    elif intent == "conflicts_report":
        # CD3-004: SOPHiE now exposes evidence-weighted conflict
        # resolutions; this replaces the v0 placeholder that pointed at
        # the gap ledger (conflicts are NOT reference gaps).
        steps = [
            _s("s1", "sophie.view_conflicts", {"limit": 50},
               [], "conflicts"),
            _s("s2", "sophie.view_unresolved_references", {"limit": 1},
               [], "ledger"),
        ]
        obj = "Conflicting enterprise assertions and how they are governed"
    elif intent == "data_freshness":
        steps = [_s("s1", "sophie.freshness", {}, [], "freshness")]
        obj = "Data freshness and snapshot identity"
    elif intent == "data_coverage":
        steps = [_s("s1", "sophie.coverage", {}, [], "coverage")]
        obj = "Ingestion coverage"
    elif intent == "capabilities":
        steps = [_s("s1", "sophie.capabilities", {}, [], "capabilities")]
        obj = "What can be asked"
    elif intent == "document_search":
        p = {"query": a["query"], "limit": 8}
        if a.get("doc_type"):
            p["doc_type"] = a["doc_type"]
        steps = [_s("s1", "sophie.search_documents", p, [], "passages")]
        obj = f"Document passages matching: {a['query']}"
    elif intent == "order_documentary_context":
        steps = [
            _s("s1", "sophie.view_order_total",
               {"sales_order_no": a["sales_order_no"]}, [], "total"),
            _s("s2", "sophie.search_documents",
               {"query": a["sales_order_no"], "limit": 8}, [],
               "passages"),
        ]
        obj = (f"Transactional record and documentary mentions for sales "
               f"order {a['sales_order_no']}")
    elif intent == "candidate_relationships":
        steps = [_s("s1", "sophie.view_candidates",
                    {"limit": int(a.get("limit", 20))}, [], "candidates")]
        obj = "Candidate (unverified) relationships and their evidence"
    else:
        raise PlanValidationError(f"no plan for intent {intent!r}")

    plan = {"objective": obj, "intent": intent, "steps": steps,
            "limits": {"max_steps": MAX_STEPS,
                       "max_tool_calls": MAX_TOOL_CALLS,
                       "deadline_s": 60, "max_result_items": 200}}
    validate_plan(plan)
    return plan


def _check_arg_values(vals) -> None:
    for v in vals:
        if isinstance(v, dict):
            if set(v) != {"from"} or not isinstance(v["from"], str):
                raise PlanValidationError(
                    "arg dicts may only be {'from': '<step.path>'}; "
                    f"got keys {sorted(v)}")
        elif isinstance(v, list):
            _check_arg_values(v)
        elif not isinstance(v, (str, int, bool, type(None))):
            raise PlanValidationError(
                f"arg value type {type(v).__name__} not permitted")


def validate_plan(plan: dict) -> None:
    """Execute-nothing structural validation (used for planner output AND
    for any plan authored by a model — same gate)."""
    steps = plan.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise PlanValidationError(
            f"plan must hold 1..{MAX_STEPS} steps")
    limits = plan.get("limits") or {}
    if int(limits.get("max_tool_calls", MAX_TOOL_CALLS)) > MAX_TOOL_CALLS:
        raise PlanValidationError("max_tool_calls above hard cap")
    seen: set[str] = set()
    seen_calls: set[tuple] = set()
    for st in steps:
        sid, tool = st.get("id"), st.get("tool")
        if not sid or sid in seen:
            raise PlanValidationError(f"step id missing/duplicate: {sid!r}")
        seen.add(sid)
        if not isinstance(tool, str):
            raise PlanValidationError("tool must be a string")
        if tool.startswith("sophie."):
            if tool.split(".", 1)[1] not in _CONTRACT_OPS:
                raise PlanValidationError(f"tool not in contract: {tool}")
        elif tool.startswith("calc."):
            if tool.split(".", 1)[1] not in CALC_OPS:
                raise PlanValidationError(f"calc not in engine: {tool}")
        else:
            raise PlanValidationError(
                f"tool namespace not allowed: {tool!r}")
        if not isinstance(st.get("args"), dict):
            raise PlanValidationError(f"{sid}: args must be an object")
        _check_arg_values(st["args"].values())
        deps = st.get("depends_on") or []
        if not isinstance(deps, list) or any(d not in seen for d in deps):
            raise PlanValidationError(
                f"{sid}: dependency unknown or later step (must be acyclic"
                f" and forward-referencing only)")
        call_key = (tool, json.dumps(st["args"], sort_keys=True,
                                     ensure_ascii=False))
        if call_key in seen_calls:
            raise PlanValidationError(
                f"{sid}: duplicate tool call (loop prevention)")
        seen_calls.add(call_key)

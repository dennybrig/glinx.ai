"""Bounded multi-step query planner (EVA-006)."""
from __future__ import annotations

import json
import re as _re
from pathlib import Path

from ..errors import PlanValidationError

ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = json.loads(
    (ROOT / "schema" / "sophie_eva_contract_v1.json").read_text())
_CONTRACT_OPS = frozenset(_CONTRACT["operations"])
# CD3-08: contract operations explicitly marked human_only may NEVER
# appear in a machine-executed plan. Candidate confirmation/rejection
# is an accountable human decision; an LLM (or a plan derived from one)
# cannot launder agreement into enterprise knowledge.
_HUMAN_ONLY_OPS = frozenset(
    f"sophie.{name}" for name, spec in _CONTRACT["operations"].items()
    if isinstance(spec, dict) and spec.get("human_only"))
CALC_OPS = frozenset({"count", "distinct_products", "sum_order_totals",
                      "order_value_from_lines", "average", "min_max",
                      "percent_change", "rank", "group_by_key",
                      "extract_ids", "products_per_customer",
                      "collect_document_ids", "mentioned_parts"})

MAX_STEPS = 8
MAX_TOOL_CALLS = 10
# CD3-007: bounded iterative investigation. A foreach step fans out
# into at most FOREACH_MAX tool calls; the executor further bounds the
# fan-out by the plan's remaining tool-call budget.
FOREACH_MAX = 10
WHEN_OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte",
                      "empty", "non_empty", "status"})


def _s(step_id: str, tool: str, args: dict, depends: list[str],
       provides: str, *, when: dict | None = None,
       foreach: dict | None = None, optional: bool = False) -> dict:
    st = {"id": step_id, "tool": tool, "args": args,
          "depends_on": depends, "provides": provides}
    if when is not None:
        st["when"] = when
    if foreach is not None:
        st["foreach"] = foreach
    if optional:
        st["optional"] = True
    return st


def build_plan(intent: str, args: dict) -> dict:
    """Map a validated intent to a step plan. Unknown intents raise."""
    a = dict(args)
    if intent == "count_orders_for_customer":
        if a.get("party_name"):
            # CD5-003: name-based reference — resolve through the governed
            # find_entity lookup; the metric runs ONLY when exactly one
            # candidate matched (ambiguity/silence handled in the answer).
            steps = [
                _s("s1", "sophie.find_entity",
                   {"etype": "Customer", "name": a["party_name"],
                    "limit": 5}, [], "customer_candidates"),
                _s("s2", "sophie.view_customer_orders",
                   {"customer_id": {"from": "s1.candidates.0.source_id"}},
                   ["s1"], "orders",
                   when={"from": "s1.count", "op": "eq", "value": 1}),
                _s("s3", "calc.count", {"items": {"from": "s2.orders"}},
                   ["s2"], "count"),
            ]
            obj = (f"Count sales orders for the customer named "
                   f"{a['party_name']!r} (only if uniquely identified)")
        else:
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
        if a.get("party_name"):
            steps = [
                _s("s1", "sophie.find_entity",
                   {"etype": "Customer", "name": a["party_name"],
                    "limit": 5}, [], "customer_candidates"),
                _s("s2", "sophie.view_customer_orders",
                   {"customer_id": {"from": "s1.candidates.0.source_id"}},
                   ["s1"], "orders",
                   when={"from": "s1.count", "op": "eq", "value": 1}),
                _s("s3", "calc.sum_order_totals",
                   {"orders": {"from": "s2.orders"}}, ["s2"], "total"),
            ]
            obj = (f"Total order value for the customer named "
                   f"{a['party_name']!r} (only if uniquely identified)")
        else:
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
        if a.get("party_name"):
            steps = [
                _s("s1", "sophie.find_entity",
                   {"etype": "Supplier", "name": a["party_name"],
                    "limit": 5}, [], "supplier_candidates"),
                _s("s2", "sophie.view_supplier_orders",
                   {"supplier_id": {"from": "s1.candidates.0.source_id"}},
                   ["s1"], "purchase_orders",
                   when={"from": "s1.count", "op": "eq", "value": 1}),
            ]
            obj = (f"Purchase orders for the supplier named "
                   f"{a['party_name']!r} (only if uniquely identified)")
        else:
            steps = [_s("s1", "sophie.view_supplier_orders",
                        {"supplier_id": a["supplier_id"]}, [],
                        "purchase_orders")]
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
    elif intent == "data_quality":
        # CD4-006: governed DQ findings recorded by sophie dq_assess.
        steps = [_s("s1", "sophie.dq_summary", {}, [], "dq")]
        obj = "Enterprise data-quality problems"
    elif intent == "dq_findings_detail":
        steps = [_s("s1", "sophie.dq_findings",
                    {"limit": int(a.get("limit", 50))}, [], "dqf")]
        obj = "Data-quality findings detail"
    elif intent == "anomaly_report":
        # CD4-007: deterministic anomaly scan; the scan's own envelope
        # carries the investigation-only limitation into the answer.
        steps = [_s("s1", "sophie.anomaly_scan", {}, [], "anom")]
        obj = "Business anomaly and discrepancy signals"
    elif intent == "knowledge_generation_comparison":
        # CD4-009: compare the two latest committed knowledge
        # generations (or explicit generation_a/generation_b args).
        p: dict = {}
        if a.get("generation_a") is not None:
            p["generation_a"] = int(a["generation_a"])
        if a.get("generation_b") is not None:
            p["generation_b"] = int(a["generation_b"])
        steps = [_s("s1", "sophie.generations_compare", p, [], "gc")]
        obj = "What changed between committed knowledge generations"
    elif intent == "capabilities":
        steps = [_s("s1", "sophie.capabilities", {}, [], "capabilities")]
        obj = "What can be asked"
    elif intent == "document_search":
        p = {"query": a["query"], "limit": 8}
        if a.get("doc_type"):
            p["doc_type"] = a["doc_type"]
        steps = [_s("s1", "sophie.search_documents", p, [], "passages")]
        # CD5-006: when the question names a document identifier, the
        # identifier-scoped lookup locates the DOCUMENT; fetching that
        # document's current full text (bounded, one call, same
        # enterprise) lets extraction read body sentences that do not
        # themselves repeat the identifier. Skipped silently when the
        # lookup found nothing.
        if _re.search(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*-\d[\w-]*\b",
                      a["query"]):
            steps.append(_s(
                "s2", "sophie.view_document",
                {"document_id": {"from": "s1.results.0.document_id"}},
                ["s1"], "document_view"))
            steps.append(_s(
                "s3", "sophie.view_document",
                {"document_id": {"from": "s1.results.1.document_id"}},
                ["s1"], "document_view_2"))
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
    # ---- CD3-007: advanced multi-step reasoning -----------------------
    elif intent == "top_customers_by_value":
        n = int(a.get("n", 5))
        p: dict = {"metric": "sales_order_value", "group_by": "customer",
                   "top_n": n}
        if a.get("date_from"):
            p["date_from"] = a["date_from"]
        if a.get("date_to"):
            p["date_to"] = a["date_to"]
        steps = [_s("s1", "sophie.metric_query", p, [], "ranking")]
        obj = f"Top {n} customers by recorded sales-order value"
    elif intent == "top_customers_with_products":
        n = int(a.get("n", 5))
        p = {"metric": "sales_order_value", "group_by": "customer",
             "top_n": n}
        if a.get("date_from"):
            p["date_from"] = a["date_from"]
        if a.get("date_to"):
            p["date_to"] = a["date_to"]
        steps = [
            _s("s1", "sophie.metric_query", p, [], "ranking"),
            # bounded iteration: exactly one call per top customer,
            # capped again below; never an unbounded fan-out.
            _s("s2", "sophie.view_customer_orders",
               {"customer_id": {"item": "group_source_id"}}, ["s1"],
               "orders_per_customer",
               foreach={"from": "s1.groups", "max_items": n}),
            _s("s3", "calc.products_per_customer",
               {"items": {"from": "s2.items"}}, ["s2"], "products_map"),
        ]
        obj = (f"Top {n} customers by sales-order value and the products "
               f"each purchased")
    elif intent == "metric_period_comparison":
        steps = [_s("s1", "sophie.metric_compare",
                    {"metric": a["metric"],
                     "period_a_from": a["period_a_from"],
                     "period_a_to": a["period_a_to"],
                     "period_b_from": a["period_b_from"],
                     "period_b_to": a["period_b_to"]}, [],
                    "comparison")]
        obj = (f"Compare metric {a['metric']} between "
               f"{a['period_a_from']}..{a['period_a_to']} and "
               f"{a['period_b_from']}..{a['period_b_to']}")
    elif intent == "complaint_inventory_research":
        # CD3-09: mentions live on the DOCUMENT, not only on the matched
        # passage — so the investigation follows the document-level
        # identifier links (search -> documents -> mentioned parts ->
        # governed inventory), each hop bounded, each hop honest.
        steps = [
            _s("s1", "sophie.search_documents",
               {"query": a["query"], "limit": 6}, [], "passages"),
            _s("s2", "calc.collect_document_ids",
               {"rows": {"from": "s1.results"}}, ["s1"], "doc_ids"),
            _s("s3", "sophie.view_document",
               {"document_id": {"item": "this"}}, ["s2"], "documents",
               foreach={"from": "s2.value", "max_items": 4},
               when={"from": "s2.count", "op": "non_empty"}),
            _s("s4", "calc.mentioned_parts",
               {"items": {"from": "s3.items"}}, ["s3"], "part_ids",
               when={"from": "s3.expanded", "op": "non_empty"}),
            # conditional bounded iteration: only runs when the matched
            # DOCUMENTS actually link parts by source identifier;
            # otherwise the linkage stays honestly unestablished.
            _s("s5", "sophie.view_product_inventory",
               {"part_no": {"item": "this"}}, ["s4"], "inventory",
               foreach={"from": "s4.value", "max_items": 5},
               when={"from": "s4.count", "op": "non_empty"}),
        ]
        obj = ("Quality complaints documented for products, with their "
               "available inventory where the documents link the parts")
    # ---- CD5-003: governed financial metric + composite identity -----
    elif intent == "financial_metric":
        p = {"metric": a["metric"]}
        if a.get("customer_id"):
            p["customer_id"] = a["customer_id"]
        if a.get("date_from"):
            p["date_from"] = a["date_from"]
        if a.get("date_to"):
            p["date_to"] = a["date_to"]
        if a.get("recon_kind"):
            p["recon_kind"] = a["recon_kind"]
        if a.get("group_by"):
            p["group_by"] = a["group_by"]
        if a.get("customer_id") or not a.get("party_name"):
            steps = [_s("s1", "sophie.metric_query", p, [], "metric")]
            obj = (f"Governed metric {a['metric']}"
                   + (f" for customer {a['customer_id']}"
                      if a.get("customer_id") else ""))
        else:
            pm = dict(p)
            pm["customer_id"] = {"from": "s1.candidates.0.source_id"}
            steps = [
                _s("s1", "sophie.find_entity",
                   {"etype": "Customer", "name": a["party_name"],
                    "limit": 5}, [], "customer_candidates"),
                _s("s2", "sophie.metric_query", pm, ["s1"], "metric",
                   when={"from": "s1.count", "op": "eq", "value": 1}),
            ]
            obj = (f"Governed metric {a['metric']} for the customer "
                   f"named {a['party_name']!r} (only if uniquely "
                   "identified)")
    elif intent == "customer_summary":
        if a.get("customer_id"):
            cid = a["customer_id"]
            steps = [
                _s("s1", "sophie.resolve_source_identifier",
                   {"source_system": "ERP-CSV", "id_type": "Customer:ERP",
                    "raw_value": cid}, [], "entity_ref"),
                _s("s2", "sophie.get_entity",
                   {"entity_id": {"from": "s1.canonical_entity_id"}},
                   ["s1"], "entity"),
                _s("s3", "sophie.view_customer_orders",
                   {"customer_id": cid}, [], "orders"),
            ]
            obj = f"Identity and recorded order count of customer {cid}"
        else:
            steps = [
                _s("s1", "sophie.find_entity",
                   {"etype": "Customer", "name": a["party_name"],
                    "limit": 5}, [], "customer_candidates"),
                _s("s2", "sophie.view_customer_orders",
                   {"customer_id": {"from": "s1.candidates.0.source_id"}},
                   ["s1"], "orders",
                   when={"from": "s1.count", "op": "eq", "value": 1}),
            ]
            obj = (f"Identity and recorded order count of the customer "
                   f"named {a['party_name']!r} (only if uniquely "
                   "identified)")
    elif intent == "shared_documentary_topic":
        # CD5-004: cross-source intersection over CONTROLLED topics:
        # two bounded lexical searches, governed DOC_MENTIONS projection
        # and a closed set intersection — generalized composition, no
        # per-question execution path.
        from ..interpretation.slots import TOPIC_CONCEPTS
        sa = TOPIC_CONCEPTS.get(a["topic_a"])
        sb = TOPIC_CONCEPTS.get(a["topic_b"])
        if not sa or not sb:
            raise PlanValidationError(
                "shared_documentary_topic requires controlled topics")
        et = a["entity_type"]
        if et not in ("Supplier", "Product", "Customer"):
            raise PlanValidationError(f"entity_type not allowed: {et}")
        steps = [
            _s("s1", "sophie.search_documents",
               {"query": sa["terms"], "limit": 50}, [], "docs_topic_a"),
            _s("s2", "sophie.search_documents",
               {"query": sb["terms"], "limit": 50}, [], "docs_topic_b"),
            _s("p1", "setop.collect",
               {"data": {"from": "s1.results"},
                "path": "*.doc_mentions.*.source_id",
                "where": [f"etype={et}"]}, ["s1"], f"{et}_mentioned_a"),
            _s("p2", "setop.collect",
               {"data": {"from": "s2.results"},
                "path": "*.doc_mentions.*.source_id",
                "where": [f"etype={et}"]}, ["s2"], f"{et}_mentioned_b"),
            _s("i1", "setop.intersect",
               {"left": {"from": "p1.value"},
                "right": {"from": "p2.value"}}, ["p1", "p2"],
               f"{et}_in_both_topics"),
        ]
        obj = (f"{et}s documented under BOTH {a['topic_a']} and "
               f"{a['topic_b']} (set intersection of governed document "
               "mention links)")
    elif intent in ("inventory_for_referenced", "suppliers_for_referenced"):
        # CD5-005: bounded fan-out over the referenced product group.
        # The part list comes from conversation state (typed hints);
        # every quantity/supplier fact is read from the fabric NOW.
        nos = a.get("part_nos")
        if not isinstance(nos, list) or not 1 <= len(nos) <= 12:
            raise PlanValidationError(
                "part_nos must be a 1..12-item list")
        for x in nos:
            if not isinstance(x, str) or not x or len(x) > 64:
                raise PlanValidationError(
                    "part_nos items must be short strings")
        steps = [
            _s("s0", "setop.passthrough", {"items": list(nos)}, [],
               "referenced_parts"),
            _s("s1", "sophie.view_product_inventory",
               {"part_no": {"item": "this"}}, ["s0"], "per_product",
               foreach={"from": "s0.value", "max_items": 8}),
        ]
        obj = (f"{'Inventory' if intent == 'inventory_for_referenced' else 'Evidenced suppliers'} "
               f"for the {len(nos)} referenced product(s) (bounded "
               "iteration; facts re-read from the fabric now)")
    else:
        raise PlanValidationError(f"no plan for intent {intent!r}")

    # CD5-004: identifier-variant governance. A syntactically valid
    # identifier with a trailing numeric variant segment (e.g.
    # SYN-SUP-502-0) gets ONE governed near-miss lookup (find_entity on
    # the de-suffixed base). The plan NEVER adopts the near match: the
    # renderer may only turn it into a CLARIFY suggestion.
    _NEAR_ID = {"purchase_orders_for_supplier": ("supplier_id", "Supplier"),
                "count_orders_for_customer": ("customer_id", "Customer"),
                "total_order_value_for_customer":
                    ("customer_id", "Customer")}
    if intent in _NEAR_ID:
        _argn, _et = _NEAR_ID[intent]
        _v = a.get(_argn)
        if _v:
            # Variant form ONLY when the identifier carries an extra
            # numeric segment beyond the canonical FAMILY-NNN shape
            # (SYN-SUP-502-0). Canonical ids (SYN-CLI-1000) must be
            # left completely untouched.
            _m = _re.match(r"^(SYN-[A-Z]+-\d+)-\d+$", str(_v))
            if _m:
                _base = _m.group(1)
                steps.append(_s(
                    "snear", "sophie.find_entity",
                    {"etype": _et, "name": _base}, [],
                    "near_identifier_candidates",
                    when={"from": "s1", "op": "status",
                          "value": "no_data"}))

    plan = {"objective": obj, "intent": intent, "steps": steps,
            "limits": {"max_steps": MAX_STEPS,
                       "max_tool_calls": MAX_TOOL_CALLS,
                       "deadline_s": 60, "max_result_items": 200}}
    validate_plan(plan)
    return plan


def _check_arg_values(vals, item_ok: bool = False) -> None:
    for v in vals:
        if isinstance(v, dict):
            if set(v) == {"from"} and isinstance(v["from"], str):
                continue
            if item_ok and set(v) == {"item"} \
                    and isinstance(v["item"], str):
                continue
            if set(v) == {"item"}:
                raise PlanValidationError(
                    f"{{'item': ...}} args are only valid inside a "
                    f"foreach step; got {v!r}")
            raise PlanValidationError(
                "arg dicts may only be {'from': '<step.path>'}"
                + (" or {'item': '<field>'} inside a foreach step"
                   if item_ok else "")
                + f"; got keys {sorted(v)}")
        elif isinstance(v, list):
            _check_arg_values(v, item_ok)
        elif not isinstance(v, (str, int, bool, type(None))):
            raise PlanValidationError(
                f"arg value type {type(v).__name__} not permitted")


def _check_step_ref(ref: str, seen: set[str], ctx: str) -> str:
    if not isinstance(ref, str) or "." not in ref and ref not in seen:
        raise PlanValidationError(f"{ctx}: malformed reference {ref!r}")
    sid = ref.split(".", 1)[0]
    if sid not in seen:
        raise PlanValidationError(
            f"{ctx}: reference to unknown or later step {sid!r}")
    return sid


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
            if tool in _HUMAN_ONLY_OPS:
                raise PlanValidationError(
                    f"{tool}: human-only operation — machine-executed "
                    "plans may never decide candidate relationships "
                    "(CD3-08); surface the candidate to a human instead")
        elif tool.startswith("calc."):
            if tool.split(".", 1)[1] not in CALC_OPS:
                raise PlanValidationError(f"calc not in engine: {tool}")
        elif tool.startswith("setop."):
            from ..calc.setops import SET_OPS
            if tool.split(".", 1)[1] not in SET_OPS:
                raise PlanValidationError(
                    f"set operation not in engine: {tool}")
        else:
            raise PlanValidationError(
                f"tool namespace not allowed: {tool!r}")
        if not isinstance(st.get("args"), dict):
            raise PlanValidationError(f"{sid}: args must be an object")
        if "optional" in st and not isinstance(st["optional"], bool):
            raise PlanValidationError(f"{sid}: optional must be boolean")
        # ---- CD3-007: conditional execution ----
        when = st.get("when")
        if when is not None:
            if not isinstance(when, dict) \
                    or not set(when) <= {"from", "op", "value"}:
                raise PlanValidationError(
                    f"{sid}: when must be an object over keys "
                    f"from/op/value")
            if str(when.get("op")) not in WHEN_OPS:
                raise PlanValidationError(
                    f"{sid}: when.op {when.get('op')!r} not in "
                    f"{sorted(WHEN_OPS)}")
            _check_step_ref(str(when.get("from") or ""), seen,
                            f"{sid}.when")
        # ---- CD3-007: bounded iteration ----
        fe = st.get("foreach")
        if fe is not None:
            if not tool.startswith("sophie."):
                raise PlanValidationError(
                    f"{sid}: foreach may only fan out sophie.* calls "
                    f"(calculations run once over the collected items)")
            if not isinstance(fe, dict) \
                    or set(fe) != {"from", "max_items"}:
                raise PlanValidationError(
                    f"{sid}: foreach must hold exactly from + max_items")
            _check_step_ref(str(fe.get("from") or ""), seen,
                            f"{sid}.foreach")
            mi = fe.get("max_items")
            if not isinstance(mi, int) or not 1 <= mi <= FOREACH_MAX:
                raise PlanValidationError(
                    f"{sid}: foreach.max_items must be 1..{FOREACH_MAX}")
        _check_arg_values(st["args"].values(), item_ok=fe is not None)
        if fe is None and any(
                isinstance(v, dict) and "item" in v
                for v in st["args"].values()):
            raise PlanValidationError(
                f"{sid}: {{'item': ...}} args are only valid inside a "
                f"foreach step")
        deps = st.get("depends_on") or []
        if not isinstance(deps, list) or any(d not in seen for d in deps):
            raise PlanValidationError(
                f"{sid}: dependency unknown or later step (must be acyclic"
                f" and forward-referencing only)")
        if fe is not None:
            # a foreach step fans out at runtime; static duplicate
            # detection still applies (identical fan-out twice is a bug)
            call_key = (tool, json.dumps(st["args"], sort_keys=True,
                                         ensure_ascii=False),
                        str(fe.get("from")))
            if call_key in seen_calls:
                raise PlanValidationError(
                    f"{sid}: duplicate fan-out (loop prevention)")
            seen_calls.add(call_key)
        else:
            call_key = (tool, json.dumps(st["args"], sort_keys=True,
                                         ensure_ascii=False))
            if call_key in seen_calls:
                raise PlanValidationError(
                    f"{sid}: duplicate tool call (loop prevention)")
            seen_calls.add(call_key)

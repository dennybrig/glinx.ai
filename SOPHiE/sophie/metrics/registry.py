"""CD3-006: governed business-metric registry (SOPHiE side).

A metric is a GOVERNED business definition, not an ad-hoc SQL result:
every computed value carries its definition, formula, grain, units,
currency status, completeness assessment and known limitations, so no
consumer can confuse revenue with sales-order value with invoiced
value. Metrics that cannot be honestly computed from available source
records (cash collections, gross profit, outstanding receivables) are
NOT registered: the absence is deliberate and documented, not an
oversight — inventing them would violate "do not invent missing
business definitions".

Currency honesty: the synthetic corpus carries NO currency tags on any
fact; monetary metrics therefore declare currency=None plus a standing
limitation, instead of assuming MZN/USD.
"""
from __future__ import annotations

from dataclasses import dataclass, field

REGISTRY_VERSION = "1.1"   # CD5-002: invoice intelligence additions


@dataclass(frozen=True)
class MetricDef:
    name: str
    business_meaning: str
    formula: str
    grain: str                      # what one counted unit is
    unit: str                        # 'currency' | 'count' | 'quantity' | 'ratio'
    currency: str | None             # None => NOT declared upstream (disclosed)
    required_sources: tuple[str, ...]
    required_evidence: str
    completeness: str
    supported_filters: tuple[str, ...]   # period|customer|supplier|product
    group_by: tuple[str, ...]
    comparable: bool                 # supports period-over-period comparison
    limitations: tuple[str, ...]
    # engine binding
    etype: str | None = None
    value_attr: str | None = None    # None => COUNT of entities
    date_attr: str | None = None     # None => period filters refused
    special: str | None = None       # avg_order_value|inventory_valuation|
                                     # order_invoice_coverage|
                                     # orders_vs_invoiced|
                                     # invoice_reconciliation
    # CD5-002: explicit deduplication rule (never implicit)
    dedup: str = ("DISTINCT entity headers; group joins are single-hop "
                  "verified relationships; fan-out can never inflate the "
                  "sum (aggregate runs over DISTINCT entity ids)")


# Monetary standing limitation shared by all currency-unit metrics.
_CCY = ("currency is NOT declared by any source fact (0 currency tags in "
        "corpus); sums are valid within this corpus only and must never be "
        "combined with a currency-tagged dataset without an explicit "
        "conversion rule")

METRICS: dict[str, MetricDef] = {
    m.name: m for m in (
        MetricDef(
            name="order_count",
            business_meaning="number of sales orders in scope",
            formula="COUNT(DISTINCT SalesOrder)",
            grain="sales order header", unit="count", currency=None,
            required_sources=("SalesOrder",),
            required_evidence="entity ids + date facts used for filtering",
            completeness="counts orders visible in the snapshot; partial "
                         "export bounds coverage",
            supported_filters=("period", "customer"),
            group_by=("none", "customer"), comparable=True,
            limitations=("static export: an order absent here is not proven "
                         "to not exist",),
            etype="SalesOrder", value_attr=None, date_attr="order_date",
        ),
        MetricDef(
            name="sales_order_value",
            business_meaning="total value of sales orders (order-book "
                             "value, NOT revenue, NOT invoiced value)",
            formula="SUM(DISTINCT SalesOrder.amount_total) over order "
                    "headers",
            grain="sales order header", unit="currency", currency=None,
            required_sources=("SalesOrder[amount_total]",),
            required_evidence="amount_total facts of the counted headers",
            completeness="orders whose header lacks amount_total are EXCLUDED "
                         "and counted in the completeness report",
            supported_filters=("period", "customer"),
            group_by=("none", "customer", "product"), comparable=True,
            limitations=(_CCY,
                         "header-level amounts only; line amounts are never "
                         "mixed into the same sum (double-count guard)"),
            etype="SalesOrder", value_attr="amount_total",
            date_attr="order_date",
        ),
        MetricDef(
            name="invoiced_value",
            business_meaning="total value of issued invoices (NOT cash "
                             "collected, NOT order value)",
            formula="SUM(DISTINCT Invoice.amount_total)",
            grain="invoice header", unit="currency", currency=None,
            required_sources=("Invoice[amount_total]",),
            required_evidence="amount_total facts of the counted invoices",
            completeness="invoices without amount_total are excluded and "
                         "reported",
            supported_filters=("period", "customer"),
            group_by=("none", "customer", "currency"), comparable=True,
            limitations=(_CCY,
                         "invoiced value is NOT cash collected and NOT "
                         "recognized revenue; invoice existence says "
                         "nothing about payment status"),
            etype="Invoice", value_attr="amount_total",
            date_attr="invoice_date",
        ),
        MetricDef(
            name="invoice_count",
            business_meaning="number of CFDI invoices issued in scope "
                             "(count of invoice documents, NOT quantities "
                             "sold)",
            formula="COUNT(DISTINCT Invoice)",
            grain="invoice header", unit="count", currency=None,
            required_sources=("Invoice",),
            required_evidence="invoice entity ids (+customer link ids "
                              "when scoped to a customer)",
            completeness="counts invoices visible in the snapshot; a "
                         "partial export bounds coverage",
            supported_filters=("period", "customer"),
            group_by=("none", "customer"), comparable=True,
            limitations=("static export: an invoice absent here is not "
                         "proven to not exist",),
            etype="Invoice", value_attr=None, date_attr="invoice_date",
        ),
        MetricDef(
            name="invoiced_tax_total",
            business_meaning="sum of tax amounts stated ON issued "
                             "invoices (a transcription of what the "
                             "invoice documents, NOT a computed or "
                             "declared tax liability)",
            formula="SUM(DISTINCT Invoice.tax_amount)",
            grain="invoice header", unit="currency", currency=None,
            required_sources=("Invoice[tax_amount]",),
            required_evidence="tax_amount facts of the counted invoices",
            completeness="invoices without tax_amount are excluded and "
                         "counted in the completeness report",
            supported_filters=("period", "customer"),
            group_by=("none", "customer", "currency"), comparable=True,
            limitations=(_CCY,
                         "this is stated invoice tax, not a tax "
                         "obligation: no tax rules, filings or rates "
                         "authority are modeled"),
            etype="Invoice", value_attr="tax_amount",
            date_attr="invoice_date",
        ),
        MetricDef(
            name="orders_vs_invoiced",
            business_meaning="sales-order book vs invoiced position per "
                             "customer: order counts/value (order_date "
                             "period) alongside invoice counts/value "
                             "(invoice_date period), plus orders with no "
                             "invoice. The two sides NEVER net into a "
                             "single 'exposure' figure",
            formula="per customer: order_count, SUM(SalesOrder."
                    "amount_total), invoice_count, SUM(Invoice."
                    "amount_total), orders-without-invoice count",
            grain="customer (or whole scope when customer-filtered)",
            unit="report", currency=None,
            required_sources=("SalesOrder", "Invoice",
                              "INVOICE_FOR_ORDER (verified)"),
            required_evidence="component metric evidence ids",
            completeness="a customer on one side only appears with the "
                         "other side explicitly zero-counted (absence "
                         "reported, not assumed)",
            supported_filters=("period", "customer"),
            group_by=("customer",), comparable=False,
            limitations=(
                _CCY,
                "period applies to each side's OWN governed date attr "
                "(order_date vs invoice_date); the delta is a timing "
                "and coverage difference, not unpaid value",
                "order value is not revenue; invoiced value is not cash"),
            special="orders_vs_invoiced",
        ),
        MetricDef(
            name="invoice_reconciliation",
            business_meaning="documented reconciliation exceptions "
                             "between orders and CFDI invoices: orders "
                             "without invoices, invoices without orders, "
                             "multi-invoice orders, duplicate document "
                             "numbers, and stated-value inconsistencies "
                             "(subtotal+tax vs total)",
            formula="set differences and consistency checks over "
                    "verified INVOICE_FOR_ORDER links and invoice "
                    "amount facts",
            grain="exception row", unit="report", currency=None,
            required_sources=("SalesOrder", "Invoice",
                              "INVOICE_FOR_ORDER (verified)"),
            required_evidence="relationship/fact evidence ids per listed "
                              "exception (bounded)",
            completeness="full-population scan of the snapshot; lists "
                         "bounded at 20 with truncation disclosed",
            supported_filters=("period", "customer"),
            group_by=("none",), comparable=False,
            limitations=(
                "exceptions are documented gaps between source systems, "
                "NOT conclusions of error or misconduct",
                "orders without invoices include orders whose invoicing "
                "is simply not in this export"),
            special="invoice_reconciliation",
        ),
        MetricDef(
            name="purchase_order_value",
            business_meaning="total value of purchase orders to suppliers",
            formula="SUM(DISTINCT PurchaseOrder.amount_total)",
            grain="purchase order header", unit="currency", currency=None,
            required_sources=("PurchaseOrder[amount_total]",),
            required_evidence="amount_total facts of the counted POs",
            completeness="PO->supplier links exist only for a subset; "
                         "supplier grouping shows an explicit "
                         "'(no supplier link)' bucket",
            supported_filters=("period", "supplier"),
            group_by=("none", "supplier"), comparable=True,
            limitations=(_CCY,),
            etype="PurchaseOrder", value_attr="amount_total",
            date_attr="order_date",
        ),
        MetricDef(
            name="avg_order_value",
            business_meaning="mean sales-order value = sales_order_value / "
                             "order_count over the same scope",
            formula="sales_order_value / order_count (Decimal, 2 dp, "
                    "ROUND_HALF_UP)",
            grain="derived ratio over sales order headers", unit="currency",
            currency=None,
            required_sources=("SalesOrder[amount_total]",),
            required_evidence="component sums and counts",
            completeness="orders without amount_total count in the "
                         "denominator ONLY if they are counted orders; "
                         "here value-metric scope is used consistently",
            supported_filters=("period", "customer"),
            group_by=("none",), comparable=True,
            limitations=(_CCY, "refused on zero-count denominator"),
            special="avg_order_value",
        ),
        MetricDef(
            name="inventory_available_qty",
            business_meaning="summed available quantity across inventory "
                             "records (physical, not net of reservations "
                             "— reservations not modeled upstream)",
            formula="SUM(DISTINCT InventoryRecord.quantity_available)",
            grain="inventory record", unit="quantity", currency=None,
            required_sources=("InventoryRecord[quantity_available]",),
            required_evidence="quantity_available facts",
            completeness="records with non-numeric quantity are excluded "
                         "and reported",
            supported_filters=(),
            group_by=("none", "product"), comparable=False,
            limitations=("inventory records carry no effective date in the "
                         "source; period filtering is REFUSED rather than "
                         "approximated by ingestion time",),
            etype="InventoryRecord", value_attr="quantity_available",
            date_attr=None,
        ),
        MetricDef(
            name="inventory_valuation",
            business_meaning="cost-basis valuation of available inventory",
            formula="SUM(quantity_available * unit_cost) per product where "
                    "BOTH are known",
            grain="product (cost-known subset)", unit="currency",
            currency=None,
            required_sources=("InventoryRecord[quantity_available]",
                              "Product[unit_cost]"),
            required_evidence="qty and cost facts per valued product",
            completeness="ONLY products with a known unit_cost are valued; "
                         "the result is PARTIAL by construction and always "
                         "reports valued/total coverage",
            supported_filters=(),
            group_by=("none",), comparable=False,
            limitations=(_CCY,
                         "not a total inventory value: coverage is reported "
                         "and unevaluated products are NOT assumed zero",),
            special="inventory_valuation",
        ),
        MetricDef(
            name="order_invoice_coverage",
            business_meaning="how many sales orders have at least one "
                             "invoice (reconciliation exception metric)",
            formula="invoices-linked orders / all orders; missing orders "
                    "listed (bounded)",
            grain="sales order header", unit="ratio", currency=None,
            required_sources=("SalesOrder", "INVOICE_FOR_ORDER (verified)"),
            required_evidence="coverage relation ids",
            completeness="full-population metric over the snapshot",
            supported_filters=("period",),
            group_by=("none",), comparable=True,
            limitations=("coverage measures documentation completeness, not "
                         "financial exposure",),
            special="order_invoice_coverage",
        ),
        MetricDef(
            name="nonconformance_count",
            business_meaning="number of recorded quality nonconformances",
            formula="COUNT(DISTINCT Nonconformance)",
            grain="nonconformance record", unit="count", currency=None,
            required_sources=("Nonconformance",),
            required_evidence="entity ids",
            completeness="snapshot population; NC records carry no date "
                         "attribute upstream",
            supported_filters=(),
            group_by=("none",), comparable=False,
            limitations=("no date attribute upstream: period filtering is "
                         "REFUSED; product attribution requires traversing "
                         "inspection->lot->production chains and is out of "
                         "scope for v1",),
            etype="Nonconformance", value_attr=None, date_attr=None,
        ),
    )
}

# Explicitly NOT registered (do-not-invent list; surfaced by
# metric_describe so humans/EvA see WHY):
NOT_REGISTERED = {
    "cash_collections": "source contains no payment/cash-receipt records",
    "cash_received": "see cash_collections: no payment records upstream",
    "gross_profit": "requires a costing convention for cost of goods sold "
                    "(which cost, effective when); product unit_cost exists "
                    "upstream but no costing method has been agreed — not "
                    "invented in v1",
    "net_profit": "requires expenses, cost allocations and an accounting "
                  "policy; none exists upstream — not invented",
    "outstanding_receivables": "requires cash collections "
                               "(invoiced - collected); collections absent",
    "outstanding_balance": "see outstanding_receivables: payment state is "
                           "not derivable from invoice existence",
    "accounts_receivable": "requires an accounting source (AR ledger or "
                           "payments); CFDI documents are not an AR ledger",
    "recognized_revenue": "requires a revenue-recognition policy source; "
                          "invoice existence or order value does not "
                          "establish recognized revenue",
    "tax_liability": "only tax STATED on invoice documents is observable "
                     "(invoiced_tax_total); a liability needs tax rules "
                     "and filing periods, which no source provides",
    "invoice_count_by_supplier": "the CFDI source covers CUSTOMER-side "
                                 "invoicing only; supplier purchase "
                                 "invoices do not exist in any available "
                                 "dataset — refusing rather than guessing",
}


def describe(name: str | None = None) -> list[dict]:
    defs = ([METRICS[name]] if name else
            sorted(METRICS.values(), key=lambda m: m.name))
    return [{"name": m.name, "business_meaning": m.business_meaning,
             "formula": m.formula, "grain": m.grain, "unit": m.unit,
             "currency": m.currency,
             "required_sources": list(m.required_sources),
             "required_evidence": m.required_evidence,
             "completeness": m.completeness,
             "deduplication": m.dedup,
             "supported_filters": list(m.supported_filters),
             "group_by": list(m.group_by), "comparable": m.comparable,
             "limitations": list(m.limitations),
             "registry_version": REGISTRY_VERSION}
            for m in defs]

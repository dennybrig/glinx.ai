# EvA Capabilities

What v0.1.0 actually does (implemented) vs what is proposed only.
Provider for all implemented items: `deterministic-mock` — rule-based,
reproducible, no LLM.

## Implemented — question classes (EN + ES)

| intent | example | tools (calls) |
|---|---|---|
| orders per customer | "How many orders has customer SYN-CLI-1000 placed?" | resolve + view + traverse + count (3) |
| products purchased | "Which products has customer X purchased?" | view + distinct (1–2) |
| total order value (customer) | "¿Cuál es el valor total de pedidos del cliente X?" | view + sum (1–2) |
| order total | "What is the total value of sales order SYN-SO-30250011?" | view_order_total (1) |
| supplier purchase orders | "Which purchase orders belong to supplier SYN-SUP-500?" | view_supplier_orders (1) |
| invoice trace | "Which invoices are associated with order …?" | view_order_invoice_trace (1) |
| product inventory | "¿Qué inventario disponible tiene SYN-PRT-9001?" | view_product_inventory (1) |
| entity profile | "Perfil del cliente SYN-CLI-1006" | resolve + get + traverse×2 (4) |
| unresolved references | "Which business records have unresolved references?" | view_unresolved_references (1) |
| conflicts report | "¿Hay valores en conflicto…?" | view_unresolved_references (1) |
| missing information | "What information is missing?" | gaps + coverage (2) |
| freshness | "How fresh is this data?" / "Is this live?" | freshness (1) |
| coverage | "What is the ingestion coverage?" | coverage (1) |
| capabilities | "What can you answer?" | capabilities (1) |

## Implemented — behaviours

- Follow-up questions resolving anaphora ("their total value") from
  the current session only.
- Clarification instead of guessing (missing identifier, ambiguous
  tie, unresolvable anaphora).
- Honest no_data (absence ≠ zero; "absence of evidence does not
  prove absence in the enterprise").
- Refusal (exit 5): credential requests, instruction override,
  SQL/shell execution, cross-enterprise requests — EN and ES.
- Unsupported marking for future capabilities (forecasting, profit
  margin, email/PDF generation, live-system access, causal "why"
  questions).
- Evidence re-verification per answer; conflicts never silently
  resolved; Decimal financial math with method strings.

## Not implemented (proposed only — do not demonstrate)

- Live LLM interpretation (adapter exists; endpoint access blocked,
  EVA-B1).
- Time-period filters, comparisons, grouped aggregations, top-N.
  Questions asking these are marked unsupported, not approximated.
- Multi-fabric / cross-engineprise deployment, authentication
  infrastructure, web UI, streaming.
- Per-field evidence-disclosure policies; semantic (embedding)
  interpretation.

## Measured

- Evaluation: 53/53 correct; 9/9 expected abstentions; 0
  unauthorized disclosures; avg ~1.2 tool calls/question on content
  questions; full suite runtime ≈1.6 s for 53 answers (subprocess
  transport).
- Tests: 100 OK, twice consecutively. No skips.

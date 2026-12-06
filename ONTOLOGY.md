# GLINX enterprise ontology (v1)

Machine-readable source of truth: `schema/glinx_enterprise_ontology_v1.json`
(loaded + structurally validated at build time by `sophie/ontology/loader.py`).
Scope: small/mid manufacturing & distribution. Versioned: extensions bump
minor versions; the ontology file is never edited to smuggle in
enterprise-specific concepts — custom extensions are separate profiles.

## Entity types (24)

Enterprise, Party, Customer, Supplier, Employee, Product, Material,
Specification, BusinessDocument, SalesOrder, SalesOrderLine, PurchaseOrder,
Invoice, Warehouse, InventoryRecord, InventoryMovement, ProductionOrder,
ProductionLot, QualityInspection, Nonconformance, Shipment,
AccountingEntry, Document, Communication.

## Relationship types (19)

PLACED, CONTAINS_LINE, REFERENCES_PRODUCT, SUPPLIER_PROVIDES,
PO_REQUESTS_PRODUCT, PO_PLACED_WITH, INVENTORY_OF, INVENTORY_AT,
MOVEMENT_OF, MOVEMENT_FOR_ORDER, INVOICE_FOR_ORDER, INVOICE_TO_CUSTOMER,
MO_PRODUCES, MO_GENERATED_LOT, INSPECTION_EVALUATES_LOT,
INSPECTION_FOUND_NC, EMPLOYED_BY, SPEC_FOR_PRODUCT, DOCUMENT_EVIDENCES.

## Invariants (enforced by the builder, tested)

- Only entities named by source identifiers are instantiated; relationship
  targets that resolve to nothing become recorded gaps.
- A relationship exists only with a record-level evidence reference;
  schema similarity alone never creates an edge.
- Association is not causation: relationship types describe the source's
  own stated linkage (identifier in a column), never inferred causality.
- Cardinality constraints exist where the source semantics justify them
  (e.g. CONTAINS_LINE line belongs to exactly one order); where the
  corpus can legitimately violate them, violations become conflicts,
  not silent merges.
- Every entity carries `enterprise_id`; cross-enterprise edges are
  unrepresentable.

## Mapping to sources

Concrete datasets bind to ontology types through mapping profiles
(`synthetic/mappings/mr_mappings.json`): `entities[].id_from` (canonical
identifier columns), `display`, `attrs` (attribute → canonical names), and
`relationship_rules` (`src_type/dst_type/dst_id_from` or `local_row`).
Adopting a new ERP = writing a new profile, not changing code.

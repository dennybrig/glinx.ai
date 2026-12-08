---
name: glinx-knowledge-fabric
description: "Use when turning discovered data into queryable knowledge."
version: 1.1.0
author: Hermes Agent (SOPHiE v0.1.0)
license: MIT
metadata:
  hermes:
    tags: [glinx, knowledge-graph, entity-resolution, provenance, sqlite]
    related_skills: [glinx-data-discovery-engine, glinx-benchmark-accuracy, glinx-sensitive-data-protection]
---

# Evidence-Backed Knowledge Fabric Construction (SQLite, stdlib)

## When to Use

Building a persistent entity/fact/relationship store from discovered data
where every claim must cite record-level evidence and nothing may be
invented. Verified building SOPHiE v0.1.0 (EDDiE→fabric→query vertical,
106 tests, 100k-record benchmarks).

## Core procedures

1. **Contract-first upstream consumption.** Validate the discovery report
   against a versioned JSON contract before touching data; cross-check
   file counts + per-file sha256 against the actual corpus at import
   (mismatch → refuse). Partial upstream discovery propagates as partial
   downstream (exit code 4, limitations on every response), never success.
2. **Accounting invariant per dataset:** `observed = extracted + rejected +
   skipped + structural` (headers counted `structural`; multi-sheet files
   one per sheet). Turns "no silent row loss" into an arithmetic check.
3. **Canonical identity.** `canonical_key = sha256(enterprise|etype|
   namespace|normalized_source_id)`. Same literal id in different
   namespaces/systems = different entities unless config declares the
   systems share a namespace. Aliases are immutable observations;
   insufficient evidence → CANDIDATE row, never auto-merge; merges are
   explicit, chain-following (`merged_into`), and reversible.
4. **Two-pass relationship build.** Pass 1 creates all entities from their
   own rows; pass 2 applies join rules from record-identifier columns.
   Unresolved target → `reference_gap` event in an error ledger; NEVER
   invent the target entity. Never join a corrupt id directly — but
   probe the gap population first: where a near-match is
   deterministically resolvable (e.g. stripping a noise suffix finds a
   real alias for 100% of variants), emit a **scored CANDIDATE
   relationship** carrying method + evidence provenance, and still log
   the gap (the raw value stays unresolved). Candidates surface only
   via an explicit `include_candidates` view — never in strict views or
   totals. Confirmation stays an explicit decision.
5. **Atomic generations.** One build = one transaction; a generation is
   committed or abandoned (readers only see committed). Idempotence check:
   rebuild of unchanged input = 0 new facts. Fault injection
   (`FAULT_AT=build:commit|interrupt|extract:<rel>`) must leave the prior
   generation intact and queryable — test it.
6. **Fact lifecycle.** New value → current + old row superseded (keep
   both, chain via supersedes_id); FULL-snapshot absence → retracted;
   PARTIAL-snapshot absence → count, do not retract. Conflicts: first
   usable assertion in source order wins AND the conflict is always
   recorded (never silently reconciled; absence never overrides a value).
7. **Provenance chain.** Every fact/relationship → evidence row
   (dataset, rel_path, sheet, record_no, content_sha256,
   extraction_version, normalization_rule, observed_at, quality).
   learned-time (`observed_at`) ≠ business effective time
   (`effective_from/to`, NULL = UNKNOWN, never fabricated). Provenance
   coverage = fraction of current facts with a resolvable chain —
   measure it.
8. **Query surface = allowlist.** No arbitrary SQL; parameterized ops
   with bounded depth/limits; envelope carries provenance + limitations;
   `no_data` (exit 0 — absence is a complete answer) vs `partial`
   (exit 4) vs security refusal (exit 5). Static exports must always be
   labeled as not-live.
9. **Graph visualization honesty.** Self-contained HTML (inline CSS/SVG,
   no JS/network) so it is deterministic and byte-comparable in tests.
   Verified edges solid green, candidates dashed red; candidate endpoints
   are never budgeted away (the view's purpose is showing candidates AS
   candidates); truncation always disclosed; "STATIC EXPORT — not live
   enterprise data" always rendered.
10. **Independent ground truth, always.** Score joins/totals against
    expectations recomputed from RAW sources inside the test/demo
    (never from the fabric's own tables); exit non-zero unless all
    reconcile. Include deliberate corrupt-join-key fixtures proving the
    fabric records gaps instead of guessing.

## Known failure modes (all hit and fixed in v0.1.0)

- Cross-tenant disclosure: detail reads not enterprise-scoped while list
  reads were → foreign ids leak existence; fix = scope everything, return
  identical no_data (see glinx-sensitive-data-protection #10).
- Partial unique indexes are invisible to queries that don't imply the
  index predicate (`decision='confirmed'` missing → full scan per record,
  quadratic build; see glinx-sqlite-performance).
- Falsy-zero config (`if budget:` when 0 is legal) disables resource
  limits silently.
- Scrub-order: generic credential pattern swallowing specific ones
  (JWT labelled 'credential'); run specific first.
- Patch hygiene: line-merging patches produced SyntaxErrors twice —
  re-read patched regions.
- Report EXPORTS may omit columns the primary store keeps (e.g. the JSON
  export dropped `structural`, so published sums broke the accounting
  invariant while the DB closed exactly). Reconcile every published count
  by summing the primary store with SQL, never the rendered report.
- Response-envelope key names are not guessable (`order_count` vs
  `orders`) — print one live response before writing any assertion or
  consumer against it.
- A weaker-status row must not squat on a stronger status's
  partial-unique slot: a `candidate` inserted earlier in dataset order
  silently swallows the later `verified` `INSERT OR IGNORE` (verified
  count drops, no error raised). Make the stronger insert an explicit
  UPGRADE (UPDATE the candidate to verified on conflict, never the
  reverse) and keep an exact verified-count invariant assertion as the
  tripwire.
- Variant answer shapes without a data fixture ship latent crashes: a
  conflict branch returning bare strings broke every consumer calling
  `.get()`. Retain losing conflict assertions as status-tagged rows
  with their own provenance and return them structured
  (`{attr, value, evidence_id, …}`); include at least one entity that
  actually carries a conflict in the fixture set.

## Consumer side (EvA-class engines)

- Consume the fabric ONLY through the public CLI with a versioned
  envelope contract (allowlisted ops, parameter bounds, wholesale
  rejection of malformed envelopes). Never import engine code or
  open the fabric DB from the consumer process.
- Record upstream quirks AND defects verbatim in the consumer-side
  contract file with repro commands (SOPHiE-BUG-001: traverse
  direction='both' -> ProgrammingError). When the defect is later
  fixed, rewrite the quirk as FIXED but KEEP the original repro —
  release builds still carry it — and DELETE the consumer workaround
  (frozen upstream: never patch it; work around, document, disclose —
  and stop working around once authorized to fix at source).
- Prefer row-level evidence over operation-level: require every view
  row to carry `evidence_ids`, harvest them recursively into citations
  the verifier re-fetches, and fall back to an operation-level citation
  only when a row exposes none — always disclosed, never silent.

## Validation

Suite must include: contract negatives; accounting-invariant per dataset;
0-delta idempotence; fault-injection rollback + post-fault queryability;
corrupt-id gap fixtures; cross-tenant identical no_data; leakage audit
with planted secrets; business queries vs raw-source ground truth;
100k-scale accuracy run (P/R exact-pair, invented-entity count == 0).

## CD-003 additions (VERIFIED: governance, memory, temporal,
## lifecycle, maintenance — glinx.ai CD3 commits c502eb9..3adca46)

- **Governed metrics over ad-hoc aggregates.** A named registry
  (definition, formula, unit, owner, digest) fronts every business
  number; answers cite the metric id and the registry digest. Why:
  two engines computing "margen bruto" differently is a data-integrity
  incident waiting to happen; the registry makes divergence a test
  failure (contract drift), not a meeting.
- **Memory is tenant-keyed or it is a leak.** Conversational and
  analytical memory are keyed (enterprise, user) at the storage layer;
  analytical artifacts revalidate against a dependency snapshot
  (fact hashes) at reuse and recompute on drift. Never key by session
  alone.
- **Conflicts keep the losers.** Every competing claim persists
  (status='conflicted') with provenance and evidence weight; one
  resolution row per (entity,attr,generation) records whether a policy
  actually decided it (resolved=0 = OPEN, source-order fallback is
  disclosed, not hidden). Silent reconciliation is the failure mode.
- **Bitemporal facts:** valid-time (effective_from/to) beside
  known-time (observed_at); view_history answers as-of questions by
  replaying generations — no UPDATE-in-place destroys history.
- **Candidate lifecycle:** proposed→confirmed|rejected→reopened, every
  transition a candidate_review row with an accountable principal
  (decided_by mandatory; machine plans are refused by contract).
  Rejected edges are never resurrected by rebuilds.
- **Maintenance = detection with named predicates.** A
  view_stale_dependencies-style report lists stale embeddings (hash
  moved OR passage's document version superseded), orphaned vectors,
  dangling candidates (target revoked/merged), superseded-version
  mentions — and mutates nothing. Critical: the QUERY side must
  exclude exactly what the report lists; a CD3 bug was dense search
  still serving superseded-version embeddings (per-passage hash
  checked, document version not). Exclusion and report must share one
  SQL truth.
- **Ingest pitfall:** Path.rglob + is_file() FOLLOWS symlinks — a doc
  root can be made to read outside the declared boundary. Filter
  `not p.is_symlink()`, count them, disclose in limitations.

## CD-004 failure modes (monorepo, VERIFIED at d62ca4f)
- Mapping profiles RENAME attributes (cantidad_disponible ->
  quantity_available): acceptance assertions must use the mapped attribute
  name; read one live fact row before writing expectations.
- Supplier/customer attribution is realized as RELATIONSHIPS
  (PO_PLACED_WITH...), not supplier_id facts — corrections materialize as
  new relationships in comparisons.
- resolve_source_identifier takes the RAW alias id_type ('Supplier:ERP')
  and returns canonical_entity_id; a plain 'Supplier' silently no_datas.
- error_log (reference gaps) is CUMULATIVE across generations: assert
  'exactly one gap recorded for X' and 'gap evidence preserved after
  correction', not 'gap disappears when fixed'.
- Comparison envelopes nest counts under facts/entities/relationships/
  classification; consumers written against guessed top-level keys fail.

## Provenance / reference implementation

/home/glinx-admin/Desktop/SOPHiE v0.1.0 (commits 20b6309..c6ed2fb release,
see CHANGELOG.md): sophie/contracts, ingestion, identity,
knowledge/builder.py, query/api.py, security/policy.py,
scripts/business_queries_demo.py, reports/SOPHiE_v0.1.0_ACCEPTANCE.md.
VERIFIED on this host (synthetic grade; corporate use NO-GO by policy).

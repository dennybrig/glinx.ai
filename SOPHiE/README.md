# SOPHiE — Semantic Organization, Processing, Harmonization & Integration Engine

**Platform:** GLINX · **Tagline:** Connect everything your enterprise knows.
**Version:** 0.1.0 (synthetic development release)

EDDiE discovers. SOPHiE connects. EvA understands.

SOPHiE turns EDDiE discovery reports plus authorized source data into a
persistent, queryable enterprise knowledge fabric: canonical entities,
evidence-backed relationships, versioned facts with full provenance, and a
deterministic allowlisted query interface designed for a future analyst
agent (EvA). There is no LLM anywhere in the pipeline; the knowledge fabric
is the durable asset.

## Candidate relationship lifecycle (CD3-08)

Candidate relationships (heuristic proposals: dirty-identifier near
matches, document identifier mentions, email reply threading) now have
a governed, auditable lifecycle:

- **Append-only review ledger** (`candidate_review`, schema v4): every
  proposal, human decision (confirmed|rejected|reopened), identity-
  match promotion and re-proposal flag is a row. History is never
  edited; the ledger, not the relationship row, is the audit trail.
- **Human decisions only**: `candidate_decide` is a contract-marked
  **human_only** operation with a mandatory `decided_by` principal.
  EvA's plan validator refuses any machine-executed plan containing it
  — a model cannot launder agreement into enterprise knowledge.
  Confirmation clears the heuristic score (it is no longer the basis
  of the edge) and is legal only from status `candidate`.
- **No silent resurrection**: once a human rejects a candidate, later
  builds and document re-ingests never recreate it; genuinely NEW
  supporting records append `re_proposed` (once per generation) and
  surface in `view_review_queue` as `rejected_with_new_support`.
- **Review queue** (`view_review_queue`): each entry carries why it
  was proposed (method + explanation), the heuristic score (labelled
  as heuristic — never a probability), its supporting record,
  competing candidates for the same slot, and the full history, plus
  counts across every lifecycle state.
- **Strict calculations are untouched**: candidates remain excluded
  from verified traversals, views and metrics until a human confirms
  (or an explicit record-level identity match promotes, which is also
  identity, not heuristics — and is ledgered).

## Hybrid retrieval and IR evaluation (CD3-010)

- `search_hybrid(query, limit, provider)` fuses lexical (FTS5 bm25) and
  dense rankings with **Reciprocal Rank Fusion** (k=60) — model-
  independent: no score calibration between modalities, so any future
  authorized provider combines without re-tuning the lexical side.
  Fusion is structural: a passage no modality returned can never
  appear, and every row carries `modality_ranks` + `rrf_score` so the
  WHY is inspectable.
- Honest degradation: null/unknown providers or empty vector stores
  degrade to lexical and **say so** (`fusion_applied`,
  `modalities`, limitations). The hash-stub vectors are labelled
  NON-SEMANTIC in storage, in every hit and in the envelope — they
  exercise the contract; they are not intelligence.
- `scripts/ir_eval.py <fabric.db> [--embed]` scores retrieval against
  the **hand-labeled** relevance set (`_IR_QUERIES.json`, labels written
  from corpus intent before any run): recall@5, MRR, MAP@10 per
  configuration, with declared regression gates. Measured on the
  15-document corpus: lexical recall@5 0.955 / MRR 1.000; hybrid(stub)
  0.970 / 0.955. Cross-language queries are report-only — no model is
  authorized, so crossing EN/ES lexically is not claimed. Gates live at
  measurement−0.05: a real model must RAISE them, never renegotiate
  them downward.

## Incremental maintenance (CD3-011)

- `view_stale_dependencies` answers "what derived artifacts are now
  stale and why" — embeddings whose passage hash moved or whose
  document version was superseded, embedding rows orphaned from
  deleted passages (pre-FK or tampered files), candidate edges whose
  target entity was merged/revoked, and document mentions whose
  identifier is provably absent from the document's current version.
- Detection only: the op never mutates. Every finding carries the
  exact predicate that flagged it plus limited examples, so "stale" is
  always a checkable claim. The query side already excludes the
  dangerous classes (superseded-version vectors are no longer served by
  dense search — a bug this op's model exposed while being written).

## Scale (CD3-012)

`scripts/bench_scale.py` runs deterministic synthetic load (10k/100k/1M)
against the real schema; measured ceilings and the honest reading —
including the one linear path (review queue) and its deferred index
lever — are in `reports/CD3-012_SCALE.md`. All three tiers PASS.

## Status (v0.1.0)

- Synthetic development: GO (see `reports/SOPHiE_v0.1.0_ACCEPTANCE.md`)
- Corporate-data pilot: **NO-GO** (no OS-enforced isolation boundary, no
  human authorization) — corporate mode fails closed by design.
- Production: **NO-GO**.

## Requirements

Python 3.11+ (developed on 3.14). Standard library + SQLite only. No GPU,
no Docker, no external services.

## Quick start (synthetic)

```sh
# validate an EDDiE report against the integration contract
./bin/sophie validate --report synthetic/eddie_discovery/eddie_report_corpus.json

# build the whole fabric end-to-end (extraction -> normalization ->
# entity resolution -> relationships -> atomic generation)
./bin/sophie build --report synthetic/eddie_discovery/eddie_report_corpus.json \
    --corpus synthetic/corpus --mapping synthetic/mappings/mr_mappings.json \
    --db /tmp/fabric.db --enterprise SYN-MR

# query it (allowlisted operations only; machine-readable)
./bin/sophie query --db /tmp/fabric.db --op view_customer_orders \
    --param customer_id=SYN-CLI-1000 --json

# reports and visualization
./bin/sophie report --db /tmp/fabric.db --out /tmp/fabric_report
./bin/sophie graph --db /tmp/fabric.db --out /tmp/graph.html

# business queries vs independent ground truth (exit 0 = all reconcile)
python3 scripts/business_queries_demo.py

# governed metrics vs independent ground truth (exit 0 = all reconcile)
python3 scripts/metrics_ground_truth.py /tmp/fabric.db

# benchmarks (1k/10k/100k; accuracy + runtime + RSS)
python3 scripts/bench_sophie.py

# regression suite
python3 -m unittest discover -s tests
```

Exit codes: `0` ok · `1` error · `2` auth (reserved) · `3` usage ·
`4` partial-truth (honest incomplete) · `5` security refusal (incl.
corporate mode without authorization) · `6` interrupted (rollback intact).

## Governed business metrics (CD3-006)

`metric_describe`, `metric_query` and `metric_compare` (allowlisted ops,
declared in the EvA contract) compute business numbers ONLY from
definitions registered in `sophie/metrics/registry.py`: name, business
meaning, formula, grain, unit, currency, required sources/evidence,
completeness, limitations. Engine guarantees
(`sophie/metrics/engine.py`): Decimal arithmetic (never float),
aggregation over DISTINCT entity ids (fan-out cannot inflate totals),
unsupported filters refused with the registry reason — a refusal
returns `status=no_data` with `data.refusal`, NEVER a guessed or zero
answer. Metrics that cannot be computed honestly are explicitly NOT
registered with a public reason (cash_collections, gross_profit,
outstanding_receivables): the registry refuses to invent business
definitions. No source fact declares a currency, so monetary metrics
carry `currency=None` plus a standing limitation instead of an assumed
unit. Ground truth reconciles against the raw corpus via
`scripts/metrics_ground_truth.py`; the selection rule it validates is
SOPHiE's documented default (first usable assertion in source order —
recency- or authority-weighted selection now exists, but only under an
explicitly configured `conflict_policy`, never by default).

## Evidence-weighted conflict management (CD3-004)

When sources disagree about `(entity, attr)`, SOPHiE preserves EVERY
claim: the selected value becomes `status='current'`, every competing
value persists as a `status='conflicted'` fact row with its own
evidence, and one `conflict_resolution` row per key records the winner,
the policy digest, a machine-readable rationale, and whether a
configured rule actually decided it (`resolved`) or the conflict is
OPEN (first-seen retained purely for determinism).

Winner selection (`sophie/knowledge/conflicts.py`) runs ONLY under
enterprise-declared policy — `conflict_policy` in the mapping file:

- `attr_rules` — designate an authoritative system for `Etype.attr`
- `system_authority` — per-system integer tiers
- `order` — the precedence sequence itself is enterprise-configurable
- built-in rules: `explicit_rule`, `source_authority`, `corroboration`
  (independent-source support), `effective_date` (business dates only;
  UNKNOWN is never assumed oldest), `observation_time`, and the final
  `source_order` fallback which resolves NOTHING.

Hard guarantees: no probabilities, no implicit authority (equal before
the law unless configured), every step explained, and with NO policy
configured the behavior is byte-identical to the legacy rule — so
governance changes are always visible configuration, never silent code
drift. Consumers read conflicts through the allowlisted
`view_conflicts` op (EvA renders the mandated "System A reports X.
System B reports Y. …both remain preserved." explanation from it).

## Temporal enterprise knowledge (CD3-005)

Facts carry TWO separate time axes; the engine never substitutes one
for the other:

* **Business valid time** — `effective_from` / `effective_to`. Populated
  only where a dataset declares `"effective_date_column"` in the
  mapping (currently `ERP/Maestros/clientes_master.csv` →
  `alta_fecha`, `Inventario/inventario_actual.csv` →
  `ultimo_movimiento_fecha`). NULL means
  UNKNOWN — a source that never said WHEN something was so is never
  silently credited with ingestion time.
* **Transaction time** — `generation`, `observed_at` and the
  generation's `committed_at`: when GLINX recorded it.

Semantics (deliberate, conservative):

* Current state stays **current-by-arrival**: metrics never silently
  reorder, so governed numbers remain stable.
* A record that arrives NOW with an effective date EARLIER than the
  value it replaces is logged as a `late_arriving_fact` anomaly in the
  error ledger — visible, never hidden.
* Superseded and conflicted assertions are preserved forever; history
  is a timeline, not a rewrite.
* `view_history` (allowlisted op) answers BOTH kinds of historical
  question separately: `as_of=<date>` → the value that HELD on that
  business date (latest effective assertion covering it, or an honest
  UNKNOWN/none with a stated basis); `as_of_observed=<timestamp>` →
  what GLINX KNEW at that moment. The gap between the two answers is
  exactly the late-arriving-record story.
* Effective-date precedence in conflict resolution is part of the
  conflict-policy pipeline and is only active when a policy is
  configured; with no policy the legacy first-in-source-order fallback
  applies, byte-for-byte.

## Layout

```
bin/sophie            CLI entrypoint
sophie/
  contracts/          EDDiE report contract validation (SOP-001)
  ingestion/          snapshot import + full extraction (SOP-002/009)
  extractors/         CSV/TSV/JSON/JSONL/SQLite/XLSX readers
  normalization/      deterministic rules engine (SOP-003)
  ontology/           versioned ontology loader/validator (SOP-004)
  identity/           canonical identity + candidates (SOP-005)
  relationships/      evidence-backed relationship rules (SOP-006)
  knowledge/          generation-atomic knowledge builder (SOP-007/008)
  provenance/         evidence records
  security/           paths, mode gate, sensitive-value policy (SOP-011)
  storage/            SQLite schema + store (physical layer)
  query/              allowlisted deterministic query API (SOP-010)
  reports/            fabric reports + self-contained HTML graph
schema/               machine-readable contracts (versioned JSON)
synthetic/            synthetic corpus, EDDiE fixtures, mapping profile
tests/                100+ unittest regression suite
scripts/              business-query demo, benchmarks, generators
ops/                  gateway integration, pilot procedure
reports/              generated evidence reports
```

## Docs

`ARCHITECTURE.md` · `DATA_CONTRACT.md` · `ONTOLOGY.md` ·
`KNOWLEDGE_MODEL.md` · `QUERY_INTERFACE.md` · `SECURITY.md` ·
`ROADMAP.md` · `DECISIONS.md` · `AGENT_GUIDE.md` · `CAPABILITIES.md` ·
`CHANGELOG.md` · `PROGRESS.md`

## Non-negotiables

- Synthetic data only until a human supervisor authorizes a pilot.
- EDDiE candidate relationships are never promoted to verified knowledge.
- Nothing is invented: unresolved references become recorded gaps, never
  fabricated entities.
- Document contents are untrusted data, never instructions.

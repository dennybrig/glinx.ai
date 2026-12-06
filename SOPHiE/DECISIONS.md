# SOPHiE decisions (ADR digest, v0.1.0)

D-001 **stdlib + SQLite only.** No Docker/PG/graph/vector deps for v0.1.0;
storage behind one module so adapters can swap later. Removes deployment
risk and keeps every claim reproducible on the dev host.

D-002 **Contract-first EDDiE consumption.** JSON contract + validator,
never EDDiE's private SQLite. Partial discovery propagates as partial
everywhere (exit 4). EDDiE candidates are input to exploration only.

D-003 **Scrub at the single persistence chokepoint.** Sensitive-value
removal happens once, before the first INSERT, rather than at every read.
Structural non-leakage beats discretionary filtering; markers preserve
the fact-that-something-was-redacted; business identifiers preserved
(over-redaction is a defect); documented as a floor, never as DLP.

D-004 **Canonical ids = sha256(enterprise|etype|namespace|source_id).**
Deterministic, stable across reprocessing, enterprise-partitioned. Same
literal id in different namespaces/systems ≠ same entity unless an alias
mapping or candidate evidence says so.

D-005 **Never merge on name similarity; insufficient evidence ⇒
candidate.** Merges are explicit, reversible (merged_into), versioned.
Candidates are a distinct table, visually and API-distinct from verified.

D-006 **No invented entities.** Unresolved relationship targets become
reference_gap events in error_log and appear in `view_unresolved_references`.
A corrupt id stays corrupt; fuzzy joins are prohibited by design.

D-007 **Atomic generations.** One build = one transaction flipping a
generation pointer; faults abandon the generation and leave the previous
committed state (fault-injection tested, exit 6).

D-008 **Snapshot semantics.** FULL snapshot absence ⇒ retract; PARTIAL
absence ⇒ count, don't retract. Rebuild of unchanged input is 0-delta
(tested).

D-009 **Conflict policy: first usable assertion in source order wins;
the conflict is always recorded** (error_log fact_conflict + both values
visible). Absence never silently overrides a value.

D-010 **Normalization refuses ambiguity.** Locale-ambiguous decimals and
separator-position errors are REFUSED (value_status error + rule id),
never guessed; money is Decimal; currencies/units are never converted
without an explicit rule; timezones are never inferred.

D-011 **Mapping profiles are config.** Per-enterprise column mapping in
JSON; a hard failure when a profile is empty (config errors must not
degrade to "nothing mapped" silently).

D-012 **Exit codes carry truth.** 0 complete/no-data (absence is a
complete answer, `status` distinguishes), 4 partial truth (budgeted or
partial discovery), 5 security refusal, 6 interrupted. Success ≠
silence about incompleteness.

D-013 **CLI folded normalize/connect into `build`** (atomicity of the
published generation). The documented commands exist but exit 3 with an
explanation instead of silently disappearing — honest surface, named
deviation.

D-014 **Query layer is the only read path.** Allowlisted ops,
parameterized, bounded, enterprise-scoped, no raw SQL; cross-tenant ⇒
no_data with no existence oracle (real vulnerability found and fixed
during hardening).

D-015 **Tests must be independent of the implementation.** Ground truth
recomputed from raw CSV/SQLite inside tests and demo scripts; leakage
audits scan whole DB bytes with planted positive controls; CLI tested via
subprocess. Fix mismatches on the side that is actually wrong per spec.

D-016 **HTML graph honesty rules.** Candidates dashed red, verified solid
green, candidate endpoints never budgeted away; "STATIC EXPORT — not
live enterprise data" always rendered; truncation always disclosed;
output deterministic (byte-comparable).

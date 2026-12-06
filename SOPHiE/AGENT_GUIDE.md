# Agent guide — consuming SOPHiE (for EvA and other GLINX agents)

1. **Interface.** Use `schema/sophie_tool_spec_v1.json` operations (via
   `sophie query --op ...` or the Python `QueryAPI`). Never open the
   SQLite file directly, never issue SQL, never read source corpora.
2. **Trust semantics.**
   - `status=ok` facts are verified against record-level evidence.
   - Candidate relationships exist only where explicitly included
     (`include_candidates`); presenting one as verified is a defect.
   - `no_data` is authoritative absence *for the queried tenant and
     snapshot* — say so; do not extrapolate.
   - `partial` + exit 4 means coverage is limited: disclose it.
   - `view_unresolved_references` lists what the fabric deliberately did
     NOT connect. Gaps are findings, not noise.
3. **Provenance is mandatory in answers.** Every answer should carry
   evidence references (`evidence` op) and the snapshot/freshness block
   from the envelope. The export is static: answers describe the snapshot,
   not live state.
4. **Calculations.** Use `view_order_total` (Decimal, matches_header
   flag) rather than recomputing yourself; report method + evidence.
5. **Refusals are informative.** Exit 5 = policy/security refusal (e.g.
   corporate mode without authorization) — stop, surface, never retry
   with weakened settings. Exit 3 = usage error.
6. **Conflicts.** Conflicting attributes are returned with both values
   and conflict records; present both, don't average, don't pick.
7. **Identity.** Resolve source identifiers via
   `resolve_source_identifier`; a `candidate` resolution means "two
   records may be the same entity — unverified".

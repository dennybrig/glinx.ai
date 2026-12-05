# EDDiE Architectural Decision Records

## ADR-001: Standard-library-only core
- Status: accepted
- Decision: The core discovery engine uses only the Python standard library.
- Why: EDDiE must run on air-gapped enterprise hardware with zero install
  friction. Optional adapters (parquet, 7z, etc.) may declare extras but the
  core pipeline must never require them.
- Consequence: format adapters implement their own parsing (zipfile +
  ElementTree for OOXML, struct for image headers, etc.). Larger ecosystems
  (pandas, openpyxl) are explicitly not dependencies.

## ADR-002: SQLite (WAL) for persistent discovery state
- Status: accepted
- Decision: All discovery metadata lives in a single SQLite database with
  WAL journaling. Access goes through a DataStore abstraction so a
  PostgreSQL backend can be introduced later.
- Why: zero-dependency persistence, transactional, queryable for reports.

## ADR-003: SQLite concurrency — single connection, fetch inside the lock
- Status: accepted (supersedes naive _LockedConn execute façade)
- Date: 2026-12-05
- Problem: incremental scans intermittently re-tagged unchanged files as
  "new". Instrumentation proved `DataStore.file_state()` returned None for
  rows that existed. Root cause: pysqlite caches prepared statements per
  connection keyed by SQL string. `_LockedConn.execute()` released the lock
  before `fetchone()`, so a second worker thread executing the same SELECT
  called `sqlite3_reset()` on the shared sqlite3_stmt and corrupted the
  first thread's pending fetch. Flaky by nature (20-50% repro under load).
- Options evaluated:
  1. Dedicated DB-owner thread + queue — correct but heavy; SQLite
     serializes writes anyway, so it buys nothing here.
  2. Per-worker connections + WAL — true read concurrency, but adds
     transaction/visibility rules and busy handling; premature because the
     bottleneck is filesystem I/O and hashing, not SQLite reads.
  3. Chosen: one shared connection; every concurrent read executes AND
     fetches atomically under the connection lock (`DataStore.query()`).
     Simplest change that makes the race structurally impossible.
- Verification: `tests/test_db.py` stress test (fails deterministically on
  the old code, passes after fix); 20 consecutive incremental scans with
  0 spurious new/changed; full CLI second scan reports "59 unchanged, 0 new".
- Rule: never write `conn.execute(...).fetchone()/.fetchall()` reachable
  from worker threads; use `DataStore.query()`.

## ADR-004: Signature-first file identification
- Status: accepted
- Decision: Magic-byte signatures override declared extensions; OOXML zip
  subtypes (.docx/.xlsx/.pptx) are resolved by entry inspection when the
  header is ambiguous, extension agreement otherwise.
- Why: enterprise data routinely has wrong/missing extensions; identification
  must reflect content, not names.

## ADR-005: Incremental scan semantics
- Status: accepted
- Decision: An incremental run resumes the latest completed scan id. A file
  is "unchanged" iff its recorded size, mtime_ns and sha256 match and its
  row status is ok; unchanged rows are kept alive via visit_seq so deleted
  files can still be marked gone. `--fresh` starts a new scan instead.
- Why: preserves inspection work and enables resumability after interrupt.

## ADR-006: Classification requires evidence
- Status: accepted
- Decision: deterministic keyword/directory/schema rules; no category is
  emitted without at least one evidence token; confidence capped at 0.95;
  LLM assistance is an optional pluggable interface pointed only at an
  explicitly configured local endpoint.
- Why: enterprise reports must distinguish verified facts from inference.

## ADR-007: Sensitive findings stored masked
- Status: accepted
- Decision: PII detectors (email, MX phone, RFC, CURP, credit card w/ Luhn,
  US SSN, secret assignments) persist type, count, and masked examples only.
- Why: the discovery DB and reports must never become a copy of the
  sensitive data they describe.

## ADR-008: HTML reports are self-contained and escaped
- Status: accepted
- Decision: no JavaScript, no external assets; every source-derived value
  passes through html.escape().
- Why: reports are opened on operator workstations/mail clients; discovered
  content is untrusted (test corpus contains deliberate XSS material).

## ADR-009: Separate cumulative inventory from latest-run deltas (v0.1.1, EDD-001)
- Status: accepted
- Decision: `scans.files_seen/bytes_seen/errors` are CUMULATIVE current
  inventory; new columns `run_new/run_changed/run_unchanged/run_errors/
  run_gone` hold the latest execution only. `status` and reports compute
  live totals from the `files` table (`DataStore.scan_totals`) rather
  than trusting any cached counter.
- Why: v0.1.0 overloaded one counter; an incremental run then appeared to
  report "0 files". Counters that disagree with the table they summarize
  are a class of bug; computing from the table removes the class.
- Consequence: every consumer sees identical numbers in status,
  inventory, and report (asserted by acceptance tests).

## ADR-010: Uniqueness by logical identity, not delete-and-reload (v0.1.1, EDD-002)
- Status: accepted
- Decision: define a logical identity per analytical record and enforce
  it with UNIQUE indexes (inspections(file_id), classifications
  (file_id,category,method), sensitive(file_id), entities(scan_id,
  etype,value,file_id), relationships(scan_id,file_a,file_b,basis)).
  Writers upsert or ignore; migration dedups then creates indexes;
  execution history stays in `events`.
- Why: "delete all rows for scan then reinsert" loses provenance and is
  unsafe mid-stage; identity indexes make duplication impossible at the
  storage layer, independent of caller correctness.
- Consequence: repeated analysis provably cannot grow logical counts
  (acceptance test runs analysis 3×).

## ADR-011: Quality score NULL means NOT_ASSESSED (v0.1.1, EDD-005)
- Status: accepted
- Decision: quality is a dimension vector (readability, structure,
  completeness, consistency, coverage, readiness) plus a composite over
  ASSESSABLE dimensions only. Files whose content EDDiE cannot read
  deeply (metadata-only adapters, unsupported formats) get score NULL —
  they are excluded from averages, listed separately, and never credited.
- Why: v0.1.0 gave unsupported files a flattering 0.95 and corrupted
  files 0.65 — an average of 0.964 across the corpus actively misled the
  reader. Absence of evidence must render as absence, not as quality.
- Consequence: reports must show `files_scored` and
  `files_not_assessed` side by side; averages without coverage are
  considered misreporting.

## ADR-012: Canonical content identity gates analysis (v0.1.1, EDD-006/008)
- Status: accepted
- Decision: exact-duplicate detection (FULL SHA-256 only) assigns a
  `content_id` with a canonical file. Relationship/entity analysis runs
  on canonical ids; duplicate copies never relate to each other or
  inflate counts. Head+tail hashes NEVER grant identity. All file rows,
  locations and provenance are preserved; nothing is deleted; access
  context per location is untouched.
- Why: v0.1.0's 48 "relationships" included pairs that were literally
  the same content in two folders. Deduping analysis by content identity
  restores meaning without touching the source.

## ADR-013: Stage state as a first-class contract (v0.1.1, EDD-004/010)
- Status: accepted
- Decision: every analytical stage records
  running/completed/completed_partial/failed per scan in `scan_stages`;
  an absent row means NOT_EXECUTED. Reports render stage status per
  section and set `summary.pipeline_partial`. A failed stage must render
  FAILED with its error — never as an empty section.
- Why: "0 findings" and "never looked" are different truths; conflating
  them is exactly how v0.1.0's reports implied clean data after failed
  passes.

## ADR-014: Keyed HMAC pseudonyms replace lossy masking (v0.1.2, EDD-014/018)
- Status: accepted
- Decision: identity-bearing values (e-mail, phone_mx, rfc_mx, curp_mx,
  ssn_us) are persisted as `{etype}@{key_version}~TAG` where
  `TAG = base32(HMAC-SHA256(K, scope‖key_version‖etype‖norm(v)))[:16]`.
  Matching stays deterministic within a (key, scope, type) triple;
  display masks are never identity keys. Credentials and payment cards
  are never pseudonymized — full redaction only.
- Why: first-char+domain masks collapsed distinct addresses (false
  merges → false relationships) while remaining human-recognizable
  (protection failure). A keyed MAC gives injective-enough,
  domain-separated, linkable-within-scope identity. Pseudonyms remain
  confidential — never described as anonymous (re-identification is
  possible for the key holder by design).

## ADR-015: Syscall-level safe access, not path checks (v0.1.2, EDD-016)
- Status: accepted
- Decision: all source reads go through `eddie/safefile.py::SafeRoot`
  — component-wise `openat`+`O_NOFOLLOW` from a held root descriptor,
  `fstat` validation on the opened fd, regular-file-only (O_NONBLOCK on
  the final open so FIFOs cannot block), bounded reads, and
  (dev,ino,size,mtime_ns) pinning of the discovered file.
- Why: a path-resolution check before `open()` is a TOCTOU check, not a
  control — an attacker with write access to the source tree can
  substitute a symlink or file in the window. Residual gap (documented):
  stdlib APIs that re-open by path (mailbox, SQLite URI) validate via a
  safe fd first but cannot be opened by fd; app-level guards are
  defense-in-depth, never a substitute for the OS boundary.

## ADR-016: Generations + atomic publication for analytical results (v0.1.2, EDD-022/020)
- Status: accepted
- Decision: each analytical stage owns a monotonically increasing
  generation per scan. Publishing = one transaction: delete old
  generation rows, insert new rows tagged gen, flip the `meta`
  pointer, record stage state. Readers resolve current rows via the
  pointer. Staleness is a separate flag set by change invalidation;
  `--resume` requires completed AND fresh AND identical policy hash
  (SHA-256 fingerprint of stage options).
- Why: delete-then-insert (and upsert-only) lifecycles both failed the
  supervisor's tests in different directions (inconsistent windows;
  obsolete rows surviving as "current"). Fault injection at three
  points proves rollback keeps the previous generation current.

## ADR-017: Bounded index-driven relationship discovery (v0.1.2, EDD-019/021)
- Status: accepted
- Decision: inverted indexes (value→canonical-files, column→files) with
  posting-list caps, generic suppression (floor max(2, 25 % of corpus)),
  explicit budgets (candidate pairs, relationships, time), rare-first
  deterministic expansion; exhaustion ⇒ completed_partial + coverage
  note. Relationship kinds are explicit (structural_similarity /
  shared_entity_reference / candidate_join) and persisted in `basis`.
- Why: the v0.1.1 double loop is quadratic in file count and
  unbounded in kept pairs (measured: 3.48 s and 1.47 GB at only 3 000
  files). Suppression floor ≥ 2 because a value shared by exactly two
  files is the strongest pairwise evidence; "generic" must mean common,
  not merely shared.

## ADR-018: Cardinality stays UNKNOWN without row-level evidence (v0.1.2, EDD-021)
- Status: accepted
- Decision: relationship records carry a cardinality field that is
  `unknown (…)` unless sample rows provide uniqueness+multiplicity
  evidence, in which case `possible_1:1 (…NOT verified)` — the phrase
  "possible", never a claim. Candidate joins always say VERIFY.
- Why: distinct-value overlap cannot prove 1:1 row correspondence;
  v0.1.1 evidence strings implied more than the data supported.

## ADR-019: Legacy databases are rebuilt, not scrubbed (v0.1.2, §4)
- Status: accepted
- Decision: no attempt is made to erase historical values from SQLite
  pages/WAL/backups (proven impossible by positive-control test:
  deleted-row bytes persist in pages). Corporate environments with
  pre-v0.1.2 databases rebuild a fresh protected DB from the authorized
  source; old DBs are retained as protected historical artefacts or
  destroyed by documented admin action with explicit approval. The
  synthetic acceptance DB is preserved untouched as evidence.
- Why: "updating/deleting rows" provides no confidentiality guarantee
  on SQLite; pretending otherwise would be a false control.


## ADR-020: Execution disposition is separate from analytical outcome (v0.1.3, EDD-029/030)
- Context: on `--resume`, a previously partial inspection stage was
  skipped as "already done" and the pipeline declared completed success
  — the skip disposition erased the analytical history (confirmed defect
  in human acceptance).
- Decision: a stage record carries `status` (executed | skipped) and an
  independent `analytical_outcome` (completed | completed_partial |
  failed | not_assessed). A skipped stage carries forward its prior
  outcome; the pipeline overall outcome is computed from analytical
  outcomes only. Cumulative unresolved inspection errors are exposed in
  `provenance.unresolved_errors` and force `partial`.
- Consequence: `skipped_already_completed` was renamed to `skipped`
  (one test assertion updated and strengthened with the new field);
  resume can never launder incomplete analysis into success.

## ADR-021: Report freshness has its own dependency authority (v0.1.3, EDD-027)
- Context: the report stage reused the generic stage-freshness check,
  which ignores destination, formats and artifact existence — analytical
  generations advanced while reports stayed "completed", and a deleted
  artifact still counted as reuse.
- Decision: report reuse requires a dedicated fingerprint match over
  {inventory revision, per-stage analytical generations, policy versions,
  coverage/failure states, requested formats, destination, report schema
  version} AND existence of every expected artifact. Regeneration never
  overwrites history: same-second collisions append `-2`, `-3`…
- Consequence: reports are always distinguishable current vs historical,
  and a missing file is a regeneration trigger, never a success.

## ADR-022: Tag-length fix via domain-separated scheme, never silent migration (v0.1.3, EDD-028)
- Context: the CLI advertised a 128-bit HMAC tag while the implementation
  truncated to 16 base32 chars (80 effective bits).
- Decision: tags are 26 base32 chars (130 bits, ≥128 required) and the
  scheme constant `PSEUDONYM_SCHEME="p2-t130"` is mixed into the MAC
  message. Legacy 80-bit tags therefore remain computationally
  unreachable even under the same key — the two schemes can never be
  silently mixed in one dataset. `PROTECTION_VERSION` bump makes affected
  stages stale automatically; no automatic conversion is offered
  (conversion would fabricate cross-scheme linkage).
- Consequence: pseudonyms change at v0.1.3 by design; documents now state
  pseudonymization, not anonymization, and the real bit length.

## ADR-023: Corporate mode fails closed; key policy changes propagate as fingerprints (v0.1.3, EDD-032)
- Context: ephemeral fallback keys are a synthetic-development facility;
  silently degrading corporate runs to a per-process key would break
  identity consistency invisibly.
- Decision: `EDDIE_MODE=corporate` validates the full key policy BEFORE
  any command runs (absent/unreadable/malformed/<256-bit keys, any
  group/other permission bits, version mismatch, missing or default
  scope, env-var keys all refused → exit 5 `security_refusal`, never an
  ephemeral fallback). A non-secret `rotation_fingerprint()` (HMAC over
  scheme/mode/scope/version) is baked into the sensitive/entities stage
  policy hashes, so a key/version/scope change makes exactly those stages
  stale. `keys status` remains runnable as a diagnostic (exit 5 when
  invalid) and never prints key material. Validation collects ALL
  problems before raising.
- Consequence: misprovisioned corporate runs fail loudly and early;
  rotation invalidation is automatic and metadata-discloses nothing.

## ADR-024: Agent authority flows through a policy-rendered, digest-bound ExecutionSpec (v0.1.3, EDD-033/037/038/039)
- Context: the v0.1.2 runner accepted agent-supplied source/output paths,
  trailing arguments and image/UID env overrides — every one of them a
  way for the requesting party to move the security boundary.
- Decision: agents submit structured requests naming only dataset IDs.
  The gateway (administrator-owned) validates against a policy catalog
  (image pinned by immutable digest, uid/gid>0, limits, key reference,
  explicit scope, per-agent grants, result exposure) and renders an
  ExecutionSpec; argv is built ONLY from policy over a fixed operation
  map (no interpolation of request text). The spec's digest binds its
  content; the runner re-validates and re-verifies it before exec,
  verifies an aggregate storage bound (quota or dedicated volume), and
  fails closed otherwise. Mounts are exactly three (`/source` ro,
  `/output`, key ro); unknown request fields are rejected and
  host-authority fields refused by name at any depth. The gateway is a
  scaffold: no privileged service is installed or activated.
- Consequence: agent, gateway and runtime are separate identities with
  decreasing authority (ops/ADMIN_BOUNDARY.md §1); request logic is
  fully testable without a container runtime, while OS-enforcement
  remains a separately verified admin gate — mocked tests never claim
  OS isolation.

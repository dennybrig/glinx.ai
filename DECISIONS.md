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

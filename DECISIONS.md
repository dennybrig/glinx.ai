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

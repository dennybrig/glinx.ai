# EDDiE Architecture

EDDiE v0.1.1 is a stdlib-only Python package. Data flows:

```
authorized source dir
      │ (read-only)
      ▼
 Scanner ──► identify (magic bytes) ──► DataStore (SQLite WAL)
   │                                        │
   ▼                                        ▼
 Adapters (24, content inspection) ──► inspections, entity hints
               │                              │
               ▼                              ▼
        classify / sensitive / quality   entities (relationships)
               │                              │
               ▼                              ▼
        Reports: JSON · CSV · Markdown · HTML(self-contained)
```

## Components

### Configuration — `eddie/config.py`
`ScanOptions` dataclass (depth, max file size, hash mode full/headtail/none,
workers, limits), project paths, JSON (de)serialization. CLI flags map 1:1.

### Persistent state — `eddie/db.py`
SQLite in WAL mode, schema v1: `scans`, `files`, `inspections`, `entities`,
`classifications`, `quality`, `sensitive`, `relationships`, `meta`.
Thread safety: single connection wrapped in `_LockedConn` (RLock);
**concurrent reads must use `DataStore.query()`** which executes and fetches
atomically — see ADR-003 in `DECISIONS.md` (pysqlite statement-cache race).
The DataStore API is the seam for a future PostgreSQL backend.

### Scanner — `eddie/scanner.py`
`ThreadPoolExecutor` bounded in-flight window (4×workers). Per-file errors
are recorded as `files.status='error'` rows; the scan continues. Symlink
loops tracked by st_dev/st_ino; symlink escapes of the authorized root are
refused and recorded. Resumable: interrupted scans are reopened; incremental
runs skip files whose size+mtime_ns+sha256 match (visit_seq keeps deleted
files detectable via `mark_gone`). Streams I/O; never holds file contents
beyond bounded head/tail reads.

### File identification — `eddie/identify.py`
Magic-byte table (PDF, OOXML, OLE, images, archives, SQLite, gzip...) with
extension fallback and heuristic last resort. OOXML zip subtypes resolved to
`.docx/.xlsx/.pptx`. Content overrides declared extension.

### Adapters — `eddie/adapters/`
`Adapter` ABC: `applies(ctx)` / `run(ctx) -> payload`. Registry keyed by
detected type. All parsing is data-only: no scripts, macros, queries or
archive extraction are ever executed. Payloads are JSON-serializable dicts
stored in `inspections`. New formats = new adapter module + registration;
no core changes.

### Analysis — `eddie/analyze.py`
Batches uninspected files through adapters; extracts entity hints
(identifiers, names, schema signatures) into `entities`.

### Classification — `eddie/classify.py`
Deterministic weighted keyword rules over path + names + column names +
metadata. Every classification carries category, confidence ≤0.95, evidence
tokens, method, limitations. Multiple categories allowed. `LLMClassifier`
is an interface stub for a locally configured endpoint — never required,
never cloud.

### Sensitive detection — `eddie/sensitive.py`
Regex + checksum detectors (Luhn for cards). Persists only type, count, and
masked examples (ADR-007).

### Quality — `eddie/quality.py`
Per-file score from completeness, structure soundness, naming,
type-detectability; feeds report priorities.

### Entity/relationship discovery — `eddie/entities.py` (v0.1.2 rewrite)
Bounded, index-driven (EDD-019/021, ADR-017): inverted indexes map
identifier values→canonical files and schema columns→files (no pairwise
file loop). Generic values/columns (shared by >25 % of the corpus) are
suppressed so they cannot fabricate relationships; posting lists and
candidate-pair expansion are capped; budgets (candidate pairs,
relationships, time) are explicit and exhaustion yields
`completed_partial` with a coverage note, never silent truncation. Three
explicit kinds are persisted in `relationships.basis`:
`structural_similarity`, `shared_entity_reference`, `candidate_join`.
Cardinality is UNKNOWN without row-level uniqueness evidence (ADR-018).

### Keyed pseudonymization — `eddie/identity.py` (EDD-014, ADR-014)
HMAC-SHA256 pseudonyms with type/scope/key-version domain separation.
Provider resolves keys from `EDDIE_PSEUDO_KEY_FILE` or the project
`secrets/` default (0600), fails safe to an ephemeral per-process key
with an explicit warning, and never emits key material.

### Safe source access — `eddie/safefile.py` (EDD-016, ADR-015)
`SafeRoot` performs component-wise `openat`+`O_NOFOLLOW` from a held
root descriptor, `fstat`-validates the opened fd (regular file only,
non-blocking so FIFOs cannot hang), enforces bounded reads, and pins
`(dev,ino,size,mtime_ns)` so a file replaced between discovery and
inspection is refused with `source_changed`. Every adapter opens source
content through it (or validate-then-path where the stdlib needs a path,
with the residual race documented).

### Reports — `eddie/reports/`
Common summary model rendered to JSON (full), CSV (multi-file dir),
Markdown, and a self-contained dark-theme HTML dashboard (no JS, no
external assets, everything html.escape()'d — ADR-008). Reports separate
verified facts, inferred classifications, and unknowns.

### Generations & transactional publication — `eddie/db.py` (EDD-022, ADR-016)
Analytical stages (classify, quality, sensitive, entities) publish via
`commit_generation(scan_id, stage, gen, replace, insert, status, detail)`:
delete-previous, insert-new, flip the `meta` current-generation pointer
and record stage state in ONE transaction; any failure rolls back, marks
the stage `failed`/stale in a separate transaction, and leaves the prior
generation current (fault-injection tested via `EDDIE_FAULT_AT`).
`stage_is_fresh(scan, stage, policy_hash)` gates `--resume` on
completed AND non-stale AND identical policy fingerprint.
`invalidate_files` deletes derived rows for changed/gone files (and their
canonical twins) and marks stages stale; reports read only current
generations and expose provenance (inventory scan id + analytical
generations + stale stages).

### CLI — `eddie/cli.py`
Subcommands: discover, inventory, analyze, classify, report, status,
validate, capabilities, gen-synth, keys (`keys generate|status`, never
prints key material). Global `--json/--quiet/--db` propagate via parent
parser. Exit codes: 0 ok, 2 usage/authz error, 3 runtime error.

## Design invariants

1. Sources are read-only **through `SafeRoot`**; all writes land in the
   project data dir.
2. Nothing discovered is ever executed or interpreted as instructions.
3. Every scan operation is bounded: depth, file size, sample size,
   workers, candidate pairs, relationships, time.
4. A single bad file can never abort a scan.
5. Reports distinguish fact / inference / unknown; an unassessed item is
   never reported as clean (EDD-017).
6. Sensitive values are protected before they reach storage, reports,
   logs, exception text or entity records; credentials/PANs are redacted
   outright (EDD-013).
7. Analytical results are published atomically by generation; readers
   never observe a partial generation and a failed replacement never
   destroys the current one (EDD-022).
8. Identity is a keyed pseudonym or a business id — never a display mask
   (EDD-014/018).

## v0.1.3 — gateway, execution spec and deployment architecture (EDD-033/037–040)

```
GLINX agent account          trusted gateway (eddie-gw)             container
──────────────────           ────────────────────────────           ───────────────────────
request JSON                 eddie/gateway.py                       uid 10001 runtime
 {request_id,                1 validate (allowlists; deny-all        python3 -m eddie.cli
  agent_id,                   fields; host-authority names           (immutable image,
  dataset_id,                2 authorize against policy               digest-pinned)
  operation,                  catalog (ops/gateway_policy.json)      /source  ro
  options}                   3 render ExecutionSpec (digest-bound)   /output  rw
        │                    4 audit (append-only JSONL)             keys  ro
        ▼                    5 ops/run_readonly_docker.sh --spec     --network none
   (no Docker, no paths)        verify digest → revalidate →        --cap-drop ALL
                                 verify storage bound → exec         reports → /output/reports
```

Pipeline correctness additions: every inventory event (new/changed/gone,
incl. restores and re-canonicalisations) advances the inventory revision
and invalidates derived stages (EDD-026); stage records separate
execution disposition from analytical outcome (EDD-029); reports carry a
dependency fingerprint (revision + generations + formats + destination
+ artifact existence) and never overwrite history (EDD-027); report
provenance exposes cumulative unresolved errors and inspection revision
semantics (EDD-030/031). Identity: `p2-t130` (130-bit tags, scheme
domain separation) with mode-aware key policy (EDD-028/032). Modules:
`eddie/gateway.py` (Request/Policy/ExecutionSpec/AuditLog/Gateway),
`ops/run_readonly_docker.sh` (spec-driven boundary runner),
`scripts/build_image.sh` (image + build manifest).

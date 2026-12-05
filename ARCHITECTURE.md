# EDDiE Architecture

EDDiE v0.1.0 is a stdlib-only Python package. Data flows:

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

### Entity/relationship discovery — `eddie/entities.py`
Shared identifier values and matching schema signatures across files become
edges in `relationships` — preparation for the GLINX knowledge graph, not a
knowledge graph itself.

### Reports — `eddie/reports/`
Common summary model rendered to JSON (full), CSV (multi-file dir),
Markdown, and a self-contained dark-theme HTML dashboard (no JS, no
external assets, everything html.escape()'d — ADR-008). Reports separate
verified facts, inferred classifications, and unknowns.

### CLI — `eddie/cli.py`
Subcommands: discover, inventory, analyze, classify, report, status,
validate, capabilities, gen-synth. Global `--json/--quiet/--db` propagate
via parent parser. Exit codes: 0 ok, 2 usage/authz error, 3 runtime error.

## Design invariants

1. Sources are read-only; all writes land in the project data dir.
2. Nothing discovered is ever executed or interpreted as instructions.
3. Every scan operation is bounded: depth, file size, sample size, workers.
4. A single bad file can never abort a scan.
5. Reports distinguish fact / inference / unknown.

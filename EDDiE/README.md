# EDDiE — Enterprise Data Discovery Engine

**EDDiE** · powered by **GLINX** · v0.1.3

*Discover what your enterprise knows.*

EDDiE is the first engine of the GLINX platform. It discovers, inventories,
inspects, classifies, and characterizes an organization's information
landscape **before** that information is ingested into GLINX's semantic
knowledge and memory systems. EDDiE is a specialized instrument, not an
autonomous agent: humans and AI agents invoke it through a CLI or Python API.

## What it does

- Recursively scans an **explicitly authorized** directory (never more).
- Identifies real file types by content signature, not extension.
- Records metadata + SHA-256 fingerprints (duplicate detection) in SQLite.
- Inspects 24 formats: CSV/TSV/XLSX/JSON/JSONL/XML/SQLite/SQL dumps, PDF,
  DOCX, TXT, MD, HTML, RTF, OLE, EML, MBOX, PNG/JPEG/GIF/BMP/TIFF, ZIP/TAR/GZ.
- Classifies into 19 enterprise categories **with evidence** per finding.
- Detects sensitive information (MX RFC/CURP/phone, e-mail, card numbers,
  SSN, passwords/API keys/auth tokens/credential assignments) and
  protects it before storage: identity values become keyed HMAC
  pseudonyms; credentials and payment cards are fully redacted
  (v0.1.2 policy — see SECURITY.md).
- Scores data quality; discovers entity/relationship hints for future GLINX
  knowledge-graph engines.
- Supports incremental and resumable scans.
- Produces evidence-based reports in JSON, CSV, Markdown, and self-contained
  HTML.

## Quick start

```bash
cd ~/Desktop/EDDiE
.venv/bin/python -m venv .venv 2>/dev/null || true   # once, if .venv missing
./bin/eddie gen-synth                                 # build synthetic corpus
# comprehensive workflow, reports to an explicit destination (EDD-023):
./bin/eddie discover --source synthetic --full --report-format all \
        --out reports/run1
        #   discovery + inspection + classification + quality +
        #   sensitive-info + entities/relationships + reports, with
        #   per-stage completion states
./bin/eddie status                                    # reconciled numbers
```

`--out` directs every requested report format (json/csv/markdown/html and
the `all` expansion) to one directory; standalone `report --out` is
unchanged. `bin/eddie` is a shell launcher — invoke it directly, not
through `python`.

### Exit codes (EDD-024) — process exit == `--json` status == pipeline overall

| code | meaning |
|---|---|
| 0 | complete success |
| 1 | execution failure |
| 2 | authorization failure (unauthorized source) |
| 3 | usage error |
| 4 | **partial completion** — lower bound; see `provenance.unresolved_errors` |
| 5 | **security refusal** — corporate key policy not satisfied |
| 6 | interrupted (progress saved; re-run to resume) |


Stepwise control remains available (`discover`, `analyze`, `classify`,
`report` are individually callable and record the same stage states).

Machine-readable output for agents: add `--json` to any command.

## Layout

```
eddie/            core package (stdlib-only)
eddie/adapters/   format adapters (24 registered)
eddie/reports/    json / csv / markdown / html renderers
scripts/          synthetic corpus generator
tests/            312 automated tests incl. security + acceptance tests
data/  reports/   generated at runtime (gitignored)
eddie/gateway.py  EDD-033 restricted execution gateway (admin-deployed)
ops/              boundary runner, gateway policy template, admin procedure
```

### Modes and deployment posture

- **synthetic mode (default):** development/testing with generated data;
  ephemeral fallback keys permitted (identities then unstable across
  runs — loudly warned).
- **corporate mode (`EDDIE_MODE=corporate`):** fails closed before any
  work unless a persistent key (≥256-bit, mode 0600), explicit enterprise
  scope and pinned key version are all valid — no ephemeral degradation
  (exit 5). See SECURITY.md.
- **Agents must not run Docker or choose paths.** Approved operations go
  through the administrator-run gateway (dataset IDs, not paths) and the
  digest-verified spec runner: `ops/ADMIN_BOUNDARY.md`.

## Documentation

| File | Purpose |
|---|---|
| `ARCHITECTURE.md` | components and data flow |
| `SECURITY.md` | security model, restrictions, operational requirements |
| `CAPABILITIES.md` | format support matrix |
| `AGENT_GUIDE.md` | how AI agents drive EDDiE |
| `DECISIONS.md` | architecture decision records |
| `ROADMAP.md` | planned releases |
| `PROGRESS.md` | live implementation status |
| `CHANGELOG.md` | version history |
| `schema/eddie_tool_spec.json` | machine-readable tool specification |

## Security posture (summary)

Read-only against sources; writes only inside the project directory; never
scans outside an explicitly authorized root; symlink escapes refused;
archives listed but never extracted; discovered content treated as
untrusted data, never as instructions; sensitive findings stored masked.
See `SECURITY.md`.

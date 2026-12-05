# Changelog

## v0.1.0 — 2026-12-05
First functional release of the Enterprise Data Discovery Engine (GLINX).

### Added
- Stdlib-only core: config, SQLite (WAL) store with versioned schema,
  signature-first file identification, threaded scanner (bounded, resumable,
  incremental, symlink-escape refusal, per-file error isolation).
- 24 format adapters: CSV/TSV/XLSX/XLSM/JSON/JSONL/XML/SQLite/SQL-dump,
  PDF/DOCX/TXT/MD/HTML/RTF/OLE, EML/MBOX, PNG/JPEG/GIF/BMP/TIFF,
  ZIP/TAR/GZIP (+7z/RAR signature-only).
- Evidence-backed classification (19 enterprise categories), quality
  scoring, sensitive-information detection (MX RFC/CURP/phone, email,
  card+Luhn, SSN, secret assignments) with masked-at-rest storage,
  entity/relationship hint discovery.
- Reports: JSON, CSV (multi-file), Markdown, self-contained HTML dashboard
  (EDDiE · powered by GLINX, no JS, escaped).
- CLI `eddie` (9 subcommands, `--json` machine contract, dry-run, limits)
  and importable Python API; JSON tool specification.
- Synthetic enterprise corpus generator (fictional Mexican industrial-safety
  company, 59 files incl. adversarial fixtures).
- Test suite: 93 tests (unit, integration, pipeline, security) + 20-run
  incremental soak.
- Documentation set: README, ARCHITECTURE, SECURITY, CAPABILITIES,
  AGENT_GUIDE, DECISIONS, ROADMAP, PROGRESS, CHANGELOG.

### Fixed (pre-release)
- pysqlite prepared-statement cache race causing intermittent re-tagging of
  unchanged files during incremental scans (reads now execute+fetch
  atomically under the connection lock — ADR-003).
- OOXML subtype detection, threaded DB access, incremental visit_seq
  bookkeeping, drain-loop starvation, several adapter payload bugs.

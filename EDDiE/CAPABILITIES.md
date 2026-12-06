# EDDiE Capability Matrix — v0.1.1

Legend: **full** = structure + content metadata extracted ·
**metadata** = type/size/header-level only · **partial** = subset of
content without extra libraries · **planned** = v0.2+ · **unsupported**.

## Structured data
| Format | Level | Notes |
|---|---|---|
| CSV | full | dialect sniffing, column typing, key candidates, date ranges, dup sampling |
| TSV | full | as CSV |
| XLSX / XLSM | full* | via zipfile+ElementTree: sheets, headers, row counts (*bounded cell sampling) |
| XLS (legacy) | metadata | OLE container recognized; content planned (v0.2) |
| JSON | full | shape, keys, types, sampled values |
| JSONL | full | record count, key union, parse-error positions |
| XML | full | root, namespace, depth, repeated elements |
| SQLite | full | read-only URI: tables/views/columns/PK/FK/indexes/row counts |
| SQL dumps | partial | DDL parsing: tables, columns, tool detection (mysqldump/pg_dump); never executed |
| Parquet | planned | requires pyarrow (optional extra) |
| DB backup formats | metadata | recognizable headers flagged; restore never attempted |

## Unstructured documents
| Format | Level | Notes |
|---|---|---|
| PDF | partial | page count, title/producer from info dict, text-layer presence (bounded) |
| DOCX | full | core props + paragraph/text sampling via zip+ET |
| DOC (legacy) | metadata | OLE recognized; content planned |
| TXT / MD | full | encoding detection, line stats, heading structure (MD) |
| RTF | partial | title/author from control words, text sampling |
| HTML | full | title, headings, table detection; content escaped downstream |
| OLE (MSG/DOC/XLS) | metadata | container properties when readable |
| Product catalogs / tech docs | n/a | classified + inspected through their underlying formats |

## Communications
| Format | Level | Notes |
|---|---|---|
| EML | full | headers, structure, attachment names/sizes (attachments listed, not unpacked) |
| MBOX | full | message count, header sampling per message |
| MSG / PST | planned | v0.2 |

## Visual
| Format | Level | Notes |
|---|---|---|
| JPEG / PNG / GIF / BMP | metadata | dimensions, color depth, EXIF presence flag (header-only) |
| TIFF | metadata | dimensions, page count |
| Scans | n/a | handled as images/PDF above |
| CAD (DWG/DXF/STEP) | metadata | signature recognized, size; content planned |

## Archives
| Format | Level | Notes |
|---|---|---|
| ZIP | partial | entry listing + encrypted-entry flag; **never extracted** |
| TAR / TAR.GZ | partial | member listing |
| GZIP | partial | member name + size (streamed) |
| 7Z / RAR | metadata | signature only; extraction never automatic |

## Engine capabilities
| Capability | Status |
|---|---|
| Signature-based identification (30+ magics) | ✔ |
| SHA-256 full / head-tail / none hash modes | ✔ |
| Duplicate detection (exact by SHA-256; probable via partial-hash groups) | ✔ |
| Incremental & resumable scans | ✔ (194-test suite, incl. 20-run soak) |
| Symlink loop & escape refusal | ✔ |
| 19-category evidence-backed classification | ✔ |
| Sensitive detection (email, phone_mx, rfc_mx, curp_mx, card+Luhn, ssn_us, password, api_key, auth_token, secret) | ✔ protected |
| Keyed HMAC-SHA256 pseudonymization (type/scope separated) | ✔ (v0.1.2) |
| Credential/PAN full redaction, recursive payload scrub | ✔ (v0.1.2) |
| Safe source access: no-follow, fd-validated, TOCTOU replacement detect | ✔ (v0.1.2) |
| Transactional generations (atomic publish, fault-injection tested) | ✔ (v0.1.2) |
| Bounded index-driven relationship discovery (10k-file benchmark) | ✔ (v0.1.2) |
| Quality scoring | ✔ |
| Entity/relationship hints | ✔ |
| JSON/CSV/Markdown/self-contained HTML reports | ✔ |
| Agent JSON output (`--json`) | ✔ |
| LLM-assisted classification | stub (local endpoint only) |
| MCP / REST / SDK interfaces | planned v0.2 |

## v0.1.3 additions
- Restricted execution gateway (EDD-033): dataset-ID requests, policy
  catalog, ExecutionSpec with digest binding, audit JSONL, result
  exposure control — scaffold, administrator-deployed (VERIFIED logic
  via 35 tests; deployment PROPOSED).
- Spec-driven boundary runner (EDD-037/038/039): only `--spec`; tamper
  detection; aggregate storage-bound verification (VERIFIED behaviour
  incl. fail-closed paths; OS enforcement blocked on this host).
- Benchmark analytical accuracy (EDD-035): precision/recall/F1 against
  fixture ground truth (reports/bench_relationships_v013.json): n=100
  P=1.0 R=1.0; budget-limited runs report recall loss explicitly.

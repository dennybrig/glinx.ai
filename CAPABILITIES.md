# EDDiE Capability Matrix — v0.1.0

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
| Incremental & resumable scans | ✔ (92-test suite, incl. 20-run soak) |
| Symlink loop & escape refusal | ✔ |
| 19-category evidence-backed classification | ✔ |
| Sensitive detection (email, phone_mx, rfc_mx, curp_mx, card+Luhn, ssn_us, secret) | ✔ masked |
| Quality scoring | ✔ |
| Entity/relationship hints | ✔ |
| JSON/CSV/Markdown/self-contained HTML reports | ✔ |
| Agent JSON output (`--json`) | ✔ |
| LLM-assisted classification | stub (local endpoint only) |
| MCP / REST / SDK interfaces | planned v0.2 |

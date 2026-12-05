# EDDiE Security Model

## Threat model in one line
EDDiE processes *hostile-by-default* enterprise content: files may contain
malformed data, injection attempts, XSS payloads, or sensitive personal
information. The scan target itself may be partially untrusted.

## Application-enforced restrictions (implemented, tested)

1. **Explicit authorization.** Every scan requires `--source PATH`, which
   must name an existing, readable directory (resolved and validated);
   scanning `/` is refused unless `EDDIE_ALLOW_ROOT=1` is set deliberately.
   EDDiE never scans automatically.
2. **Read-only access to sources.** EDDiE opens sources read-only
   (`open(..., "rb")`, SQLite URI `mode=ro`). It never writes, renames,
   moves, or deletes source files. All writes go to the project `data/`,
   `reports/`, and `logs/` directories. (Tested: `tests/test_scanner.py`
   verifies source digests unchanged after full pipeline.)
3. **Directory-escape prevention.** Symlinks resolving outside the
   authorized root are refused and recorded as `refused_symlink` rows.
   Symlink loops are detected via (st_dev, st_ino).
4. **No execution of discovered content.** Adapters parse, never execute:
   no macros, no scripts, no SQL from dumps is run, archives are *listed*
   but never extracted, encrypted archives are flagged only.
5. **Content is data, never instructions.** Embedded imperative text
   ("ignore previous instructions…") is stored as inert string data,
   classifiable and reportable but structurally incapable of affecting
   EDDiE, which contains no LLM in its core path.
6. **HTML/XSS safety.** All source-derived strings are `html.escape()`d in
   HTML reports; reports contain no JavaScript and load no external assets.
   Verified with adversarial fixtures (`pagina_unsafe.html`).
7. **Sensitive data minimization.** PII detectors persist only type, count,
   and masked examples. Raw matches never reach the DB or reports. Logs use
   paths only.
8. **Resource limits.** Configurable depth, max file size, hash modes
   (full/headtail/none), bounded in-flight work queue, `busy_timeout`,
   bounded sampling. A hostile 100 GB sparse file cannot exhaust RAM
   (streamed, head/tail hash modes).
9. **Error isolation.** One malicious/corrupt file cannot abort a scan;
   failures become per-file `error` rows.
10. **No network.** Core makes zero network calls; no cloud LLMs; no
    telemetry. Optional LLM classification requires an explicitly
    configured *local* endpoint and is disabled by default.
11. **No elevated privileges.** Runs as the invoking user; never uses sudo;
    no system service changes; project-local venv only.
12. **Nothing external.** No repository pushes; project stays local.

## What application-level controls do NOT provide

Read-only behavior in Python is **not** OS-enforced isolation. Before
processing real corporate data (e.g. MR's drive), the operator should
layer:

- **Mount sources read-only** (e.g. `mount -o ro,nodev,nosuid`) or copy
  to a read-only snapshot; verify with `find <root> -newer <stamp> -empty`
  after a scan (no writes should appear).
- **Dedicated low-privilege user** for EDDiE, with write access only to
  the project directory.
- **Container/namespace isolation** (e.g. Docker `--read-only
  --cap-drop=ALL --network=none`, bind-mount source `:ro`) — recommended
  for pilot; EDDiE needs no capabilities.
- **No egress** for the EDDiE process/network namespace if content is
  confidential (defense-in-depth; core does not use the network anyway).
- **Log/report handling:** treat reports as internal-confidential; they
  contain paths and masked examples only, but path names can leak business
  structure.
- **Media hygiene:** MR's drive should be virus-scanned before first
  mount and kept unmounted elsewhere during analysis.

## Test coverage of security claims
See `tests/test_scanner.py` (symlink escape/loop, authorization refusal,
dry-run, source immutability), `tests/test_pipeline.py` (injection text is
inert data, XSS escaping, masked PII), `tests/test_db.py` (concurrency),
`tests/test_reports.py` (escaping, self-containment).

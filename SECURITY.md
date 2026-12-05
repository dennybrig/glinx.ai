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

## OS-enforced read-only execution boundary (v0.1.1, EDD-012)

Application-level read-only is necessary but **insufficient** for
confidential corporate data. An OS-enforced boundary is specified and
partially blocked on the current host by policy:

### Verified blocker (2026-12-05, this DGX Spark, no sudo used)
| Mechanism | Result | Evidence |
|---|---|---|
| user namespaces (`unshare -u`) | **denied** | `unshare: write failed /proc/self/uid_map: Operation not permitted` |
| AppArmor policy | root cause | `kernel.apparmor_restrict_unprivileged_userns = 1` (Ubuntu 24.04 default) |
| `bwrap` | **denied** | `bwrap: setting up uid map: Permission denied`; `/usr/bin/bwrap` is not setuid-root (`-rwxr-xr-x root`) |
| Docker daemon | **denied** | `permission denied … /var/run/docker.sock` (glinx-admin not in `docker` group) |

=> Without administrator action, no user-namespace/container boundary can
be created by the EDDiE service user. This is the host behaving
correctly; EDDiE does not attempt to weaken it.

### Proposed deployment procedure (for human/admin review)
Option A — Docker (recommended; `ops/run_readonly_docker.sh`):
1. `sudo usermod -aG docker glinx-admin` (or run the job as a service
   account in that group) — then re-login.
2. Build image from the project (python:3.12-slim + `pip install` none —
   stdlib only; copy `eddie/`, `scripts/`, venv optional).
3. Run with `--read-only --cap-drop ALL --security-opt no-new-privileges
   --network none --memory 2g --cpus 4 --pids-limit 256`, source bind
   `:ro`, output bind `:rw`, project bind `:ro`.
   The script encodes all of this.

Option B — admin re-enables unprivileged user namespaces (narrows a
distro security default; discuss first):
`sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0`, then
`ops/run_sandboxed_local.sh`-style bwrap usage works (the commented
bwrap command is in the ops script). When namespaces are available the
currently-skipped test `tests/test_isolation.py::TestOSLevelReadOnlyBoundary`
runs and proves writes to the read-only bind fail.

Option C — plain read-only mount + ACL (no kernel features):
mount the source `ro,nodev,nosuid` and run EDDiE as a user with write
access only to the output directory. Simplest; no isolation from CPU/
memory abuse (see ulimit wrapper, available today without admin:
`ops/run_sandboxed_local.sh` applies `ulimit -t/-v/-f/-u`).

### What is already tested without any of the above
`tests/test_isolation.py`: symlink-escape refusal (incl. nested),
path-traversal-shaped and hostile Unicode filenames, prompt-injection
files remain inert data, active content (`.exe`, `.js`) never executed,
zip member named `../../evil` never extracted, source tree byte-identical
after the full pipeline, CPU/storage ulimit enforcement mechanism works.

## Test coverage of security claims
See `tests/test_scanner.py` (symlink escape/loop, authorization refusal,
dry-run, source immutability), `tests/test_pipeline.py` (injection text is
inert data, XSS escaping, masked PII), `tests/test_db.py` (concurrency),
`tests/test_reports.py` (escaping, self-containment),
`tests/test_isolation.py` (EDD-012 attack matrix + resource bounds),
`tests/test_acceptance.py` (no raw PII persisted/reported, source
integrity, idempotency).

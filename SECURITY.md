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
7. **Sensitive data minimization (v0.1.2 policy).** One detection+protection
   table drives every output path. Identity-bearing values (e-mail,
   phone_mx, RFC, CURP, SSN) persist only as keyed HMAC pseudonyms;
   payment cards, passwords, API keys, auth tokens and credential
   assignments are fully REDACTED and never used as identifiers.
   Protection is applied recursively (dict keys/values, nested lists,
   validated numeric identifier forms) before storage, reporting,
   logging, exception text and agent-facing output. Raw matches never
   reach the DB or reports; logs use paths only. This is NOT an
   exhaustive DLP: see "Detection limitations" below.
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
Option A — Docker with scoped service access (recommended;
`ops/run_readonly_docker.sh` + `ops/ADMIN_BOUNDARY.md`):
1. Admin creates a dedicated service account and gives ONLY that account
   scoped Docker access (rootless socket preferred). The
   `usermod -aG docker <interactive-user>` shortcut is explicitly NOT
   the approved procedure, and the AI agent must never be granted
   Docker group membership or sudo for this purpose.
2. Admin builds the image from the reviewed tree (Dockerfile included;
   python:3.12-slim, stdlib only — no pip installs at runtime).
3. Runner enforces: `--read-only --cap-drop ALL --security-opt
   no-new-privileges --network none --user <svc> --memory 2g
   --memory-swap 2g --cpus 4 --pids-limit 256 --ulimit
   nofile/fsize/core`, source bind `:ro`, output bind `:rw` (quota-
   capped), project bind `:ro`, no Docker socket mounted (asserted),
   and rejects `--privileged` arguments (preflight asserts).
   `ops/run_readonly_docker.sh` encodes all of this and fails closed.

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

## v0.1.2 sensitive-information protection model (EDD-013/014/015)

Protection classes (one policy table, `PROTECTION_VERSION` recorded):

| class | examples | persisted form |
|---|---|---|
| identity (e-mail, phone_mx, rfc_mx, curp_mx, ssn_us) | contact data | keyed HMAC-SHA256 pseudonym `{type}@{keyver}~{TAG}` |
| credential / payment (password, api_key, auth_token, secret_assignment, credit_card) | secrets, PANs | full redaction `[REDACTED:type]` — never stored, never an identifier |
| business identifiers (part_no, invoice_no, orden, po_no) | operational keys | plain (not sensitive by policy) |

Pseudonyms are deterministic **within a (key, scope, identifier-type)**
triple — matching across files works, cross-type and cross-scope
linkage does not. They are pseudonyms, **not anonymity**.

### Key management (EDD-014)
- `eddie keys generate --file PATH [--version vN]` writes a 0600 key
  file and prints path + version only — key material is never printed.
- Resolution order: `EDDIE_PSEUDO_KEY_FILE` → project `secrets/` default
  → `EDDIE_PSEUDO_KEY` env (discouraged; warns). Keys < 16 bytes are
  rejected; group/other-readable key files warn.
- **Fail-safe:** no usable key ⇒ an ephemeral per-process key plus an
  explicit warning in status/reports (`"key_source": "ephemeral"`).
  Ephemeral pseudonyms cannot be matched across runs — stated, not
  hidden.
- Rotation: bump `--version`; old pseudonyms become unlinkable from new
  ones by design. Re-identifying historical rows under a rotated key
  requires reprocessing from the authorized source; key destruction
  makes stored pseudonyms non-reversible.
- Key material never enters Git (`.gitignore secrets/ *.key`), reports,
  logs or stdout (test-enforced). Store keys outside discovery sources.

### Detection limitations and possible false negatives (explicit)
- Pattern-based detection, sampled content windows for very large files;
  values outside the sampled window or in unsupported encodings
  (UTF-16, image-embedded text, PDFs beyond text extraction) are NOT
  detected.
- Phone numbers are recognized in common MX formats; unusual separators
  or bare 10-digit strings are not (they are indistinguishable from
  business numbers).
- Credential detection requires recognizable field context
  (`password=`, `api_key:`, credential-named columns/keys); secrets in
  free-form prose are missed.
- PAN detection requires 15–16-digit Luhn-valid forms with common
  separators; tokens, cryptogram material and card data inside binary
  blobs are out of scope.
- EDDiE is a discovery instrument, **not a DLP system**; treat "no
  findings" as "none found under this policy", never as "clean".

### Legacy databases (EDD §4, ADR-019)
Deleted/updated SQLite rows do not erase bytes from pages, WAL or
backups — proven by positive-control test inside
`scripts/audit_raw_values.py`. A fresh v0.1.2 audit (all pages + WAL +
reports) found zero raw corpus values; the preserved v0.1.1 acceptance
DB also stored only masked examples (e-mail/CURP/SSN), but phone-number
examples in pre-v0.1.2 databases were NOT covered by that masking and
those DBs must be treated as containing raw personal data. Corporate
pre-v0.1.2 databases: rebuild from source; never scrub-in-place with
promises of erasure; destruction is an explicit human-approved action.
The synthetic `data/acceptance_v011.db` is preserved untouched as
evidence.

### Safe source access (EDD-016)
See ADR-015. Residual documented gap: `mailbox` and SQLite sources are
validated through a safe descriptor first but re-opened by path by the
stdlib — a local attacker racing on the source tree could still exploit
that window; the OS boundary (ops/ADMIN_BOUNDARY.md) is the control,
SafeRoot is defense-in-depth.

### v0.1.2 security test coverage
`tests/test_protection_v012.py` (policies, pseudonym stability/
separation, key provisioning incl. 0600 + fail-safe, recursive scrub,
`protect_identity`), `tests/test_safeaccess_v012.py` (traversal,
symlink substitution file+parent, FIFO DoS, inode swap with hidden
mtime, refusal leaves no content in DB), fault-injection rollback and
staleness in `tests/test_generations_v012.py`, semantics/boundedness in
`tests/test_relationships_v012.py`, plus the pre-existing 124-test
regression suite (unweakened; two assertions replaced by strictly
stronger format-independent checks — see CHANGELOG).

## v0.1.3 hardening (EDD-024/028/032/033/036–040)

### Exit-code honesty (EDD-024)
`0` complete · `1` execution failure · `2` authorization failure ·
`3` usage · `4` partial completion · `5` security refusal · `6`
interrupted. Process exit, `--json` status and pipeline `overall` agree,
subprocess-tested. A partial run is never reported as success.

### Pseudonym tag strength (EDD-028)
Tags are 26 base32 characters = **130 effective bits** (the v0.1.2
implementation was 16 chars / 80 bits while docs claimed 128 — now
corrected in code and docs). The scheme constant `p2-t130` is mixed into
the MAC message: legacy 80-bit tags are cryptographically unreachable,
so schemes can never be silently mixed in one dataset. Pseudonyms are
**pseudonymization, not anonymization** — with the key, values can be
re-identified deterministically; the key is the bearer asset.

### Corporate key policy — fail closed (EDD-032)
`EDDIE_MODE=corporate` validates before any command executes: key
present/readable/well-formed, ≥32 bytes (256-bit floor), mode exactly
0600 (no group/other bits), version pinned to `EDDIE_PSEUDO_KEY_VERSION`,
scope explicit and not `default-scope`, `EDDIE_PSEUDO_KEY` env-var usage
refused outright (process-inspection exposure). Any violation → exit 5
`security_refusal` / `corporate_key_error`; **no ephemeral fallback**.
`keys status` stays runnable as the non-disclosing diagnostic. A
non-secret rotation fingerprint (HMAC over scheme/mode/scope/version)
is part of the sensitive/entities stage policy hashes, so key/version/
scope changes invalidate exactly the affected analysis. Key material
never appears in argv, logs, reports, audits or `--json` output.

### Execution gateway & runner trust chain (EDD-033/037/038/039)
Agents never touch Docker, paths, images, identities, mounts, limits or
security flags. Requests carry dataset IDs only; unknown fields are
rejected and host-authority fields refused by name at any nesting depth.
The ExecutionSpec is rendered exclusively from the administrator-owned
policy (image pinned by immutable digest; uid/gid > 0; exactly three
mounts — `/source` ro, `/output` rw, key ro at `/run/eddie/keys/
pseudo.key`; `--network none`; `--cap-drop ALL`; `no-new-privileges`;
read-only rootfs; scoped tmpfs) and digest-bound; the runner re-verifies
the digest and re-validates structurally before exec. Aggregate storage
must be verifiably bounded (quota or dedicated volume ≤ 1.5× policy),
else the runner refuses. Audit log is append-only JSONL with decisions
and digests only. The gateway is a scaffold — no privileged service is
installed by this project; account separation and the deployment gate
are in `ops/ADMIN_BOUNDARY.md`.

### Image supply chain (EDD-036)
Deny-all `.dockerignore` (only `eddie/` + `schema/`); Dockerfile copies
explicit enumerated paths; `scripts/build_image.sh` records the immutable
image ID (the security authority — tags are convenience) with per-file
hashes and fails the build on forbidden image content (`.git`,
`hermes_session_backup.json`, keys, DBs, reports, `.env`, venvs). The
runtime never mounts the live repository.

### What is verified vs proposed (v0.1.3)
VERIFIED by tests on this host: request/policy/spec validation, runner
fail-closed behaviour (usage/tamper/daemon-blocker), key policy, exit
codes, source integrity, key non-exposure, image/context declarations,
benchmark precision/recall. PROPOSED (admin-gated, NOT claimed):
OS-enforced container isolation (the 18-point checklist — every probe
skips with the recorded host blocker), real quota enforcement, deployed
account separation. Mocked tests establish logic, never OS isolation.
Pattern-based detection remains non-comprehensive: no claim of
exhaustive DLP.

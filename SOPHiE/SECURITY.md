# SOPHiE security (v0.1.0)

Posture: **synthetic-only**. The host has no independently established
OS-enforced isolation boundary (unprivileged user namespaces restricted,
no setuid bwrap, no usable docker socket), so corporate data is out of
scope by policy, and corporate mode **fails closed**.

## Corporate gate (`sophie/security/mode.py`)

`SOPHIE_MODE=corporate` requires ALL of: a real
`SOPHIE_ENTERPRISE_ID` (not a placeholder) AND
`SOPHIE_PILOT_AUTHORIZATION_FILE` pointing at a regular file, owned by
the uid, mode 0400–0600, containing the marker `SOPHIE-CORPORATE-PILOT`.
Any failure ⇒ exit 5 before touching data. Unit-tested; no environment
variable alone can open corporate mode.

## Sensitive-value policy (`sophie/security/policy.py`)

Exclusion at the **single persistence chokepoint**: record payloads are
scrubbed before the first INSERT, so facts, aliases, evidence, reports
and query results structurally can never see raw values. Patterns (run
specific→general): PEM private-key headers → `[REDACTED:private_key]`;
AWS access-key ids → `[REDACTED:access_key]`; JWTs → `[REDACTED:jwt]`;
credential assignments (`password=`, `token:`…) → `[REDACTED:credential]`;
Luhn-valid 13–19-digit PANs (space/dash tolerant) → `[REDACTED:pan]`.
Business identifiers (customer ids, RFCs, order numbers, phones) are
deliberately PRESERVED — over-redaction is a defect and is tested both
directions. This is a pattern **floor**, explicitly NOT comprehensive
DLP, and never described as one. Verification: leakage audit plants five
secret classes in a corpus, builds through the CLI, and greps the ENTIRE
database file bytes (positive controls assert the markers exist).

## Source handling

- Read-only everywhere: SQLite opened `mode=ro` URIs; corpus treated as
  immutable; original corpora never written.
- Path safety (`security/paths.py`): fd-walking `safe_resolve` —
  components resolved one open() at a time under a dirfd; symlink
  traversal and escapes refused (tested). Narrows TOCTOU windows; does
  NOT replace OS isolation.
- Resource ceilings: `--max-file-mb`, `--max-records`, bounded
  traversal/limits in queries (budgeted runs report PARTIAL — exit 4 —
  never silent truncation).
- No execution of untrusted constructs: XLSX parsed as zip+XML (no
  formula/macro evaluation), SQL sources read-only via SQLite format
  access only (no script execution), no pickle, no eval on data.
- Document/data contents are untrusted input, never instructions.

## Isolation & disclosure

- Logical enterprise isolation: every table row and every read path
  carries/filters `enterprise_id`. Cross-tenant lookups return `no_data`
  with no existence oracle (an actual finding during v0.1.0 hardening —
  fixed and regression-tested).
- Query layer: allowlisted parameterized operations only; no arbitrary
  SQL surface; ACL metadata is propagated and carried (enforcement is
  roadmap).
- Errors: sanitized envelopes — bounded message, error type, no
  tracebacks, no secrets in diagnostics (tested via fault injection).

## Restricted execution gateway

Agents get NO direct database/source access: SOPHiE is invoked as a CLI
with explicit paths; `ops/GATEWAY_INTEGRATION.md` specifies the request
flow, trust boundaries, and what the gateway must enforce. No privileged
infrastructure was deployed for v0.1.0.

## Residual limitations (honest)

- Pattern scrubbing has false negatives for unseen secret formats.
- OS-enforced sandbox for untrusted-input processing not established.
- Multi-user ACL enforcement not implemented (fields only).
- `safe_resolve` mitigates but cannot eliminate TOCTOU without kernel
  support.

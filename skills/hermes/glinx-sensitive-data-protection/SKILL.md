---
name: glinx-sensitive-data-protection
description: "Use when detecting and pseudonymizing sensitive data."
version: 1.0.0
author: Hermes Agent (EDDiE v0.1.2-0.1.3)
license: MIT
metadata:
  hermes:
    tags: [glinx, dlp, pseudonymization, hmac, key-policy, audit]
    related_skills: [glinx-data-discovery-engine, glinx-acceptance-testing]
---

# Sensitive-Data Detection & Cryptographic Pseudonymization

## When to Use

Building any tool that detects sensitive values (email, phone, national IDs,
cards, secrets) in untrusted content and must emit findings WITHOUT the raw
values. Verified in EDDiE v0.1.2–0.1.3.

## Prerequisites

- hashlib/hmac/secrets from stdlib; a key-management decision (synthetic dev
  vs corporate mode) made BEFORE writing the first line.
- Synthetic fixtures only — domains `example.invalid`, CURP/RFC/SSN shapes
  deliberately invalid, test card numbers from published test ranges.

## Core procedures

1. **Detection with per-kind evidence.** Per kind store `count`,
   `examples_masked`/`examples_protected` and a `protection_version`
   string. Detection ≠ exhaustive DLP — say so in every artifact that
   reports zero findings; a zero is "no tested-pattern matches", never
   "clean".
2. **Keyed HMAC pseudonyms, never raw values, never plain hashes.**
   `pseudo = f"{itype}@{key_version}~{tag}"` where
   `tag = base32(HMAC-SHA256(K, scheme ‖ scope ‖ version ‖ itype ‖ norm(v)))[:26]`.
   26 base32 chars = 130 bits — verify the EFFECTIVE truncated length
   matches the advertised security level (EDD-028: docs said 128-bit while
   code truncated to 16 chars = 80 bits). Plain hashes of low-entropy
   values are dictionary-attackable; the keyed MAC is the point.
3. **Scheme domain separation for migration (EDD-028).** Bake a scheme id
   (`p2-t130`) into the MAC message so legacy tags are cryptographically
   unreachable under the same key — incompatible schemes can never silently
   mix in one result set. Bump `PROTECTION_VERSION` so old stages go stale.
   Do NOT auto-re-tag historical data (fabricates cross-scheme links);
   segregate by provenance.
4. **Corporate mode fails closed, before any work (EDD-032).** Refuse
   (exit 5, `security_refusal`) on: key absent / unreadable / malformed /
   < 32 bytes / any group-or-other permission bit / key-version mismatch /
   scope absent or equal to the placeholder default / key supplied via
   environment variable (file-only). No ephemeral degradation in corporate
   mode; ephemeral keys allowed ONLY in explicitly labelled synthetic mode.
5. **Non-disclosing diagnostics.** A `keys status`-style command must run
   even when the key is broken, print the precise failure reason, never any
   key material, and exit non-zero so scripts branch. Test that the
   diagnostic itself leaks nothing.
6. **Rotation/scope invalidation without disclosure.** Feed a
   `rotation_fingerprint(key_version, scope, key_presence)` (never the key)
   into the affected stages' policy hashes so key/version/scope changes
   automatically mark sensitive/entities analysis stale.
7. **Raw-value audit with live positive controls.** Binary-grep every
   artifact (DB incl. WAL/journal, reports, logs) for known raw values.
   The audit proves nothing without controls: (a) originals ARE findable in
   the source corpus; (b) values ARE findable in DB pages after rows are
   deleted — use a partial DELETE (full-table DELETE truncates pages and the
   control passes vacuously). Beware all-zero synthetic fixtures matching
   binary headers: verify hit context.
8. **Pseudonymization ≠ anonymization.** State it in SECURITY and in report
   disclaimers: the key holder can re-identify; the key is a bearer asset.

9. **Scrub-at-the-single-persistence-chokepoint (SOPHiE SOP-011).** For
   stores that must persist business records containing possible secrets,
   run the value scrubber ONCE before the first INSERT so every downstream
   layer (facts, indexes, exports, query results) structurally cannot see
   raw values — discretionary read-time filtering always misses a path.
   Markers `[REDACTED:kind]` preserve the fact-that-something-was-removed.
   Run SPECIFIC patterns (PEM header, AWS key id, JWT) BEFORE generic
   credential-assignment patterns or the label is swallowed; skip values
   already `[REDACTED:`; preserve the original `=`/`:` separator. Preserve
   business identifiers deliberately (customer ids, RFCs, order numbers,
   phones) — over-redaction is itself a defect, test both directions
   (Luhn validity separates real-looking PANs from business numbers).
10. **No existence oracles across tenants (SOPHiE finding).** A query
   layer that returns "not found in YOUR tenant" for a foreign tenant's id
   discloses existence; cross-tenant reads must return the identical
   no_data envelope as genuinely-missing ids. Audit every read path for
   the tenant filter — the vulnerability appeared in get_entity while the
   list paths were already scoped.

## Known failure modes

- Advertised vs effective tag entropy mismatch (EDD-028).
- Corporate mode silently falling back to an ephemeral key → cross-process
  identity break (EDD-032; fix = fail closed + cross-process identity test).
- Raw values reaching logs/argv/audit events — keep argv fixed, audit fields
  ids-only, redact exception messages.
- Counting detections per-occurrence vs per-file and comparing the two
  across releases (EDD-025 class of discrepancy): define the unit explicitly.

## Security constraints

Key material never in source, Git, logs, stdout, audit events or argv;
corporate key ≥ 256 bits, mode exactly 0600; skills/docs never contain key
material; synthetic keys generated per acceptance run from /dev/urandom in
the fresh workspace.

## Validation

- Length/entropy test on tags; cross-scheme non-interchangeability test.
- Key-policy refusal matrix (each condition → exit 5, no key text in
  output); cross-process pseudonym stability on the same corpus.
- Rotation/scope change → affected stages stale, unaffected stages reused.
- Raw-value audit PASS with both live controls re-validated in-run.

## Acceptance criteria

Zero raw values in any artifact byte; every refusal names its reason without
disclosing the key; identity stable across processes within a key version and
provably changed by rotation fingerprint.

## Provenance / reference implementation

EDDiE v0.1.3, commit 60dc840: eddie/identity.py (provider, tag scheme,
corporate policy), eddie/sensitive.py, scripts/audit_raw_values.py;
tests/test_identity_v013.py (21), tests/test_protection_v012.py,
tests/test_repro_v013.py. Chokepoint scrubber + cross-tenant no-oracle +
planted-secret whole-file leakage audit: SOPHiE v0.1.0,
/home/glinx-admin/Desktop/SOPHiE sophie/security/policy.py,
tests/test_security.py (commit 652a9a9). VERIFIED on this host.

## CD-004 addition (VERIFIED at 822903b)
- Cross-tenant SUPPRESSION leak: an exception/allowlist registry stored in
  a shared meta key silenced signals for ALL enterprises. Governance-state
  registries need tenant scoping as much as data reads do. Fix pattern:
  scope every accessor by enterprise; legacy unscoped records suppress
  NOTHING and are disclosed in listings and scans (silence is a resource;
  its misallocation is a governance failure).
- Status/event surfaces need leak-needle tests ('/home/', 'password',
  '.db', '-----BEGIN') over serialized envelopes — paths leaked via
  'friendly' status text are real findings.

# GLINX Continuous Development — Cycle 005 Report

**Date:** 2026-12-09 (America/Chicago)
**Baseline:** local Git `4922384` (end of CD-004) → **HEAD `61f8ed5`** (16 commits this cycle)
**Scope:** application layer over the CD-004 knowledge fabric — governed
business intelligence, deterministic reasoning quality, foundational
authentication/authorization, restricted loopback-only gateway, first
graphical application, human-governed review, security hardening,
evaluation-integrity proof, integrated acceptance, benchmarks.
**Publication status: STOP for human review.** GitHub untouched
(`origin` last pushed at `4fba467`, before CD-003); nothing published
this cycle. Corporate deployment remains **NO-GO**.

---

## 1. Delivered capabilities (all local synthetic)

| # | Capability | Evidence |
|---|---|---|
| 1 | Governed financial intelligence: metric registry 1.1 (invoice value, currency, date windows), Decimal-only money math, independent raw-CSV ground truth | `d7133ca`, SOPHiE tests |
| 2 | Composable EN/ES interpretation pipeline: slot extraction, `find_entity`, `financial_metric`, schema-validated plans | `cf19b42` |
| 3 | Multi-tool cross-source reasoning: typed plans, intermediate refs, closed set algebra | `6a683f6` |
| 4 | Conversational continuity: salience, anaphora, topic change, contextual periods | `989ffcf` |
| 5 | Bilingual lexical retrieval: BM25 + controlled synonym expansion (held-out IR: R@5 0.60 → 0.90, MRR 0.437 → 0.755); extractive document-fact answers | `ec7af01`, `reports/` IR eval |
| 6 | Document lifecycle in incremental sync (added/updated/removed documents flow through generations) | `e3d5e4a` |
| 7 | Exact evidence-dependency lineage pilot: document → passage → evidence → artifact → answer | `f22f9c9` |
| 8 | Authentication foundations: calibrated scrypt, hashed session tokens, TTL/revocation, lockout, no default accounts | `458f1e0` |
| 9 | Authorization: versioned policy (`glinx-authz-v2`), operation-id catalogue, **deny by default**, live membership resolution, server-side enterprise scope | `5343c63`, `3c2a0ba` |
| 10 | Restricted gateway: disabled by default, loopback-only bind (hard refusal otherwise), closed route allowlist, CSRF + origin checks, body/concurrency limits, security headers, engine reached **only through its public CLI** | `956e987` |
| 11 | First graphical application: native HTML/CSS/JS (no framework, no CDN) — Overview, Ask EvA (chat with continuity), Sources, Quality, governed Review, Audit; CSP-safe (no inline script, `textContent`-only rendering) | `0197de1` |
| 12 | Security hardening: 14 adversarial probes (session, traversal, injection, XSS payloads, header splitting, brute force, disclosure) — no defects found; suite retained as regression | `9b234bc` |
| 13 | Human-governed review: decisions require an authenticated human + mandatory reason; `confirmed/rejected/reopened` per engine contract; conflict policy decisions recorded honestly as records (disclosed limitation: apply-on-rebuild not wired) | `3c2a0ba` |
| 14 | Evaluation integrity: frozen sets proven untouched; single verbatim match found was a code comment and was removed; 45/47 independently re-scored | `b5ba300`, `reports/EVALUATION_INTEGRITY_CD5.md` |
| 15 | Integrated 23-step application acceptance over real HTTP — **23/23**; found and fixed a real session-continuity defect (cross-process engine sessions) | `e105ac6`, `reports/cd516_acceptance.json` |
| 16 | Bounded application benchmarks with route-sanity gate | `61f8ed5`, `reports/cd517_bench.json` |

## 2. Final gate battery (single consolidated run, this report's HEAD)

| Gate | Result |
|---|---|
| SOPHiE `unittest discover` | **Ran 429 — OK** |
| EvA `unittest discover` | **Ran 266 — OK** |
| Gateway / app / security / review suites | **18 / 6 / 14 / 10 — all OK** |
| 23-step integrated acceptance | **23/23** |
| `evaluate` (v1) | **correct 110/110 · abstain ok 15/15 · unauthorized disclosures: 0** |
| `evaluate-v2` deterministic | **110/110 raw=100.0%** |
| `evaluate-v2` challenge (FROZEN) | **45/47 raw=95.7% supported=100.0%** |
| paraphrase / ambiguity / multistep / evidence | **16/16 · 10/10 · 6/6 · 10/10** |
| security track (FROZEN) | **11/11** |
| live_llm_stub | 0/0 (3 skipped — no live LLM configured by policy) |
| Frozen evalset integrity | `git diff 4922384..HEAD -- EvA/synthetic/evalsets/` **empty**; all 8 manifest hashes match |

The two challenge failures are `Q109`/`Q110` (future forecasting), answered
with honest `clarify`. They are kept as failures: answering forecasts is
not a deterministic capability and the refusal criteria were not relaxed
to inflate the score.

Per-track numbers come from a deterministic-provider run; they measure
the deterministic surface, **not** natural-language understanding.

## 3. Security posture (and honest boundaries)

Enforced and tested: loopback-only bind, disabled-by-default, route
allowlist with unknown-route deny, deny-by-default authorization with
live membership, HttpOnly/SameSite=Strict session cookies (token never
in URL/JS/logs — test-enforced), CSRF header + same-origin checks,
brute-force lockout through the gateway, 64 KiB body cap, bounded
concurrency, CSP/nosniff/DENY-framing/no-store, error envelopes without
internals, audit rows free of credentials (raw-byte verified).

Not provided (accepted residual risk, restated from CD5-009/010):
application-level authorization is **not an OS-enforced isolation
boundary** — the engine CLIs and Python surfaces still accept synthetic
trusted contexts directly for operator/CI use; TLS is unnecessary at
loopback but the gateway must never be reverse-proxied to a network
without a human security review; no SSO/OIDC — this is not production
identity management.

## 4. Performance (local single-machine, synthetic; not capacity claims)

login (scrypt) ≈ 115 ms p50 · overview 1.5 ms · document search 2.3 ms ·
quality 1.3 ms · ask 266 ms p50 (dominated by CLI subprocess startup) ·
8-thread concurrent reads 74 req/s. The benchmark harness refuses to
produce numbers unless every timed route returns 200 (a broken cookie
capture once "benchmarked" 401s at 0.6 ms — sanity gates are now
mandatory).

## 5. Skill library changes during CD-005

The active HERMES skill library **changed automatically** during this
cycle: `glinx-auth-foundations` was newly created (by the automatic
curator, from CD5-009/010 work), and it was extended this report with
gateway session-bridging lessons (opaque engine-uuid mapping, CSRF
without a token store, benchmark sanity gating, CLI flag-order pitfall).
Other skills may have been auto-maintained by the curator as well; the
library did **not** remain byte-identical, and no claim is made that it
did. The repo mirror under `skills/hermes/` remains a proposal surface,
ahead/behind the live library — the live library is authoritative.

## 6. Deferred to human review (recommended next-cycle inputs)

1. **Conflict policy application**: governed conflict decisions are
   recorded but not applied on rebuild — needs a human decision on the
   authority model before wiring.
2. **Forecasting (Q109/Q110)**: requires a governed forecasting surface
   (model + assumptions + review), not a cleverer parser.
3. **Semantic embeddings**: the bilingual dictionary is lexical by
   design; an authorized local embedding model would need a human
   procurement/privacy decision.
4. **Hardening beyond loopback**: any future network exposure needs
   TLS, real identity provisioning, and an external review.
5. **CD5-016/017 artifacts** (`reports/cd516_acceptance.json`,
   `reports/cd517_bench.json`) as acceptance evidence for review.

## 7. Reproducing the final state

```bash
cd ~/Desktop/glinx.ai
(cd SOPHiE && python3 -m unittest discover -s tests)          # 429 OK
(cd EvA && python3 -m unittest discover -s tests)             # 266 OK
for t in test_gateway_cd511 test_app_cd512 \
         test_security_cd513 test_review_cd514; do
  python3 app/tests/$t.py; done                                # 18/6/14/10 OK
python3 app/tests/acceptance_cd516.py                          # 23/23
EVA_MODE=synthetic EvA/bin/eva \
  --db ~/.hermes/cache/scratch/cd309_gate/fabric.db evaluate   # 110/110
EVA_MODE=synthetic EvA/bin/eva \
  --db ~/.hermes/cache/scratch/cd309_gate/fabric.db evaluate-v2
python3 app/scripts/bench_cd517.py                             # reports/cd517_bench.json
git diff 4922384..HEAD -- EvA/synthetic/evalsets/              # empty
```

*End of CD-005. Stopping for human review as directed.*

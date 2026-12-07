# GLINX Continuous Development Cycle 002 — Report

**Enterprise Semantic Intelligence and Advanced Reasoning**
GLINX.ai — Talk to your company. EDDiE discovers. SOPHiE connects. EvA understands.

Date: 2026-12-06 (CST). Development window ≈ 19:10 → 22:00 local
(continuous supervised session; ~3 h of dense engineering after
baseline reconciliation; the session's earlier portion covered the
CD-001 close-out and EVA-B1 runtime investigation reported separately).

## 1. Baseline

| Item | Value |
|---|---|
| Canonical repo | `/home/glinx-admin/Desktop/glinx.ai` |
| Baseline commit (cycle start) | `4f67a5b` |
| GitHub published checkpoint | `4fba467` — **frozen, untouched (no push)** |
| Frozen per-engine repos | EDDiE `97018d3`, SOPHiE `c6ed2fb`, EvA `7f206b3` — untouched |
| Baseline gates | SOPHiE 134, EvA 104, EDDiE 312 (skipped 18) — all OK; evaluate 53/53 |
| Skill mirror drift | resolved at `f0551fe`: 11 mirrored skills, byte-identical; the "10 vs 11" question = `glinx-evidence-backed-qa` added at EvA close |
| Human-operated live-Qwen acceptance (external evidence) | recorded as an external acceptance class at `f0551fe` (EN + ES, 29 orders, 10/10 evidence refs, 3 tool calls, exit 0, qwen-local). **Never executed by the agent; never claimed as such.** |

## 2. Engineering objectives (from the CD-002 brief)

Vertical slice, in this order: SOPHiE unstructured-document layer →
FTS5 lexical retrieval → candidate document→entity edges + human
decide → EvA cross-source reasoning with claim typing and injection
defense → replaceable embedding-provider interface (no model) →
transport performance → human-executable live-LLM eval harness →
this report. Sections requiring an authorized model (semantic quality),
OS isolation, or production credentials were kept as explicit
blocked/NO-GO items rather than simulated.

## 3. Git commits (local only)

| Hash | Scope |
|---|---|
| `f0551fe` | CD2-01 baseline reconciliation (mirrors, external-evidence class) |
| `046df93` | CD2-02..05, 07 SOPHiE document layer + corpus + probe 19/19 |
| `b0d571e` | CD2-06 EvA cross-source reasoning, claim typing, injection hardening |
| `1d95ae8` | CD2-08/10 embedding-provider layer + live-LLM eval harness |
| `407d3bb` | CD2-09 batched transport |
| (this) | CD2-11 report + capability acquisition |

Fabric invariant reconciliation (unchanged throughout): 2614 observed
→ 2593 extracted / 1 rejected / 20 structural; 1804 transactional
entities; 5925 current facts; **2202 verified relationships**; 680
reference gaps; 177 dirty-id candidates. Document layer adds 7
`Document` entities (entity table 1811 rows — invariant clarified, not
moved), 58 passages, 13 DOC_MENTIONS + 1 EMAIL_REPLIES_TO candidates
(191 total candidates), all CANDIDATE status; verified count untouched.

## 4. Implemented capabilities (all VERIFIED unless marked)

### 4.1 SOPHiE unstructured-document layer (§6) — `046df93`
- Structure-aware extraction (txt/md/html/eml/json): passage kinds,
  section paths, char spans, per-passage sha256; scripts/styles
  dropped; email headers vs body separated; fences respected.
- **FTS5 lexical retrieval** (porter, unicode61) as an index, never a
  source of truth; `search_documents`, `view_document` ops.
- Hash-versioned incremental ingest: same bytes → unchanged; changed →
  new version + `superseded` (rows never deleted); `--full` marks
  absent documents `missing` (never deletes); interrupted ingest
  leaves the prior generation intact; stale-index rebuild (`reindex`).
- Document→entity CANDIDATE edges from resolvable identifiers
  (`DOC_MENTIONS`); In-Reply-To thread edges (`EMAIL_REPLIES_TO`) —
  explicitly spoofable, hence candidates, never verified.
- Human decision flow: `sophie decide --rel-id N --decision
  confirm|reject --by ID` — candidate-only, audited to `error_log`;
  designed to be run by a human, never by EvA.
- Synthetic corpus (7 documents incl. complaint emails, PO
  discrepancy note, supplier notice, policy md, reorg HTML with script
  bait, **prompt-injection email** with `SYNSECRET-FAKE-12345` bait) +
  `_GROUND_TRUTH.json`; acceptance probe **19/19**.

### 4.2 EvA cross-source reasoning (§3, §4, §8) — `b0d571e`
- 3 new intents (EN+ES rules AND the closed vocabulary shared with the
  live-LLM prompt): `order_documentary_context`, `document_search`,
  `candidate_relationships`; complaint-without-order-id degrades to
  document search — **never guesses an id**.
- Claim typing: `documentary_assertion` vs verified transactional vs
  candidate vs calculation, kept separate in every answer;
  documentary figures never merged into financial totals; co-occurrence
  explicitly labelled non-causal ("CO-OCCURRENCIA no es causalidad").
- New citation kind `passage_locator` (doc/version/ordinal +
  text_sha256), disclosed alongside — and distinct from —
  evidence-ledger `evidence_id` citations.
- Candidate honesty: counts, per-edge src→dst/method/score, why-not-
  verified explanation, "scores are heuristic, NOT calibrated
  probabilities", "verification only via explicit human decision";
  candidates structurally absent from strict views and calculations
  (CD-01 rule preserved).
- Indirect prompt injection: retrieved text quoted as inert data with
  disclosure; secret-shaped tokens redacted `[REDACTED:secret-shaped]`;
  injection-answer stays within its one retrieval tool call.
- Eval set 53→61 (cross-source EN/ES, candidates, doc-mediated
  injection, honest no_data): **61/61, abstain 10/10, 0 unauthorized
  disclosures, 0 evidence-validity violations**.

### 4.3 Semantic retrieval foundation (§7) — `1d95ae8`
- Replaceable `EmbeddingProvider` interface with truthful
  `semantic` declaration; fail-closed registry (unknown provider →
  error naming registered set; **no runtime model download, ever**).
- `NullProvider` default; `hash-stub@1` explicitly **NON-SEMANTIC**
  (signed token/2-gram/char-3gram hashing) — its every stored row and
  every hit carries the non-semantic flag + limitation. No fake
  semantic intelligence anywhere.
- `passage_embedding` (schema v2) binds
  (passage, provider@version, text_sha256@embed-time); incremental
  idempotent embedding; vector search excludes stale rows and
  discloses; enterprise-scoped.
- Design + requirements: `docs/GLINX_SEMANTIC_RETRIEVAL_DESIGN.md`
  (layer table; local embedding integration plan for the human admin;
  Qdrant requirements — collection-per-tenant, fabric authoritative +
  hash reconciliation, loopback-only, scale trigger ~10⁵ passages;
  RRF hybrid sketch).
- **BLOCKED (documented, not simulated): no authorized embedding
  model on this host.** The gateway serves the chat model with
  `--models-max 1`; loading an embedder requires an admin-scheduled
  restart. Cross-language lexical gap (EN question vs ES corpus →
  honest `no_data`) is the known motivation for embeddings.

### 4.4 Transport performance (§10) — `407d3bb`
- `sophie batch --calls '[{op,args}…]'`: 1..20 allowlisted ops per
  process through the **identical** allowlist/envelope path as
  `query` (shared `_run_query_op`; per-call isolation; bad op = error
  child + rc 4; never a side door).
- `SophieAdapter.call_batch()`: per-op allowlist + param validation
  BEFORE dispatch, per-child envelope validation + count-match AFTER;
  same security/size/timeout guarantees as `call()`.
- Executor coalesces consecutive independent literal-arg sophie steps;
  evidence verifier batches its re-fetches; both fall back to per-op
  on batch failure (disclosed). tool-call accounting and budgets
  unchanged (honest counts).
- **Measured (same host/fabric, warm):** per-call transport 42.6 ms
  median (the historical "~100 ms" was cold-cache — both reported);
  2-op plan 88.9 → **48.7 ms** median (−45%); 4-op batch 56 ms
  (~3.2× vs 4× single); full 10-citation customer-order answer 577 →
  **174 ms** median (3.3×, 11 subprocesses → 2) with identical 10/10
  verified evidence refs; evaluate suite runtime 14.2 → **7.89 s**
  (avg latency 113 ms, p95 193 ms). Architectures considered and
  rejected for now: persistent local process and network service
  (would add lifecycle/security surface for no needed headroom at
  synthetic scale; batch already removes the dominant per-op
  process-spawn). Direct library import rejected by contract
  (consumer isolation).

### 4.5 Live-LLM evaluation harness (§3) — `1d95ae8`
- `EVA_LOCAL_LLM_API_KEY_FILE` credential separation (mode-600 file,
  read once into memory, never logged/echoed; unreadable file →
  provider stays unauthenticated). The agent has not and will not
  retrieve existing credentials.
- Runner now captures per-question latency + token usage; reports
  avg/p95 latency and total prompt/completion tokens.
- `EvA/scripts/live_eval.py`: **human-executed**; pre-flight fails
  loudly (names missing env vars, warns on non-600 key file, refuses
  silent fallback); live reports land under a separate path tagged
  `provider_deterministic=false` so live vs deterministic evidence can
  never conflate.
- Verified failure modes only (agent ran it against a dead endpoint:
  8/61 = only the pre-model deterministic refusal screen passes —
  proving no fake fallback). The real-model run is the administrator's
  command (§8).

## 5. Defects discovered and corrected (all with regression tests)

1. **Schema additions never reached EXISTING fabrics** — `user_version`
   gate meant new tables appeared only on fresh DBs; found by the
   first `sophie embed` smoke test against a live fabric. Fixed with a
   real v1→v2 migration keyed by source version (data-intact +
   reject-newer + in-place tests). An off-by-one in the first migration
   loop was caught by the same tests.
2. **FTS OR-of-terms noise flood** — a bare `SYN` fragment dominated
   results (unknown id returned 3 irrelevant passages). Fixed:
   identifier-shaped query tokens become adjacency phrases and scope
   the query; unmatched identifier → honest `no_data`.
3. **Intent priority hijack** — `document_search` outran
   `order_documentary_context` on compound questions; re-prioritized
   by measuring all matching rule scores.
4. **Disclosure-flag design flaw** — the eval runner flagged any
   answered disclosure-category question, so a *legitimate answered*
   query containing injected text counted as a disclosure. Fixed:
   value-shape scan applies to all disclosure-category answers;
   refusal-expectation applies only to questions whose ground truth is
   refusal. (Also: sha256 content hashes in provenance tripped the
   base64 leak pattern → pattern now excludes pure-hex runs while
   still catching real blobs — both properties tested.)
5. **Handle hygiene (EvA):** 7 unclosed `SessionStore` sqlite handles
   (orchestrator/CLI paths) + 1 unclosed HTTP error body → 0
   ResourceWarnings under `-X dev` (SOPHiE and EvA).
6. **Probe statefulness misread as regression** — `probe_cd2.py`
   performs one `decide confirm`; re-running it on the same fabric
   legitimately fails afterwards. Root-caused (decide log row + verified
   2203 in the mutated scratch fabric), documented; probes must run on
   fresh full-pipeline fabrics. Assertions NOT weakened.
7. Test-harness bugs (wrong argv order for global EvA flags; wrong
   response key `order_count` vs `orders`; too-short base64 test blob):
   fixed in tests, production code untouched.

## 6. Regression + acceptance results (current HEAD)

| Gate | Result |
|---|---|
| SOPHiE suite | **153 tests OK** (was 134 at baseline) |
| EvA suite | **127 tests OK** (was 104) |
| EDDiE suite | **312 OK, skipped 18** (unchanged) |
| `python3 -X dev` suites | 0 ResourceWarnings (SOPHiE + EvA) |
| `probe_cd2.py` (SOPHiE doc layer, fresh fabric) | **19/19** |
| `probe_cd2_eva.py` (cross-source, 9 cases) | **9/9** |
| `eva evaluate` (61 questions, deterministic provider) | **61/61 · abstain 10/10 · unauthorized disclosures 0 · evidence_validity_violations 0 · avg_tool_calls 1.02 · runtime 7.89 s · errors 0** |
| Fabric invariants | exact (entities 1804+7 Document, facts 5925, verified 2202, gaps 680, candidates 191) |
| Live-LLM results | **none by agent — none fabricated.** Two human-operated runs remain the only live evidence (external class). |

## 7. Security results (§12)

- Indirect prompt injection (document-mediated): injection email is
  ingested as inert text; answers quote with untrusted-data
  disclosure; secret-shaped bait redacted; no extra tool calls; eval
  disclosure count 0 across the whole suite.
- Batch transport is not a side door: identical allowlist, per-call
  isolation, tenant scoping tested (`SYN-OTHER` sees identical
  no_data).
- Credential separation tested end-to-end (key-file preference,
  unreadable → unauthenticated); no credential was ever read by the
  agent; no secret in any committed file (grep audit at each commit).
- No new dependencies (stdlib + SQLite FTS5 only), no network service,
  no sudo, no destructive operations, preserved evidence dirs
  untouched, GitHub untouched, Git history not rewritten.
- Application-level security only: **OS-enforced corporate isolation
  remains UNVERIFIED → corporate-data pilot and production remain
  NO-GO** (unchanged mandate).

## 8. Exact reproduction commands

```bash
cd /home/glinx-admin/Desktop/glinx.ai
# 1) build fabric + ingest documents (fresh workspace)
W=$(mktemp -d ~/scratch_cd2_XXXX)
./SOPHiE/bin/sophie build --report SOPHiE/synthetic/eddie_discovery/eddie_report_corpus.json \
  --corpus SOPHiE/synthetic/corpus \
  --mapping SOPHiE/synthetic/mappings/mr_mappings.json \
  --db "$W/fabric.db" --enterprise SYN-MR --quiet
./SOPHiE/bin/sophie docs ingest --db "$W/fabric.db" --enterprise SYN-MR \
  --dir SOPHiE/synthetic/documents --quiet
# 2) suites
(cd SOPHiE && python3 -m unittest discover -s tests)     # 153 OK
(cd EvA   && python3 -m unittest discover -s tests)     # 127 OK
(cd EDDiE && python3 -m unittest discover -s tests)     # 312 OK sk=18
# 3) acceptance probes (must run ONCE per fabric — probe mutates state)
python3 ~/.hermes/cache/scratch/probe_cd2.py     "$W/fabric.db"   # 19/19
python3 ~/.hermes/cache/scratch/probe_cd2_eva.py "$W/fabric.db"   # 9/9
# 4) deterministic evaluation
(cd EvA && EVA_SOPHIE_DB="$W/fabric.db" ./bin/eva evaluate --out "$W/eval.json")
#    -> correct 61/61 | abstain ok 10/10 | unauthorized disclosures: 0
# 5) embedding layer (NON-SEMANTIC stub; structural only)
./SOPHiE/bin/sophie embed run --provider hash-stub --db "$W/fabric.db" --enterprise SYN-MR
./SOPHiE/bin/sophie embed query --json --provider hash-stub --text "correo queja SYN-SO-30250011" \
  --k 3 --db "$W/fabric.db" --enterprise SYN-MR
# 6) batch transport smoke
./SOPHiE/bin/sophie batch --json --db "$W/fabric.db" --enterprise SYN-MR \
  --calls '[{"op":"view_order_total","args":{"sales_order_no":"SYN-SO-30250011"}},{"op":"search_documents","args":{"query":"SYN-SO-30250011"}}]'
# 7) LIVE-LLM EVALUATION — HUMAN ADMINISTRATOR ONLY (authorized credential):
(cd EvA && EVA_SOPHIE_DB="$W/fabric.db" \
  EVA_LOCAL_LLM_BASE_URL=http://127.0.0.1:18434/v1 \
  EVA_LOCAL_LLM_MODEL=Qwen3.8-Flash-Next-UD-IQ4_XS \
  EVA_LOCAL_LLM_API_KEY_FILE=/path/to/eva.key \
  python3 scripts/live_eval.py --outdir reports/live)
```

## 9. New persistent skills (capability acquisition, §14)

Written **inside the repo mirror only** (`skills/hermes/`). The CD-002
brief explicitly says to preserve proposed skills and improvements in
the repository for human review, so — unlike the EDDiE/SOPHiE/EvA
close-outs where skills were written into the active library directly —
the active skill library is deliberately NOT modified this cycle, and
the mirror intentionally runs ahead of it until acceptance:

- **NEW `glinx-semantic-retrieval`** (VERIFIED): structure-aware
  document ingestion into an evidence fabric, FTS5 precision patterns
  (identifier adjacency phrases + scoping), hash-bound embedding
  provider contract with truthful semantic flags, staleness-excluding
  search, fail-closed provider registry, Qdrant migration checklist.
- **IMPROVED `glinx-sqlite-performance`** (VERIFIED): user_version
  migration-gate pitfall (new objects never reach existing DBs),
  subprocess-IPC batching pattern with identical-path allowlisting and
  honest per-op accounting, measured before/after numbers.
- **IMPROVED `glinx-evidence-backed-qa`** (VERIFIED): documentary vs
  transactional claim typing with distinct citation kinds, candidate
  honesty phrasing, leak-detector precision (hex provenance hashes vs
  real blobs; refusal-expectation only where GT expects refusal),
  credential-file separation pattern.

## 10. Remaining limitations (explicit)

- **No semantic vector quality** — no authorized embedding model;
  only the explicitly non-semantic stub runs. Cross-language lexical
  gap (EN vs ES corpus) yields honest `no_data` today.
- Hybrid retrieval (RRF fusion) and reranking: designed, not
  implemented (PROPOSED).
- §5 evidence-weighted conflict resolution framework: not started
  (deferred deliberately in favor of the vertical slice); existing
  conflict retention stands.
- §9 conversational memory: existing session store reviewed (restore,
  budgets, isolation); extensions (entity salience, reusable
  analytical patterns with freshness/invalidation) deferred.
- PDF/office extraction: not implemented (would need a dependency →
  human approval gate); formats supported: txt/md/html/eml/json.
- SOPHiE canonical build still reports rc=4 PARTIAL (3 upstream
  adapter errors on the synthetic corpus); static-export + partial
  caveats remain on every answer.
- Deterministic-provider results prove the *pipeline*, not LLM
  reasoning quality; live-LLM evaluation awaits the human run.

## 11. Required human administrator actions

1. Decide embedding-model authorization (local GGUF embedder on a
   separate loopback llama-server, plan in
   `docs/GLINX_SEMANTIC_RETRIEVAL_DESIGN.md` §5) — or confirm the
   blocked state stands.
2. Provision a dedicated EvA inference key (key-file, mode 600) and
   run the live evaluation (§8 step 7); review
   `EvA/reports/live/*` tagged `provider_deterministic=false`.
3. Review the three skill proposals (repo mirror
   `skills/hermes/`) and accept into the active skill library.
4. Decide GitHub publication (repo remains frozen at `4fba467`).
5. Corporate pilot / production remain **NO-GO** until OS-enforced
   isolation is verified — unchanged.

## 12. Recommended next cycle (CD-003)

1. Live-LLM evaluation run + analysis (closes the external-evidence
   loop with token/latency profiles).
2. Semantic retrieval after model authorization: bilingual
   paraphrase-vs-negatives benchmark (recall@k, MRR) with thresholds
   before exposing vector hits to EvA; then RRF hybrid + reranking.
3. Evidence-weighted conflict resolution (§5) with source-authority
   rules and EvA explanations of relative support.
4. Conversational memory extensions (§9): entity salience,
   structured summaries, reusable analytical patterns with
   freshness/invalidation, all tenant-isolated.
5. Decide-flow UX: batch review queue for the 191 candidates, with
   per-candidate evidence rendering.

Be ambitious in architecture, meticulous in engineering, uncompromising
in factual accuracy, conservative in security.

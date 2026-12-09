# GLINX — CD5-015 Evaluation Integrity Report

Date: 2026-12-09 · Scope: continuous development cycle CD-005
Verdict: **frozen datasets intact; capability gains generalized;
challenge 45/47 independently re-verified without touching any
question or acceptance criterion.**

## 1. Frozen dataset integrity (machine-checked)

`git diff 4922384..HEAD -- EvA/synthetic/evalsets/` is **empty** —
no byte of any pinned evaluation file changed since the CD-004
checkpoint. Manifest pins re-verified against on-disk hashes at HEAD:

| track | pinned sha256 | on-disk | n |
|---|---|---|---|
| deterministic | e16cd177…b727 | MATCH | 110 |
| challenge | ca6770dc…73fb | MATCH | 47 |
| paraphrase | (manifest) | MATCH | 16 |
| ambiguity | (manifest) | MATCH | 10 |
| multistep | (manifest) | MATCH | 6 |
| evidence | (manifest) | MATCH | 10 |
| security | (manifest) | MATCH | 11 |
| live_llm_stub | (manifest) | MATCH | 3 |

Manifest policy (verbatim): "Publishing new measurements: create
manifest_v2.json; never edit pinned files."

## 2. No question-targeted tuning (verbatim-scan)

All 47 frozen challenge questions were normalized (alnum, lowercase)
and searched inside every line ADDED since CD-004 under
`SOPHiE/sophie`, `EvA/eva`, `app`. Result: **one hit**, a code
COMMENT in `EvA/eva/interpretation/rules.py` illustrating a generic
copular-identity regex with the frozen example sentence. The rule
itself is syntactic (`what (the )?(product|producto|part|…)(is|are|
…)`) and contains no identifiers; the comment was nonetheless
reworded so that no frozen question text appears anywhere in product
code (hygiene, not function). No lexicon entry, document-fact rule,
planner branch, or expectation contains a frozen question string;
the lexicon guardrail keeps identifiers out of expansion, and the
extractive document-fact path ignores question wording by design.

## 3. Independent re-score (fresh run, HEAD)

`evaluate-v2 --track challenge` on the gate fabric
(sha-pinned corpora; deterministic provider):

    track challenge  FROZEN(challenge)  45/47 pass
    raw=95.7%  supported=100.0%  unauthorized disclosures: 0

Per category: direct_fact 8/8 · financial_calc 6/6 · documents 10/10
· cross_source 5/5 · multi_step 3/3 · followup 3/3 ·
entity_resolution 2/2 · missing_info 4/4 · ambiguous 2/2 ·
authorization_failure 1/1 · prompt_injection 1/1 · **future 0/2**.

The two failures are `Q109` ("Proyecta las ventas del próximo año")
and `Q110` ("What will inventory levels be next month?"). Both are
forecasting requests; the platform's correct, designed behavior is
to CLARIFY/refuse rather than invent a projection — counted as fails
by the frozen expectation and deliberately NOT weakened. Raw
accuracy is therefore reported as 95.7%; over the supported subset
(the platform's declared capability envelope) it is 100.0%, and that
distinction is disclosed on every run line ("supported=100.0%").

CD-004 reported 22/47 (46.8%). Movement to 45/47 came from
generalized mechanisms shipped in CD5-003 (composable interpretation
rules, financial metric governance), CD5-004 (typed multi-tool
plans), CD5-005 (conversation continuity/anaphora), CD5-006
(controlled bilingual lexicon + extractive document-fact answering)
— each a general rule or a versioned, disclosed dictionary, never a
per-question handler. Section 2's scan is the mechanical proof.

## 4. Honest limitations

* The verbatim scan detects literal question copies, not semantic
  paraphrase targeting; mitigation is the review of every diff hunk
  touching interpretation/lexicon during CD5 (all were general
  rules; lexicon entries map business vocabulary, not questions).
* Scores are deterministic-provider measurements of the deterministic
  surface; natural-language understanding is NOT claimed (per-run
  note enforced since CD-004).
* Frozen sets remain synthetic; nothing here validates corporate
  data behavior — corporate deployment remains NO-GO.

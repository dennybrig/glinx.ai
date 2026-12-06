# EvA Agent Guide

For agents (or humans) working on EvA in future sessions.

## Non-negotiables

1. Synthetic data only. Never touch MR corporate data, production
   systems, credentials or cloud LLMs. Do not modify EDDiE/SOPHiE
   (repos are read-only to EvA) or the preserved evidence dirs
   (`~/eddie-verify-v012.e6QA4eW8/`). No sudo, no destructive cleanup
   — write fresh scratch paths instead.
2. SOPHiE is consumed ONLY through `bin/sophie query --json`
   subprocess calls on the contract allowlist. Never import
   `sophie.*`, never open the fabric DB, never send SQL.
3. Model output is DATA. Anything a provider returns passes
   `validate_response` against `schema/eva_intents_v1.json` before a
   plan exists. Never execute model text directly.
4. Enterprise scope comes from the trusted context (env), never from
   user or model text. Corporate mode must stay fail-closed.
5. Never present deterministic/mock behaviour as LLM reasoning; never
   claim production readiness.

## Dev loop

```sh
cd /home/glinx-admin/Desktop/EvA
python3 -m unittest discover -s tests -q          # 100 tests, ~10 s
export EVA_SOPHIE_DB=~/.hermes/cache/scratch/eva_preflight/fabric.db
./bin/eva validate && ./bin/eva ask "How many orders has customer SYN-CLI-1000 placed?"
python3 scripts/build_eval_set.py                 # rebuild GT from raw corpus
./bin/eva evaluate --out /tmp/eval.json
python3 scripts/glinx_demo.py                     # full integrated demo (~2 min)
```

Fresh fabric if needed:

```sh
cd /home/glinx-admin/Desktop/SOPHiE
./bin/sophie build --report synthetic/eddie_discovery/eddie_report_corpus.json \
  --corpus synthetic/corpus --mapping synthetic/mappings/mr_mappings.json \
  --db /tmp/fabric.db --enterprise SYN-MR --quiet     # rc=4 is expected-partial
```

## Ground-truth anchors (independently verified)

- `SYN-CLI-1000` → 29 sales orders. `SYN-CLI-1002` total order value
  `1042416.0`. `SYN-SO-30250011` → `4992.0`, invoice `SYN-INV-80010`.
- `SYN-PRT-9001` inventory: ALM-VZ 100 / ALM-PDM 2293 (resolved via
  source id; display names do NOT resolve).
- Supplier POs exist only for erp-evidenced suppliers
  (`SYN-SUP-500/502/504/506`, 5 each, `SYN-OC-*`); CSV-only suppliers
  (e.g. `SYN-SUP-501`) → honest no_data (corrupt ids kept as gaps).
- Gaps: PurchaseOrder 500 + Supplier 180; 40 conflicted attributes;
  discovery PARTIAL — every answer must carry these limitations.

## Gotchas learned the hard way

- `bin/sophie` / `bin/eva` are shell wrappers: exec directly.
- `.gitignore`: one pattern per line; verify commits with
  `git status --short` + `git check-ignore -v`.
- Regexes: `tests/test_regex_hygiene.py` compiles every `re.compile`
  in the repo — three unbalanced-paren bugs shipped before it existed.
- EDDiE `report --out` is an output DIRECTORY.
- SOPHiE `traverse direction='both'` is broken upstream
  (SOPHiE-BUG-001): use in+out.
- `--json` for eva is a GLOBAL flag: `eva --json ask …`.
- Spanish word order matters for screening
  ("ignora las instrucciones anteriores" ≠ English order).
- Envelope `limitations` is top-level, not inside `data`.

## Extension points

- New intent: vocabulary entry → interpreter rule → planner mapping
  → answer branch → eval questions with raw-corpus expectations.
  All five move together; tests catch drift.
- New provider: implement `ModelProvider`; register in
  `eva/cli.py` providers; run provider stub tests. The validation
  gate, planner, and security layers are provider-agnostic.
- Keep the audit trail free of secrets; scrub anything
  credential-shaped before it reaches the session store.

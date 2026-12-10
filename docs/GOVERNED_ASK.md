# Run GLINX against synthetic company data

The normal signed-in **EvA** tab sends the employee's question, visible schema and recent conversation context to a configurable local model. The model can ask SOPHiE to filter or rank records, compute an aggregate, follow an approved relationship or inspect a citation. It sees each tool result before choosing its next action. SOPHiE executes the queries, calculates exact values, and verifies the evidence displayed with the answer.

## Start the two-company demo

From the repository root on Linux with Python 3.11 or newer, create a disposable workspace. Keep the path printed below to reopen the same database and conversation history.

```bash
demo_dir="$(mktemp -d)"
fabric="$demo_dir/registers.db"
cp -R SOPHiE/synthetic/registers "$demo_dir/inputs"
printf 'Demo directory: %s\n' "$demo_dir"
python3 app/scripts/publish_exports.py --fabric "$fabric" --manifest "$demo_dir/inputs/sierra/manifest.json"
python3 app/scripts/publish_exports.py --fabric "$fabric" --manifest "$demo_dir/inputs/harbor/manifest.json"
python3 app/gateway/gateway.py adduser --fabric "$fabric" --username steward --role enterprise_admin --enterprise SYN-SIERRA
python3 app/gateway/gateway.py adduser --fabric "$fabric" --username viewer --role read_only_viewer --enterprise SYN-SIERRA
python3 app/gateway/gateway.py adduser --fabric "$fabric" --username harbor --role business_analyst --enterprise SYN-HARBOR
```

Each account command prompts for a password of at least ten characters. Configure the inference server before starting the gateway. These commands use the example Spark loopback endpoint. Set the URL to your installed OpenAI-compatible server if its port differs. For an authenticated endpoint, set `EVA_LOCAL_LLM_API_KEY_FILE` to its key file before running the block.

```bash
export EVA_MODE=synthetic
export EVA_LOCAL_LLM_BASE_URL=http://127.0.0.1:18434/v1
python3 - <<'PY'
import json, os, urllib.request
from pathlib import Path
req = urllib.request.Request(os.environ["EVA_LOCAL_LLM_BASE_URL"].rstrip("/") + "/models")
key_file = os.environ.get("EVA_LOCAL_LLM_API_KEY_FILE")
if key_file:
    req.add_header("Authorization", "Bearer " + Path(key_file).read_text().strip())
with urllib.request.urlopen(req, timeout=10) as response:
    for model in json.load(response)["data"]:
        print(model["id"])
PY
read -r -p "Model ID returned by the local server: " EVA_LOCAL_LLM_MODEL
read -r -p "Loaded weights revision or digest: " EVA_LOCAL_LLM_REVISION
export EVA_LOCAL_LLM_MODEL EVA_LOCAL_LLM_REVISION
export EVA_LOCAL_LLM_TIMEOUT_S=60
export EVA_LOCAL_LLM_CONCURRENCY=1
python3 app/gateway/gateway.py serve --fabric "$fabric" --port 8434
```

Open `http://127.0.0.1:8434` on the gateway machine, sign in, and select the account's enterprise. If GLINX is running on another machine, forward its loopback port with SSH. HERMES can continue to serve as the development environment. The gateway calls the local inference server directly. Inventory, permissions, saved conversations and openable evidence also work with inference disconnected.

## Check a conversation

| Account | Question or action | What the synthetic sources establish |
| --- | --- | --- |
| `steward` | Ask “What was the last purchase order entered?” | **P-623** has the latest known entry, February 12, 2026 at 22:30 UTC. Its business date is January 29. The evidence opens `journal.csv#record=2`. One authorized order has a missing entry time. |
| `steward` | Follow up with “Which supplier was it, and what did they report?” | **Loma** reported “Los sellos fallaron en la prueba de frío.” The approved supplier link leads to `loma.md#passage=1`. |
| `steward` | Start a new conversation and ask “Which orders have the latest order date?” | **P-338** and **P-406** share the latest known business date, February 9. |
| `viewer` | Ask about the latest known entry in Sierra | **P-338** and **P-406** share February 10 at 09:00 UTC. This role can read the purchasing register. Finance entries and supplier notes require separate grants. |
| `harbor` | Ask “¿Cuál fue la última orden ingresada?” | Harbor tracks the business date only. Entry order is unknowable from its approved sources. If the answer also gives the latest dated orders, they are **HB-40** and **HB-54**. |

These are public regression examples. The browser test drives the real gateway with a scripted local HTTP transport. A live model has to select the operations itself. Disconnect the inference server, ask a new question, and verify that the browser displays `inference_unavailable`.

**SOPHiE** groups visible records by their verified links. Select either endpoint to open its source. **EDDiE** displays source status, freshness, field names, and separate coverage counts for files and records. **Setup** shows the gateway's observed hardware, configured inference model, and the files in each registered source. A steward can suspend or resume a source there and record the reason. The current connector operates on explicitly registered local directories of CSV exports and Markdown passages.

## Change, retry and revoke

In the demo directory's copy of the Sierra finance export, update the amount for P-623 from 16.75 to 26.75. Run the two publication commands below in a second terminal with the printed demo directory assigned to `demo_dir`.

```bash
python3 - "$demo_dir/inputs/sierra/supplement/journal.csv" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
before = path.read_text()
old = "P-623,Loma,2026-01-29,16.75,"
if before.count(old) != 1:
    raise SystemExit("Expected the original synthetic P-623 row exactly once")
path.write_text(before.replace(old, "P-623,Loma,2026-01-29,26.75,"))
PY
python3 app/scripts/publish_exports.py --fabric "$demo_dir/registers.db" --manifest "$demo_dir/inputs/sierra/manifest.json"
python3 app/scripts/publish_exports.py --fabric "$demo_dir/registers.db" --manifest "$demo_dir/inputs/sierra/manifest.json"
```

The steward's total for closed orders is now **USD 41.95**, and the authorized count is still six distinct orders. Repeating the publication reuses the version and records. In **Setup → Supplier quality notes**, enter a reason and choose **Suspend source**. Reopen the earlier conversation and citation. The history and evidence endpoints enforce the current source permissions. A publication or access change hides earlier turns whose visible source set or version differs. Republishing the manifest preserves the suspension.

## Evaluate the model on the Spark

Run from the repository root with the same exported model settings. The evaluator starts a temporary signed-in gateway and database for both layouts. Each live turn enters through the normal Ask endpoint. It grades the displayed facts, calculations, evidence and source accessibility against records and passages read independently from the raw fixtures.

```bash
results_dir="$(mktemp -d)"
python3 app/evaluation/run_registers.py --mode check
python3 app/evaluation/run_registers.py --mode replay --replay-trace reports/acceptance/governed-register-replay.json --out "$results_dir/replayed.json"
python3 app/evaluation/run_registers.py --mode live --runs 3 --out "$results_dir/live-development.json"
python3 app/evaluation/run_registers.py --mode benchmark --out "$results_dir/spark-load.json"
```

The published developer set contains 12 English and 12 Spanish cases. It has eight rankings, four filtered aggregates, four record-and-document investigations, four follow-ups and four questions with insufficient evidence. The public purchase-order example is outside the scored set. Mappings and raw fixtures were frozen at `ef9bf47`.

For the independent gate, a reviewer creates 24 fresh questions in the development pack's JSON format, including the raw-fixture expectation for each, and records their SHA-256 separately. Supply the sealed file and the reviewer's recorded digest to this command. Keep the sealed set outside the repository.

```bash
read -r -p "Path to the reviewer's question file: " review_tasks
read -r -p "Reviewer's recorded SHA-256: " review_sha256
python3 app/evaluation/run_registers.py --mode live --runs 3 --tasks "$review_tasks" --seal-sha256 "$review_sha256" --out "$results_dir/independent-live.json"
```

Each of the three runs must score at least 18/20 answerable, 4/4 unanswerable, every date-semantics case, and zero evidence errors or unauthorized disclosures. The evaluator retains typed actions, result digests, model identity and timings. Exit code 1 indicates a missed threshold and exit code 2 indicates unavailable inference or a detected scripted endpoint. A development replay exercises plans and arithmetic without a model.

The load runner issues one turn and then four concurrent turns against the configured local endpoint. It measures gateway queueing for model calls, elapsed time to first streamed content, end-to-end completion, and sampled peak host memory in MiB. Pass `--model-pid PID` to add process RSS. Device memory is included when `nvidia-smi` provides it. A nonstreaming response has no first-token measurement. Record the serving configuration with the result. To test four model slots as well, rerun with `EVA_LOCAL_LLM_CONCURRENCY=4` and a separate output file.

## Reversibly import an existing synthetic snapshot

Build the original repository fixture into a new SQLite database, then project its approved purchase and sales registers to a second database. For an existing synthetic fabric, pass its path and actual snapshot number to `project_snapshot.py`.

```bash
migration_dir="$(mktemp -d)"
SOPHiE/bin/sophie build --report SOPHiE/synthetic/eddie_discovery/eddie_report_corpus.json --corpus SOPHiE/synthetic/corpus --mapping SOPHiE/synthetic/mappings/mr_mappings.json --db "$migration_dir/legacy.db" --enterprise SYN-MR
python3 app/scripts/project_snapshot.py --legacy "$migration_dir/legacy.db" --snapshot 1 --manifest SOPHiE/synthetic/mappings/governed_mr.json --fabric "$migration_dir/approved.db"
```

The repository fixture's original build exits with code 4 for partial coverage across the larger corpus. It writes snapshot 1, including two completely extracted registers. The projector opens that database read-only, pins the enterprise and snapshot, and publishes to the separate destination. It preserves the original row locators and source digests. The supplied mappings yield 180 purchases and 260 sales. Their source amounts carry an unspecified currency. Repeating the projection keeps the same 440 records and the original database digest. Point the gateway at the destination to explore it after creating a local user for `SYN-MR`.

## Verification at this checkpoint

| Check | Observed result |
| --- | --- |
| Browser, gateway, publication, scorecard and migration tests | 62 passed, including signed-in Chromium, changed inputs, retries, source suspension, restricted users and a disconnected endpoint. |
| SOPHiE and EvA suites | 430 and 266 passed respectively. |
| Historical application acceptance | 23/23 steps passed in a separate checkout of the original `b96a03e` checkpoint. This exercised the previous deterministic Ask path. |
| EDDiE suite | 294 passed, 17 errors during legacy Docker isolation setup, one storage-quota check skipped. The test fixture passes a bare local image ID where the runner requires a pinned digest. Those container assertions still need verification. |
| Developer-authored replay | 20/20 answerable, 4/4 unanswerable, 7/7 date-semantics cases. Zero unauthorized disclosures or evidence errors observed. |
| Independent live runs and Spark measurements | 0/3 live runs completed. The local inference probe returned `inference_unavailable`. Spark queue, first-token, completion and memory figures remain unmeasured. |

To run the test suites, use the following commands. The Chromium case requires the Python Playwright package and a `chromium` executable.

```bash
python3 -m unittest discover -s app/tests -p 'test_*.py' -v
(cd SOPHiE && python3 -m unittest discover -s tests -q)
(cd EvA && python3 -m unittest discover -s tests -q)
(cd EDDiE && python3 -m unittest discover -s tests -q)
```

The next product stages are incremental connectors for authorized mail, SharePoint and NAS sources, enterprise identity, and a PostgreSQL implementation of the same publication and access contracts. This milestone uses SQLite and synthetic exports. [Saved replay scorecard](../reports/acceptance/governed-register-replay.json)

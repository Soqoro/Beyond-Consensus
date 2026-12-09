# Experiment D with Gemini as planner

Google's `gemini-4-argon` supplies one plan per question and team size on the graded three-benchmark cohort. The 115 questions (50 MATH-500, 50 MedQA and 15 AIME 2025) at sizes 2 through 8 give 805 attempts. The reference is original-Qwen scope `c65a0c4feac0e2f510d1b7ee7368868f321ec93422f2ae091459f59b3875cf3d`. The cohort was narrowed after observing the original two-arm AIME 2026 results. GPQA-Diamond has separate qualification.

Each Google request carries the exact public user-message text from the frozen single-question planner. It asks for a DAG of `n+2` tasks. Google receives the question, options when present, instructions and output schema. The local evaluator retains the answer keys and adjudications. The endpoint uses temperature zero, one candidate, a 4,096-token output limit and Google's structured JSON output. Thinking uses the endpoint default. The local Qwen arms used greedy token-level grammar constraints. All arms use the same independent DAG validator. Interpret the comparison as one between deployed planner configurations. [Google generateContent](https://ai.google.dev/api/generate-content)

The pinned Qwen3.5-27B worker executes valid proposals. The clean phase has 161 shards and at most 5,635 worker calls. Every completed workflow, including a wrong clean answer, goes through an independent physical repair for each single-owner loss. The clean results determine the exact repair array and worker-call bound. Each allocation uses one GPU with at least 80 GB of memory. The arrays use HPCAIq and may run up to three elements concurrently. The login driver submits through the existing shared registry and checks Slurm completion receipts before advancing.

## Launch from the Jupyter login terminal

From the pinned checkout, use the existing Python environment and staged expanded runtime. Set a Gemini key in the current shell if needed. The preparation step looks up the model using your account and validates the exact cohort before paid generation. [Google models.get](https://ai.google.dev/api/models#method:-models.get)

```bash
(
  set -euo pipefail
  umask 077
  store=/dataset/suaq0001/beyond-consensus
  py="$store/envs/bc-gpu-py312/bin/python"
  launch="$PWD/scripts/single_question/expansion/gemini.py"
  out="$store/diagnostics/expanded-gemini-three-benchmarks-v1"
  if [[ -z ${GEMINI_API_KEY:-} ]]; then
    read -rsp 'Gemini API key: ' GEMINI_API_KEY
    printf '\n'
  fi
  export GEMINI_API_KEY HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
  "$py" -I -B "$launch" prepare
  log=$(mktemp "$out/driver.XXXXXX.log")
  nohup "$py" -I -B -u "$launch" drive >"$log" 2>&1 </dev/null &
  printf 'Driver PID %s, log %s\n' "$!" "$log"
)
```

The detached driver makes the hosted calls on the login node, removes the API key from the environment used to submit Slurm jobs, queues the clean array, waits for its receipts, queues the repair array and writes the report. Watch the printed log with `tail -f`. The two GPU phases stay within the three-slot limit and leave one personal slot available. A login node must allow the detached process to persist.

Each request has a durable reservation and result. A transport or HTTP failure pauses the driver and preserves the case. Examine the last logged outcome and the account's model access or quota. After resolving it, repeat the launch block to continue. Completed calls are reused. A process interruption after reservation but before receipt is classified as unknown delivery and remains in the denominator. Model access failures during preparation consume zero generation calls. A separate phased interface is available through `plan`, `submit clean`, `submit repair` and `report`. New repair submissions require every clean shard receipt.

## Outcomes and metering

`results.json` records all 805 attempts, stage coverage, provider outcomes and reported model versions. A provider error has its own status and contributes zero to the valid and correct counts. Rows with missing usage have null total planner tokens. The report also gives known planner usage and the number of unmetered attempts. It preserves Google's raw usage metadata in the proposal receipts, including any reported thought tokens. The endpoint's prompt and output tokens use Google's accounting. Repair-token comparisons use the common worker's tokenizer for every planner.

The report joins all three earlier planners by dataset, source ID and team size. Each Gemini-versus-reference cost estimate uses its own jointly all-owner-correct intersection. `all_four` uses one common intersection for the four planner rows. The mean and worst-owner columns average each case's mean or maximum cost over its individual owner losses. Tables are provided overall and by dataset and size. A report is final only after all required execution receipts, worker accounting and answer grades resolve. Unknown hosted billing is recorded independently.

After repair, check `coverage.pending_math`. New unmatched MATH outputs appear in `math-review.private.json` with blinded review IDs. Use the original adjudication format in the Gemini output directory: `math-judgments.json` has `scope_digest`, `reviewer`, `kind` (`human` or `AI-assisted`) and an `artifacts` map from review IDs to JSON booleans. Run `gemini.py report` to apply the grades. Keep campaign outputs and keys on the cluster.

Offline controls use `python -I -B scripts/single_question/expansion/check_gemini.py` with an optional `--runtime` pointing to an unpacked copy of the frozen package. They exercise the 805-request design, provider metering, interruption handling, clean execution, snapshot replay, all-owner recovery and final reporting with fixtures.

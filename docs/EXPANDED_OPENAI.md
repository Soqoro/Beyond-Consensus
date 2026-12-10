# OpenAI planning during the Gemini queue

The OpenAI arm uses `gpt-6-luna` on the same 50 MATH-500, 50 MedQA and 15 AIME 2025 questions, at every team size from 2 through 8. Each question–size pair gets one hosted proposal. The new arm has its own checkout, scope, proposal receipts and Slurm submissions. The active Gemini driver uses its pinned checkout at `bc3ce44`.

## Start now in the second Jupyter terminal

From this release checkout, run the following command.

```bash
bash scripts/start_openai_plan.sh
```

Preparation checks the account's model access, verifies the original cohort and worker inventory, and binds all 805 public request bodies. The helper prompts privately if `OPENAI_API_KEY` is missing. It prints the PID and log path for the detached login-node planner. The launcher also supports `--dry-run`. Keep the current Gemini driver running.

The planning log prints progress every 25 receipts. It ends with the counts of valid plans, invalid plans and provider errors, using the worker runner's own validator. This stage consumes hosted API tokens and zero Slurm allocations. It stops after validation. Repeating the command reuses recorded receipts. A failed or interrupted request retains its original reservation. Inspect any reported service error before continuing.

## Run the workers later

After Gemini finishes **both clean execution and owner-loss repair**, run this from the OpenAI checkout in the login terminal. It uses the existing per-user registry and the three-GPU cap.

```bash
(
  set -euo pipefail
  umask 077
  store=/dataset/suaq0001/beyond-consensus
  out="$store/diagnostics/expanded-openai-three-benchmarks-v1"
  test -s "$out/proposals.json"
  log=$(mktemp "$out/workers.XXXXXX.log")
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
  nohup "$store/envs/bc-gpu-py312/bin/python" -I -B -u \
    scripts/single_question/expansion/openai_expanded.py drive >"$log" 2>&1 </dev/null &
  printf 'OpenAI worker driver PID %s, log %s\n' "$!" "$log"
)
```

The sealed proposals feed 161 clean shards with the pinned Qwen3.5-27B worker. At most 5,635 clean worker calls are possible. Every completed clean workflow is tested after each individual owner loss. The driver writes `results.json` and a blinded math review packet. Re-run the launcher's `report` action after grading any new math answers. The join keys are dataset, question ID and team size, preserving the three completed Qwen controls and allowing subsequent comparisons with the final Gemini rows.

## Hosted interface

The planner sends the canonical public prompt and requests a strict JSON organisation through the OpenAI Responses API. The requested output cap is 4,096 tokens including reasoning. Sampling and reasoning settings use the endpoint defaults. Each receipt records the returned model identifier, finish status and available provider token breakdown. Refusals and incomplete outputs cannot enter worker execution. Unknown usage remains visible. API responses use `store=false`. The comparison measures the deployed model and decoding interface. [Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create) and [structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

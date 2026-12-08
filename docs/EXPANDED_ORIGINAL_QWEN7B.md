# Expanded Experiment D planner follow-up

The first new planner is the original Qwen2.5-7B-Instruct checkpoint at revision `a09a35458c702b33eeacc393d103063234e8bc28`, loaded without an adapter. Gemini, OpenAI, Mistral and Llama are the subsequent planner arms. The current launcher dispatches the original 7B arm only. When adding a hosted arm, record its provider, endpoint model ID or snapshot, decoding interface and actual token accounting. Provider-side structured decoding can differ from the local token grammar. Report that difference with the arm.

## Cohort and outcomes

Use the exact questions, source order, source text, team sizes, prompts and reference bindings from expanded parent scope `7a3edf768f5e32dae19084cfe3aa88c4f8e66c35543aead54ae069485b3fbce8`. Retain 50 MATH-500, 50 MedQA and 15 AIME 2025 questions, each at 2–8 agents, for 805 attempts per planner. The follow-up omits AIME 2026 after observing zero joint successes for the two historical planners. This is an outcome-informed cohort change. Preserve the original four-benchmark result.

Issue one planner call per attempt. The requested organisation has exactly `n + 2` tasks. Preserve failure rows. Execute valid plans with the pinned Qwen3.5-27B worker. Run each single-owner loss from the same archived clean snapshot for every completed workflow, including incorrect answers. All-attempt validity and accuracy use 805 as the denominator. The clean cap is 805 planner calls and 5,635 worker calls. The 161 clean shards contain at most five questions each. The repair schedule gets its exact size and descendant-closure call cap from the completed clean plans.

The reporter joins archived step-640 and 27B results by benchmark, question ID and team size. It publishes comparisons for each pair of planners and the three-way intersection, overall and by benchmark and team size. The signed saving in each pair is one minus the first planner’s mean repair cost divided by the second’s. Cost is the within-case mean across owner losses, averaged over mutually all-owner-correct cases. The worst-owner column averages the within-case maximum across that same set. Empty intersections have null costs. Bootstrap intervals use the parent’s 2,000 question-clustered, benchmark-stratified replicates. Paired costs across two different intersections can describe different questions.

The archived controls on the retained cohort give 542 valid plans, 464 completions and 427 all-owner-correct cases for step-640. The 27B gives 686 valid plans, 596 completions and 540 all-owner-correct cases. The MATH grades of these controls are final. Their historical matched set contains 359 cases. The original 7B’s intersections will depend on its measured outputs.

## Run in the Jupyter browser terminal

Use a checkout of this release in its own directory. The existing staged parent runtime and private parent results must be accessible under `/dataset/suaq0001/beyond-consensus/diagnostics`. The parent runtime is read-only for these commands. The scripts use the existing shared per-user submission registry, up to three concurrent array elements, one GPU with at least 80 GB per array element, four CPUs, 128 GB host memory and eight hours maximum per element. Slurm chooses from HPCAIq, NA100q, PA10080q and NH100q. Both the clean and repair arrays keep one of the four personal GPU slots available for another project. Under the shared registry lock, the launcher counts the GPU requests of other running and pending jobs and checks for an active Beyond Consensus campaign before submitting. Each submission returns immediately.

From the root of the pinned checkout, run:

```bash
store=/dataset/suaq0001/beyond-consensus
py="$store/envs/bc-gpu-py312/bin/python"
launch="$PWD/scripts/single_question/expansion/original_qwen.py"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
"$py" -I -B "$launch" prepare && "$py" -I -B "$launch" submit clean
```

After the clean array completes:

```bash
"$py" -I -B "$launch" submit repair
```

Report progress or final outcomes:

```bash
"$py" -I -B "$launch" report
```

The directory `$store/diagnostics/expanded-original-qwen7b-three-benchmarks-v2` contains the bound scope, schedules, execution receipts, private MATH review packet and final joined results. Existing blinded decisions are reused only when the source and entire terminal artifact hash match. Review any new entries in `math-review.private.json`. Store adjudications in `math-judgments.json` with the new scope digest, a reviewer, kind (`human` or `AI-assisted`) and an `artifacts` map from review ID to JSON boolean, then run `report` again. The output records `final` together with clean, repair, incident and grading coverage. Keep private evaluation files on the cluster.

CPU controls run with `python -I -B scripts/single_question/expansion/check_original.py` against the staged parent package. For local verification the control script accepts `--runtime PATH` to a previously unpacked copy. The production launcher uses the frozen cluster path.

## Resume repair array 1135391

The supplied accounting shows five completed shards, three on HPCAIq/node14 and two on NA100q/node01. The other 156 allocations ran on node01, reported a CUDA device unavailable error and produced no case repair directories. The representative traceback ends at the launcher’s first CUDA tensor allocation. The original report recorded 16 of 550 owner-loss tests. Include the failed allocations in Slurm time accounting.

Run this from the recovery checkout in the Jupyter login terminal. Submission returns a Slurm array ID. Each selected shard must have the original failed accounting record, a traceback at the CUDA probe and an untouched case directory path. The retry saves its logs and index mapping in `repair-retry-1135391`. It uses the frozen worker and repair implementation and writes each successful result at its original index.

```bash
py=/dataset/suaq0001/beyond-consensus/envs/bc-gpu-py312/bin/python
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
"$py" -I -B scripts/single_question/expansion/retry_original.py submit
```

The expected submission covers 156 shards and 534 owner losses, using up to three GPUs on HPCAIq/node14. After the array finishes, run `original_qwen.py report` as above and check for 161 repair receipts and 550 owner receipts. The blinded MATH review is a separate input to final accuracy.

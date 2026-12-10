#!/usr/bin/env bash
# Usage: bash scripts/start_openai_plan.sh [--dry-run]
set -euo pipefail
umask 077

case "${1:-}" in
  --dry-run)
    printf '%s\n' 'Would check model access, bind the retained cohort and run hosted planning with CPU validation. 805 proposals, zero GPU submissions.'
    exit 0 ;;
  --help|-h) printf '%s\n' 'Usage: bash scripts/start_openai_plan.sh [--dry-run]'; exit 0 ;;
  '') ;;
  *) printf 'Unknown argument %s\n' "$1" >&2; exit 2 ;;
esac
if [[ -n ${SLURM_JOB_ID:-} ]]; then
  printf '%s\n' 'Run from a Jupyter login terminal.' >&2
  exit 1
fi

store=/dataset/suaq0001/beyond-consensus
py="$store/envs/bc-gpu-py312/bin/python"
scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
entry="$scripts/single_question/expansion/openai_expanded.py"
out="$store/diagnostics/expanded-openai-three-benchmarks-v1"
if [[ -z ${OPENAI_API_KEY:-} ]]; then
  read -rsp 'OpenAI API key: ' OPENAI_API_KEY
  printf '\n'
fi
export OPENAI_API_KEY HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
"$py" -I -B "$entry" prepare
log=$(mktemp "$out/planning.XXXXXX.log")
nohup "$py" -I -B -u "$entry" plan >"$log" 2>&1 </dev/null &
printf 'OpenAI planning PID %s\nLog: %s\n' "$!" "$log"

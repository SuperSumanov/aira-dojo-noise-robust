#!/usr/bin/env bash
set -euo pipefail
workflow=$(cd "$(dirname "$0")/.." && pwd)
repo=$(cd "$workflow/../../../../.." && pwd)
cd "$repo"
input=$1 adapter=$2 output=$3 log=$4 scratch=$5
source "$workflow/common.sh"

data="$log/dataset"
credit=()
if [[ -n ${PATH_LAMBDA:-} ]]; then credit+=(--lambda "$PATH_LAMBDA"); fi
if [[ -n ${PATH_CLIP_TOP:-} ]]; then credit+=(--clip-top "$PATH_CLIP_TOP"); fi
if [[ -n ${PATH_CLIP_BOTTOM:-} ]]; then credit+=(--clip-bottom "$PATH_CLIP_BOTTOM"); fi
training_scripts=my_scripts/train/mle_policy_dk/2xh200

preflight
coefficient_tool="$workflow/root_path/coefficients.py"
if [[ -n ${PREVIOUS_LOG:-} ]]; then
    if [[ $start == prepare_data ]]; then
        grpo_initial=$(python3 "$coefficient_tool" "$PREVIOUS_LOG" grpo)
    fi
    opsd_initial=$(python3 "$coefficient_tool" "$PREVIOUS_LOG" opsd)
    printf 'previous_log=%s\n' "$PREVIOUS_LOG" >> "$log/status.md"
fi
if [[ $start == prepare_data ]]; then
    mark prepare_data
    if [[ -n $adapter ]]; then check adapter "$adapter"; fi
    (
        source "$base/miniconda3/bin/activate" aira-dojo
        export PYTHONPATH="$repo/src"
        python -m mle_policy.src.data.path.build_groups "$data" "$input"
    ) > "$log/data.log" 2>&1
else
    check adapter "$output/basic/lora_adapter"
    [[ -s "$data/groups.jsonl" && -s "$data/samples.jsonl" ]]
fi

beta=${PATH_BETA:-}
if [[ -z $beta ]]; then
    beta=$("$base/miniconda3/envs/aira-dojo/bin/python" - "$data/groups.jsonl" <<'PYTHON'
import json
import sys

with open(sys.argv[1]) as groups:
    task, = {json.loads(line)['task'] for line in groups}
print({'chaii-hindi-and-tamil-question-answering': 1,
       'tgs-salt-identification-challenge': 1,
       'dog-breed-identification': 2}[task])
PYTHON
    )
fi
printf 'PATH_BETA=%s\n' "$beta" >> "$log/status.md"

if [[ $start == prepare_data ]]; then
    (
        source "$base/miniconda3/bin/activate" aira-dojo
        export PYTHONPATH="$repo/src"
        python -m mle_policy.src.others.adv_analysis.root_paths "$data" --beta 0.5 1 2 4 "$beta" "${credit[@]}" > "$data/sweep.json"
        python -m mle_policy.src.data.path.to_training "$data" --beta "$beta" "${credit[@]}"
    ) >> "$log/data.log" 2>&1
    train_grpo "$data/training.jsonl" "$training_scripts/run_qwen3_8_27b_grpo_thinking_fsdp_lora.sh" 64 --train-only
fi

pairs="$log/path_opsd_data/pairs.jsonl"
grpo_rows=$(check parquet "$log/parquet" --train-only | cut -d ' ' -f 1)
opsd_target=$((grpo_rows / 2))
sampling=(--seed "${PATH_OPSD_SEED:-0}" "${credit[@]}")
if [[ -n ${PATH_OPSD_MAX_DRAWS:-} ]]; then sampling+=(--max-path-draws "$PATH_OPSD_MAX_DRAWS"); fi
generate_hindsight mle_policy.src.data.path_opsd.build_dataset --path-dataset "$data" --beta "$beta" --target-rows "$opsd_target" "${sampling[@]}"
train_opsd_and_package "$training_scripts/run_qwen3_8_27b_opsd_fsdp_lora.sh" 64

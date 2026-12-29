#!/usr/bin/env bash
set -euo pipefail
GRPO_MIN_ROWS=${GRPO_MIN_ROWS:-128}
workflow=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$workflow/../../../../.." && pwd)
cd "$repo"
input=$1 adapter=$2 output=$3 log=$4 scratch=$5
source "$workflow/common.sh"
data="$log/dataset"

preflight
if [[ $start == prepare_data ]]; then
    mark prepare_data
    check adapter "$adapter"
    (
        source "$base/miniconda3/bin/activate" aira-dojo
        script=src/mle_policy/scripts/data
        bash "$script/build_all_batches_bigjournal.sh" "$input" "$data"
        expected=$(bash "$script/build_all_batches_bigjournal.sh" "$input" "$data" --print | wc -l)
        actual=$(find "$data/batches" -name manifest.json | wc -l)
        printf 'Built %s/%s batches\n' "$actual" "$expected"
        (( actual > 0 && actual == expected ))
        bash "$script/aggregate_batches.sh" "$data"
        bash "$script/assign_splits.sh" "$data" run 0.1
        bash "$script/to_grpo_metric.sh" "$data"
    ) > "$log/data.log" 2>&1
    train_grpo "$data/thinking/grpo.jsonl" my_scripts/train/mle_policy/2xh200/run_qwen3_8_27b_grpo_thinking_fsdp_lora_continue_metric.sh 128
else
    check adapter "$output/basic/lora_adapter"
fi

pairs="$log/opsd_data/pairs.jsonl"
generate_hindsight mle_policy.src.data.old_opsd.build_dataset --input "$input"
train_opsd_and_package my_scripts/train/mle_opsd/2xh200/run_qwen3_8_27b_opsd_fsdp_lora.sh 128

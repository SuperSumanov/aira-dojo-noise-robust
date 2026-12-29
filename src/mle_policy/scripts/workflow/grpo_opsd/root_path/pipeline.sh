#!/usr/bin/env bash
set -euo pipefail
workflow=$(cd "$(dirname "$0")/.." && pwd)
repo=$(cd "$workflow/../../../../.." && pwd)
cd "$repo"
input=$1 adapter=$2 output=$3 log=$4 scratch=$5
source "$workflow/common.sh"

data="$log/dataset"
GRPO_MIN_ROWS=${GRPO_MIN_ROWS:-128}
credit=()
if [[ -n ${PATH_LAMBDA:-} ]]; then credit+=(--lambda "$PATH_LAMBDA"); fi
if [[ -n ${PATH_CLIP_TOP:-} ]]; then credit+=(--clip-top "$PATH_CLIP_TOP"); fi
if [[ -n ${PATH_CLIP_BOTTOM:-} ]]; then credit+=(--clip-bottom "$PATH_CLIP_BOTTOM"); fi
training_scripts=my_scripts/train

pairs="$log/path_opsd_data/pairs.jsonl"
preflight
opsd_launcher="$training_scripts/mle_opsd/$launcher_dir/run_qwen3_8_27b_opsd_fsdp_lora.sh"
case "$start" in
    prepare_data)
        mark prepare_data
        if [[ -n $adapter ]]; then check adapter "$adapter"; fi
        (
            source "$conda_root/bin/activate" aira-dojo
            export PYTHONPATH="$repo/src"
            python -m mle_policy.src.data.path.build_groups "$data" "$input"
        ) > "$log/data.log" 2>&1
        ;;
    hindsight)
        check adapter "$output/basic/lora_adapter"
        [[ -s "$data/groups.jsonl" && -s "$data/samples.jsonl" ]]
        ;;
    opsd)
        check adapter "$output/basic/lora_adapter"
        [[ -s "$log/path_opsd_data/train.jsonl" ]]
        ;;
esac

if [[ $start != opsd ]]; then
    beta=${PATH_BETA:-}
    if [[ -z $beta ]]; then
        beta=$("$conda_root/envs/aira-dojo/bin/python" - "$data/groups.jsonl" <<'PYTHON'
import json
import sys

with open(sys.argv[1]) as groups:
    task, = {json.loads(line)['task'] for line in groups}
print({'chaii-hindi-and-tamil-question-answering': 1,
       'tgs-salt-identification-challenge': 1,
       'AI4Code': 1,
       'dog-breed-identification': 2}[task])
PYTHON
        )
    fi
    printf 'PATH_BETA=%s\n' "$beta" >> "$log/status.md"

    if [[ $start == prepare_data ]]; then
        (
            source "$conda_root/bin/activate" aira-dojo
            export PYTHONPATH="$repo/src"
            python -m mle_policy.src.data.path.to_training "$data" --beta "$beta" "${credit[@]}"
            python -m mle_policy.src.others.adv_analysis.root_paths "$data" > "$data/sweep.json"
        ) >> "$log/data.log" 2>&1
        SINGULARITYENV_LR=1.4e-5 train_grpo "$data/training.jsonl" "$training_scripts/mle_policy/$launcher_dir/run_qwen3_8_27b_grpo_thinking_fsdp_lora.sh" 64 --train-only
    fi

    grpo_rows=$(check parquet "$log/parquet" --train-only | cut -d ' ' -f 1)
    opsd_target=$((grpo_rows / 2))
    sampling=(--seed "${PATH_OPSD_SEED:-0}" "${credit[@]}")
    if [[ -n ${PATH_OPSD_MAX_DRAWS:-} ]]; then sampling+=(--max-path-draws "$PATH_OPSD_MAX_DRAWS"); fi
    generate_hindsight mle_policy.src.data.path_opsd.build_dataset --path-dataset "$data" --beta "$beta" --target-rows "$opsd_target" "${sampling[@]}"
fi

SINGULARITYENV_LR=1.4e-5 SINGULARITYENV_TEACHER_MIX_COEF=0.025 train_opsd_and_package "$opsd_launcher" 64

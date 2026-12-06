#!/usr/bin/env bash
set -euo pipefail
workflow=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$workflow/../../../../.." && pwd)
cd "$repo"
input=$1 adapter=$2 output=$3 log=$4 scratch=$5
base=/auxstore/cse/d10/data/s1155173938
model=${MODEL_PATH:-Qwen/Qwen3.8-27B}
nproc=${NPROC_PER_NODE:-2}
[[ $nproc == 2 || $nproc == 4 ]]
offload=True
if (( nproc == 4 )); then offload=False; fi
export NPROC_PER_NODE="$nproc" POLICY_OFFLOAD="$offload"
stage=preflight
server=

mark() {
    stage=$1
    printf '%s %s\n' "$(date -Is)" "$*" >> "$log/status.md"
}

stop_server() {
    if [[ -n $server ]]; then
        kill -TERM -- "-$server" 2>/dev/null || true
        wait "$server" 2>/dev/null || true
        server=
    fi
}

trap 'result=$?; stop_server; printf "%s stage=%s exit=%s\n" "$(date -Is)" "$stage" "$result" >> "$log/status.md"' EXIT
[[ -s "$adapter/adapter_config.json" && -s "$adapter/adapter_model.safetensors" ]]
[[ ! -e "$output/basic" && ! -e "$output/opsd" ]]
[[ -n ${SLURM_JOB_ID:-} ]] || { echo 'Run on the allocated GPU node'; exit 2; }
gpu_info=$(timeout 30 nvidia-smi --query-gpu=name,uuid,memory.used --format=csv,noheader,nounits)
printf '%s\n' "$gpu_info"
mapfile -t gpu_ids < <(awk -F ', ' '/H200/ && $3 < 100 {print $2}' <<< "$gpu_info")
(( ${#gpu_ids[@]} == nproc && $(wc -l <<< "$gpu_info") == nproc )) || {
    echo 'This workflow requires NPROC_PER_NODE visible and idle H200 GPUs'; exit 2;
}
export SINGULARITYENV_CUDA_VISIBLE_DEVICES="$(IFS=,; echo "${gpu_ids[*]}")"
compat=()
driver=$(timeout 30 nvidia-smi --query-gpu=driver_version --format=csv,noheader | sort -u)
if (( ${driver%%.*} < 580 )); then
    compat=(--env 'LD_LIBRARY_PATH=/usr/local/cuda/compat:$LD_LIBRARY_PATH')
fi
work=$(mktemp -d "$scratch/grpo-opsd.XXXXXX")
container_work="/tmp/${work##*/}"
printf 'scratch=%s container_work=%s\n' "$work" "$container_work" >> "$log/status.md"

container() {
    singularity exec --nv --cleanenv "${compat[@]}" \
        --env PYTHONUSERBASE="$repo/src/verl/verl_env/packages" \
        --env HF_HOME="$base/transformerscache",HF_DATASETS_CACHE="$base/transformerscache",TORCH_HOME="$base/torchhome" \
        --env TRITON_HOME="$base/triton_home",VLLM_CACHE_ROOT="$base/vllm_cache" \
        --env NPROC_PER_NODE="$nproc",POLICY_OFFLOAD="$offload" \
        --env CUDA_DEVICE_ORDER=PCI_BUS_ID,WANDB_MODE=offline,VLLM_WORKER_MULTIPROC_METHOD=spawn,HF_HUB_OFFLINE=1 \
        -B "$repo/src/verl:/workspace/verl" -B "$base:$base" -B "$scratch:/tmp" \
        "$base/singularity_images/verl_vllm.sif" "$@"
}

check() {
    container env OMP_NUM_THREADS=4 python "$workflow/check_artifacts.py" "$@"
}

export_adapter() {
    local checkpoint=$1 name=$2 expected=$3 step actor target
    step=$(cat "$work/$checkpoint/latest_checkpointed_iteration.txt")
    [[ "$step" == "$expected" ]]
    actor="$container_work/$checkpoint/global_step_$step/actor"
    target="$container_work/export_$name"
    container bash -lc 'cd /workspace/verl; python -c '\''import runpy,torch; torch.cuda.init(); import peft; runpy.run_module("verl.model_merger",run_name="__main__")'\'' merge --backend fsdp --local_dir "$1" --target_dir "$2"' _ "$actor" "$target"
    check adapter "$target/lora_adapter"
    mkdir -p "$output"
    mkdir "$output/$name"
    cp -r "$work/export_$name/lora_adapter" "$output/$name/"
}

mark prepare_data
check adapter "$adapter"
data="$log/dataset"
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
container bash -lc 'cd /workspace/verl; python my_recipes/mle_policy/src/dataset/build_grpo_parquet.py --input "$1" --output-dir "$2" --model-path "$3" --max-length 65536 --enable-thinking true --reasoning-effort medium' _ "$data/thinking/grpo.jsonl" "$log/parquet" "$model" > "$log/parquet.log" 2>&1
counts=$(check parquet "$log/parquet")
read -r train val max_prompt max_response <<< "$counts"
batch=128
if (( train < batch )); then batch=$((train / (nproc * 2) * (nproc * 2))); fi
(( batch > 0 ))
grpo_steps=$((train / batch))

mark grpo "train=$train val=$val batch=$batch steps=$grpo_steps max_prompt=$max_prompt max_response=$max_response"
container bash -lc '
    ulimit -n 65536
    cd /workspace/verl
    export MODEL_PATH="$1" LORA_ADAPTER_PATH="$2" VERL_DATA_DIR="$3/parquet"
    export LOG_FILE="$3/grpo.log" CKPTS_DIR="$4/grpo" EXPERIMENT_NAME="GRPO-${4##*/}"
    export TRAIN_BATCH_SIZE="$5" PPO_MINI_BATCH_SIZE="$5" MAX_PROMPT_LENGTH="$6" MAX_RESPONSE_LENGTH="$7"
    export MICRO_BATCH_SIZE_PER_GPU=2 TOTAL_EPOCHS=1 RESUME_MODE=disable
    export PYTHONPATH="$8" RAY_ACCEL_ENV_VAR_OVERRIDE_ON_ZERO=0
    bash my_scripts/train/mle_policy/2xh200/run_qwen3_8_27b_grpo_thinking_fsdp_lora_continue_metric.sh \
        actor_rollout_ref.actor.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
        actor_rollout_ref.ref.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
        actor_rollout_ref.model.enable_activation_offload=False
' _ "$model" "$adapter" "$log" "$container_work" "$batch" "$max_prompt" "$max_response" "$workflow" > "$log/grpo_launcher.log" 2>&1

mark export_basic
export_adapter grpo basic "$grpo_steps" > "$log/export_basic.log" 2>&1

mark hindsight
port=8000
if [[ -n $(ss -Hltn "( sport = :$port )") ]]; then echo "Port $port already in use"; exit 2; fi
key=$(openssl rand -hex 24)
setsid singularity exec --nv --cleanenv "${compat[@]}" \
    --env PYTHONUSERBASE="$repo/src/verl/verl_env/packages",HF_HOME="$base/transformerscache" \
    --env VLLM_WORKER_MULTIPROC_METHOD=spawn,HF_HUB_OFFLINE=1,PYTHONPATH="$workflow" \
    -B "$base:$base" "$base/singularity_images/verl_vllm.sif" \
    python -m vllm.entrypoints.openai.api_server --model "$model" --served-model-name qwen3.8-27b \
    --reasoning-parser qwen3 \
    --disable-custom-all-reduce --tensor-parallel-size "$nproc" --max-model-len 131072 --max-num-seqs 32 --gpu-memory-utilization 0.95 \
    --host 127.0.0.1 --port "$port" --api-key "$key" > "$log/hindsight_server.log" 2>&1 &
server=$!
for attempt in {1..120}; do
    kill -0 "$server"
    if curl --noproxy '*' -fsS --max-time 3 -H "Authorization: Bearer $key" "http://127.0.0.1:$port/v1/models" | grep -q qwen3.8-27b; then break; fi
    [[ "$attempt" != 120 ]]
    sleep 10
done
pairs="$log/opsd_data/pairs.jsonl"
mkdir -p "$(dirname "$pairs")"
generate_hints() (
    set -eo pipefail
    source "$base/miniconda3/bin/activate" aira-dojo || exit
    export PYTHONPATH="$repo/src:$repo/src/verl" NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
    export PRIMARY_KEY_QWEN3_8_27B="$key"
    python -m my_recipes.mle_opsd.build_dataset --input "$input" --output "$pairs" \
        --base-url "http://127.0.0.1:$port/v1" --model-id qwen3.8-27b --concurrency 32
)
if ! generate_hints > "$log/hindsight.log" 2>&1; then
    generate_hints > "$log/hindsight_retry.log" 2>&1
fi
generate_hints > "$log/hindsight_resume_check.log" 2>&1
grep -q 'extracting 0 hints' "$log/hindsight_resume_check.log"
stop_server

mark filter
train_file="$(dirname "$pairs")/train.jsonl"
container bash -lc 'cd /workspace/verl; python -m my_recipes.mle_opsd.filter_dataset --input "$1" --output "$2" --model-path "$3" --max-prompt-length 24566 --teacher-max-prompt-length 24566 --max-response-length 32768 --max-length 57334 --enable-thinking true --reasoning-effort medium' _ "$pairs" "$train_file" "$model" > "$log/filter.log" 2>&1
rows=$(wc -l < "$train_file")
batch=128
if (( rows < batch )); then batch=$((rows / (nproc * 2) * (nproc * 2))); fi
(( batch > 0 ))
opsd_steps=$((rows / batch))

mark opsd "train=$rows batch=$batch steps=$opsd_steps"
container bash -lc '
    ulimit -n 65536
    cd /workspace/verl
    export MODEL_PATH="$1" LORA_ADAPTER_PATH="$2" TRAIN_FILE="$3"
    export LOG_FILE="$4/opsd.log" CKPTS_DIR="$5/opsd" EXPERIMENT_NAME="OPSD-${5##*/}"
    export PYTHONPATH="$7" RAY_ACCEL_ENV_VAR_OVERRIDE_ON_ZERO=0 VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS=1800
    export TRAIN_BATCH_SIZE="$6" MICRO_BATCH_SIZE_PER_GPU=2 TOTAL_EPOCHS=1 SAVE_FREQ=5
    export TEACHER_MIX_COEF=0.01 MAX_PROMPT_LENGTH=24566 TEACHER_MAX_PROMPT_LENGTH=24566 MAX_RESPONSE_LENGTH=32768 MAX_TEACHER_LENGTH=57334
    bash my_scripts/train/mle_opsd/2xh200/run_qwen3_8_27b_opsd_fsdp_lora.sh \
        actor_rollout_ref.model.enable_activation_offload=False trainer.resume_mode=disable \
        actor_rollout_ref.actor.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
        actor_rollout_ref.ref.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
        actor_rollout_ref.rollout.max_num_batched_tokens=8192
' _ "$model" "$output/basic/lora_adapter" "$train_file" "$log" "$container_work" "$batch" "$workflow" > "$log/opsd_launcher.log" 2>&1

mark export_opsd
export_adapter opsd opsd "$opsd_steps" > "$log/export_opsd.log" 2>&1

mark package
container bash "$repo/src/mle_policy/scripts/export/prune_lora_adapter_for_vllm.sh" "$output/opsd/lora_adapter"
archive="$output/opsd/lora_adapter_vllm.tar.gz"
tar -czf "$archive.partial" -C "$output/opsd" lora_adapter_vllm
mkdir "$work/package-check"
tar -tzf "$archive.partial"
tar -xzf "$archive.partial" -C "$work/package-check"
check adapter "$container_work/package-check/lora_adapter_vllm"
mv "$archive.partial" "$archive"
stat -c '%s %n' "$archive"
sha256sum "$archive" | tee "$log/package.sha256"
mark complete

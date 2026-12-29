#!/usr/bin/env bash

wait_for_gpus() {
    local deadline=$((SECONDS + 1800)) remaining gpu_info rc attempt=0
    local -a selection=()
    if [[ -n ${SLURM_JOB_GPUS:-} ]]; then selection=(--id="$SLURM_JOB_GPUS"); fi

    while (( SECONDS < deadline )); do
        remaining=$((deadline - SECONDS))
        (( remaining > 0 )) || break
        attempt=$((attempt + 1))
        rc=0
        gpu_info=$(timeout "$((remaining < 30 ? remaining : 30))" nvidia-smi "${selection[@]}" \
            --query-gpu=name,uuid,memory.used,driver_version --format=csv,noheader,nounits) || rc=$?
        printf '%s GPU preflight attempt=%s exit=%s (name, UUID, MiB, driver)\n%s\n' \
            "$(date -Is)" "$attempt" "$rc" "$gpu_info"
        if (( rc == 0 )); then
            mapfile -t gpu_ids < <(awk -F ', ' -v gpu="$gpu_name" '$1 ~ gpu && $2 != "" && $3 ~ /^[0-9]+$/ && $3 < 100 && $4 ~ /^[0-9]+[.]/ {print $2}' <<< "$gpu_info")
            if (( ${#gpu_ids[@]} == nproc && $(wc -l <<< "$gpu_info") == nproc )); then
                driver=$(awk -F ', ' 'NR == 1 {print $4}' <<< "$gpu_info")
                return 0
            fi
        fi
        remaining=$((deadline - SECONDS))
        (( remaining > 0 )) || break
        sleep "$((remaining < 15 ? remaining : 15))"
    done
    echo "GPU preflight timed out after 1800s: expected $nproc $gpu_name GPUs below 100 MiB each" >&2
    return 2
}

preflight() {
    stage=preflight
    servers=()
    case ${MLE_MACHINE:-h200} in
        h200)
            [[ -n ${SLURM_JOB_ID:-} ]] || { echo 'Run on the allocated GPU node'; exit 2; }
            base=/auxstore/cse/d10/data/s1155173938
            conda_root=$base/miniconda3
            userbase=$repo/src/verl/verl_env/packages
            gpu_name=H200
            launcher_dir=2xh200
            ;;
        pro6000)
            base=/research/d2/gds/zzchen2
            conda_root=$base/anaconda
            userbase=$repo/src/verl/verl_env
            gpu_name='RTX PRO 6000'
            launcher_dir=pro6000
            ;;
        *) echo "Unknown MLE_MACHINE: $MLE_MACHINE" >&2; exit 2 ;;
    esac
    model=${MODEL_PATH:-}
    if [[ -z $model ]]; then
        model_cache="$base/transformerscache/hub/models--Qwen--Qwen3.8-27B"
        model="$model_cache/snapshots/$(cat "$model_cache/refs/main")"
    fi
    [[ -s "$model/config.json" ]] || { echo "MODEL_PATH must be a local model directory: $model" >&2; exit 2; }
    start=${START_STAGE:-prepare_data}
    nproc=${NPROC_PER_NODE:-2}
    [[ $nproc == 2 || $nproc == 4 ]]
    offload=True
    if (( nproc == 4 )); then offload=False; fi
    export NPROC_PER_NODE="$nproc" POLICY_OFFLOAD="$offload"
    mkdir -p "$log"
    trap 'result=$?; stop_server; printf "%s stage=%s exit=%s\n" "$(date -Is)" "$stage" "$result" >> "$log/status.md"' EXIT
    case "$start" in
        prepare_data)
            if [[ -n $adapter ]]; then
                [[ -s "$adapter/adapter_config.json" && -s "$adapter/adapter_model.safetensors" ]]
            fi
            [[ ! -e "$output/basic" && ! -e "$output/opsd" ]]
            ;;
        hindsight|opsd)
            [[ -s "$output/basic/lora_adapter/adapter_config.json" && ! -e "$output/opsd" ]]
            ;;
        *) echo "Unknown START_STAGE: $start" >&2; exit 2 ;;
    esac
    wait_for_gpus
    export SINGULARITYENV_CUDA_VISIBLE_DEVICES="$(IFS=,; echo "${gpu_ids[*]}")"
    compat=()
    if (( ${driver%%.*} < 580 )); then
        compat=(--env 'LD_LIBRARY_PATH=/usr/local/cuda/compat:$LD_LIBRARY_PATH')
    fi
    work=$(mktemp -d "$scratch/grpo-opsd.XXXXXX")
    container_work="/tmp/${work##*/}"
    printf 'scratch=%s container_work=%s\n' "$work" "$container_work" >> "$log/status.md"
}

mark() {
    stage=$1
    printf '%s %s\n' "$(date -Is)" "$*" >> "$log/status.md"
}

stop_server() {
    local pid
    for pid in "${servers[@]}"; do kill -TERM -- "-$pid" 2>/dev/null || true; done
    for pid in "${servers[@]}"; do wait "$pid" 2>/dev/null || true; done
    servers=()
}

container() {
    singularity exec --nv --cleanenv "${compat[@]}" \
        --env PYTHONUSERBASE="$userbase" \
        --env HF_HOME="$base/transformerscache",HF_DATASETS_CACHE="$base/transformerscache",TORCH_HOME="$base/torchhome" \
        --env TRITON_HOME="$base/triton_home",VLLM_CACHE_ROOT="$base/vllm_cache" \
        --env NPROC_PER_NODE="$nproc",POLICY_OFFLOAD="$offload",RAY_TMPDIR="$container_work" \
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
    container bash -c 'cd /workspace/verl; python -c '\''import runpy,torch; torch.cuda.init(); import peft; runpy.run_module("verl.model_merger",run_name="__main__")'\'' merge --backend fsdp --local_dir "$1" --target_dir "$2"' _ "$actor" "$target"
    check adapter "$target/lora_adapter"
    mkdir -p "$output"
    mkdir "$output/$name"
    cp -r "$work/export_$name/lora_adapter" "$output/$name/"
}

train_grpo() {
    local grpo_jsonl=$1 launcher=$2 batch=$3 counts train val max_prompt max_response grpo_steps
    shift 3
    container bash -c 'cd /workspace/verl; python my_recipes/mle_policy/src/dataset/build_grpo_parquet.py --input "$1" --output-dir "$2" --model-path "$3" --max-length 65536 --enable-thinking true --reasoning-effort medium' _ "$grpo_jsonl" "$log/parquet" "$model" > "$log/parquet.log" 2>&1
    check expand-train "$log/parquet" --min-rows "$GRPO_MIN_ROWS" | tee -a "$log/parquet.log" "$log/status.md"
    counts=$(check parquet "$log/parquet" "$@")
    read -r train val max_prompt max_response <<< "$counts"
    if (( train < batch )); then batch=$((train / (nproc * 2) * (nproc * 2))); fi
    (( batch > 0 ))
    grpo_steps=$((train / batch))

    mark grpo "train=$train val=$val batch=$batch steps=$grpo_steps max_prompt=$max_prompt max_response=$max_response"
    container bash -c '
        ulimit -n 65536
        cd /workspace/verl
        export MODEL_PATH="$1" LORA_ADAPTER_PATH="$2" VERL_DATA_DIR="$3/parquet"
        export LOG_FILE="$3/grpo.log" CKPTS_DIR="$4/grpo" EXPERIMENT_NAME="GRPO-${4##*/}"
        export TRAIN_BATCH_SIZE="$5" PPO_MINI_BATCH_SIZE="$5" MAX_PROMPT_LENGTH="$6" MAX_RESPONSE_LENGTH="$7"
        export MICRO_BATCH_SIZE_PER_GPU=2 TOTAL_EPOCHS=1 RESUME_MODE=disable
        export PYTHONPATH="$8" RAY_ACCEL_ENV_VAR_OVERRIDE_ON_ZERO=0
        if [[ ${10} == 0 ]]; then export TEST_FREQ=-1 VAL_FILE="$3/parquet/train.parquet"; fi
        bash "$9" \
            actor_rollout_ref.actor.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
            actor_rollout_ref.ref.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
            actor_rollout_ref.model.enable_activation_offload=False
    ' _ "$model" "$adapter" "$log" "$container_work" "$batch" "$max_prompt" "$max_response" "$workflow" "$launcher" "$val" > "$log/grpo_launcher.log" 2>&1
    mark export_basic
    export_adapter grpo basic "$grpo_steps" > "$log/export_basic.log" 2>&1
}

generate_hints() (
    set -eo pipefail
    source "$conda_root/bin/activate" aira-dojo || exit
    export PYTHONPATH="$repo/src:$repo/src/verl" NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
    export PRIMARY_KEY_QWEN3_8_27B="$key"
    python -m "$@" --output "$pairs" \
        --base-url "http://127.0.0.1:$port/v1" --model-id qwen3.8-27b --concurrency 32
)

start_hindsight_backend() {
    local devices=$1 tp=$2 backend_port=$3 sequences=$4 backend_log=$5
    SINGULARITYENV_CUDA_VISIBLE_DEVICES="$devices" setsid singularity exec --nv --cleanenv "${compat[@]}" \
        --env PYTHONUSERBASE="$userbase",HF_HOME="$base/transformerscache" \
        --env VLLM_WORKER_MULTIPROC_METHOD=spawn,HF_HUB_OFFLINE=1,PYTHONPATH="$workflow" \
        --env NCCL_P2P_DISABLE="${NCCL_P2P_DISABLE:-1}" \
        -B "$base:$base" "$base/singularity_images/verl_vllm.sif" \
        python -m vllm.entrypoints.openai.api_server --model "$model" --served-model-name qwen3.8-27b \
        --reasoning-parser qwen3 \
        --disable-custom-all-reduce --tensor-parallel-size "$tp" --max-model-len 131072 --max-num-seqs "$sequences" --gpu-memory-utilization 0.95 \
        --host 127.0.0.1 --port "$backend_port" --api-key "$key" > "$backend_log" 2>&1 &
    servers+=("$!")
}

wait_hindsight_service() {
    local url=$1 pid=$2 attempt
    for attempt in {1..120}; do
        kill -0 "$pid" || return 1
        if curl --noproxy '*' -fs --max-time 3 -H "Authorization: Bearer $key" "$url" >/dev/null; then return; fi
        sleep 10
    done
    echo "Timed out waiting for $url" >&2
    return 1
}

generate_hindsight() {
    local port=8000 key topology backend_port
    local -a ports=(8000) backends=()
    mark hindsight
    key=$(openssl rand -hex 24)
    if (( nproc == 2 )); then
        local first second
        IFS=, read -r first second <<< "${SLURM_JOB_GPUS:-0,1}"
        topology=$(nvidia-smi topo -m | awk -v row="GPU$first" -v col="GPU$second" 'NR==1 {for(i=1;i<=NF;i++) if ($i==col) idx=i+1} $1==row && idx {print $idx}')
        if [[ $topology != NV[0-9]* ]]; then
            port=7999
            ports=(8000 8001 7999)
        fi
    fi
    for backend_port in "${ports[@]}"; do
        if [[ -n $(ss -Hltn "( sport = :$backend_port )") ]]; then echo "Port $backend_port already in use"; exit 2; fi
    done
    if (( port == 7999 )); then
        printf 'Hindsight: two TP=1 replicas (GPU link=%s), router=%s\n' "$topology" "$port"
        start_hindsight_backend "${gpu_ids[0]}" 1 8000 16 "$log/hindsight_server_0.log"
        start_hindsight_backend "${gpu_ids[1]}" 1 8001 16 "$log/hindsight_server_1.log"
        backends=(http://127.0.0.1:8000 http://127.0.0.1:8001)
        wait_hindsight_service "${backends[0]}/v1/models" "${servers[0]}"
        wait_hindsight_service "${backends[1]}/v1/models" "${servers[1]}"
        PYTHONPATH="$repo/src" setsid "$conda_root/envs/aira-dojo/bin/python" -u \
            -m mle_policy.src.data.hindsight.router --backends "${backends[@]}" \
            --host 127.0.0.1 --port "$port" > "$log/hindsight_router.log" 2>&1 &
        servers+=("$!")
        wait_hindsight_service "http://127.0.0.1:$port/health" "${servers[2]}"
    else
        start_hindsight_backend "$SINGULARITYENV_CUDA_VISIBLE_DEVICES" "$nproc" "$port" 32 "$log/hindsight_server.log"
        wait_hindsight_service "http://127.0.0.1:$port/v1/models" "${servers[0]}"
    fi
    mkdir -p "$(dirname "$pairs")"
    generate_hints "$@" >> "$log/hindsight.log" 2>&1
    stop_server
}

filter_hindsight() {
    local train_file="$(dirname "$pairs")/train.jsonl"
    container bash -c 'cd /workspace/verl; export PYTHONPATH="$4"; python -m my_recipes.mle_opsd.filter_dataset --input "$1" --output "$2" --model-path "$3" --max-prompt-length 32768 --teacher-max-prompt-length 32768 --max-response-length 32768 --max-length 65536 --enable-thinking true --reasoning-effort medium' _ "$pairs" "$train_file" "$model" "$repo/src" > "$log/filter.log" 2>&1
}

train_opsd_and_package() {
    local launcher=$1 batch=$2 train_file rows opsd_steps archive
    train_file="$(dirname "$pairs")/train.jsonl"
    if [[ $start != opsd ]]; then
        mark filter
        filter_hindsight
    fi
    rows=$(wc -l < "$train_file")
    if (( rows < batch )); then batch=$((rows / (nproc * 2) * (nproc * 2))); fi
    (( batch > 0 ))
    opsd_steps=$((rows / batch))

    mark opsd "train=$rows batch=$batch steps=$opsd_steps"
    container bash -c '
        ulimit -n 65536
        cd /workspace/verl
        export MODEL_PATH="$1" LORA_ADAPTER_PATH="$2" TRAIN_FILE="$3"
        export LOG_FILE="$4/opsd.log" CKPTS_DIR="$5/opsd" EXPERIMENT_NAME="OPSD-${5##*/}"
        export PYTHONPATH="$7:$8" RAY_ACCEL_ENV_VAR_OVERRIDE_ON_ZERO=0 VLLM_EXECUTE_MODEL_TIMEOUT_SECONDS=1800
        export TRAIN_BATCH_SIZE="$6" MICRO_BATCH_SIZE_PER_GPU=2 TOTAL_EPOCHS=1 SAVE_FREQ=5
        export MAX_PROMPT_LENGTH=32768 TEACHER_MAX_PROMPT_LENGTH=32768 MAX_RESPONSE_LENGTH=32768 MAX_TEACHER_LENGTH=65536
        bash "$9" \
            actor_rollout_ref.model.enable_activation_offload=False trainer.resume_mode=disable \
            actor_rollout_ref.actor.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
            actor_rollout_ref.ref.fsdp_config.offload_policy="$POLICY_OFFLOAD" \
            actor_rollout_ref.rollout.max_num_batched_tokens=8192
    ' _ "$model" "$output/basic/lora_adapter" "$train_file" "$log" "$container_work" "$batch" "$workflow" "$repo/src" "$launcher" > "$log/opsd_launcher.log" 2>&1
    cp "$work/opsd/metrics.jsonl" "$log/opsd_metrics.jsonl"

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
}

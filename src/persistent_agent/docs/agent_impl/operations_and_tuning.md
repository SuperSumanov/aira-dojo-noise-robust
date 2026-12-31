# Persistent Workspace Agent 操作、调参指南与多路并行方案

所有生产运行统一以 [prod.json](../../configs/prod.json) 为基准配置（与 `src/persistent_agent/src/config.py` 默认值完全一致），启动命令只传任务路径、输出目录和日志路径；需要按集群规模或 vLLM 显存微调时，再通过 CLI 显式覆盖个别字段。

---

## 1. 统一生产配置与单路启动

### 1.1 标准启动（在已有 Slurm `salloc` 上）

```bash
JOB_ID=43593
srun --jobid="${JOB_ID}" --ntasks=1 --cpus-per-task=6 --gres=gpu:1 bash -c '
export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false
PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
  --config src/persistent_agent/configs/prod.json \
  --competition-id chaii-hindi-and-tamil-question-answering \
  --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
  --output-dir outputs/persistent_agent/chaii_run1 \
  --log-file outputs/persistent_agent/chaii_run1/persistent_agent_chaii_run1.log
'
```

### 1.2 跨机器 / 跨显卡断点续跑

指向同一个 `--output-dir` 并加上 `--resume` 即可（可换任意显卡型号，如 3090 / 4090 / H200）：

```bash
... \
  --config src/persistent_agent/configs/prod.json \
  --competition-id chaii-hindi-and-tamil-question-answering \
  --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
  --output-dir outputs/persistent_agent/chaii_run1 \
  --log-file outputs/persistent_agent/chaii_run1/persistent_agent_chaii_run1.log \
  --resume
```

- 续跑从 `<output_dir>/session_state.json` 恢复游标、对话上下文和累计计时，并复用已有 `work/`（代码、`.git` 历史、`.home/.cache` 缓存的模型权重全部保留）。
- 若检测到显卡/硬件变化，宿主自动在上下文末尾追加一行硬件变更提示。
- **批量续跑整个并发目录**（如 4 卡 `salloc` 下续跑 `run_0`–`run_3`），直接用 [resume_batch.py](../../utils/resume_batch.py)，自动读取每个 `run_*/config.json` 并错峰启动：

```bash
python src/persistent_agent/utils/resume_batch.py \
  outputs/persistent_agent/ai4code_p8_1231_1526 \
  --jobid 43980
```

---

## 2. 生产参数说明与按场景覆盖建议

下表默认值即 [prod.json](../../configs/prod.json) 中的统一生产参数：

| 参数（`prod.json` / CLI） | 生产默认值 | 含义与按需覆盖建议 |
| --- | --- | --- |
| `max_episodes` / `--max-episodes` | `200` | 单个 session 累计最多完成的**通过验收的 Episode 数**（仅当提交顺利运行、格式合法且只读 Analysis 判 `is_bug=false` 时才计为 1 个 episode；未通过的提交记为当前 episode 下的失败尝试 `attempt_id`，不消耗 episode 额度）。与 `session_timeout_s`（24h）先到者触发退出；若已达上限还想 `--resume`，需同时调大对应参数。 |
| `session_timeout_s` / `--session-timeout` | `86400` (24h) | 单个 session 累计总墙钟上限。 |
| `compact_trigger_tokens` / `--compact-trigger-tokens` | `120000` | 触发 Compact 的真实 `prompt_tokens` 阈值。若 vLLM 上限为 130K 或 24 路并发共享同一 vLLM，建议 CLI 覆盖为 `80000`–`96000` 以保住 prefix cache 命中率。 |
| `compact_context_limit_tokens` / `--compact-context-limit-tokens` | `160000` | Compact 轮次的上下文硬上限（`prompt + completion <= limit`）。必须低于 vLLM `--max-model-len` 至少 8K–10K（如 130K 服务覆盖为 `120000`）。 |
| `turn_max_tokens` / `--turn-max-tokens` | `16384` | 普通工具轮单次生成上限（含 `<think>`）。 |
| `compact_max_tokens` / `--compact-max-tokens` | `16384` | Compact 摘要单次生成上限（含 `<think>`）。 |
| `analysis_turn_max_tokens` | `16384` | 只读 Analysis Agent 单轮生成上限（含 `<think>`）；`agent_llm`/`analysis_llm` HTTP 超时均为 `3600s`（重试 5 次，退避 `30s/90s/180s/180s`）。 |
| `reasoning_effort` / `--reasoning-effort` | `medium` | 推理强度；配合 `preserve_thinking=true` 保留同 segment 内的 `<think>` 以命中 vLLM prefix cache。 |
| `cold_start_edit_timeout_s` / `--cold-start-edit-timeout` | `3600` (60m) | Episode 1 冷启动编辑窗总墙钟预算（含思考与 LLM 推理时间）。 |
| `episode_edit_timeout_s` / `--episode-edit-timeout` | `3600` (60m) | Episode 2+ 常规编辑窗总墙钟预算（含思考与 LLM 推理时间）。 |
| `default_bash_timeout_s` / `--default-bash-timeout` | `120` (2m) | 模型调用 `bash` 且未显式传 `timeout_s` 时的默认超时。 |
| `max_debug_bash_timeout_s` / `--max-debug-bash-timeout` | `600` (10m) | 编辑窗内单次 `bash` 超时硬上限。 |
| `train_timeout_s` / `--train-timeout` | `7200` (2h) | 宿主接管执行 `submit_and_evaluate` 完整训练的超时上限。 |
| `analysis_max_turns` / `--analysis-max-turns` | `4` | 只读底模 Analysis Agent 最大轮数（已内联 `solution.py` 和 `git diff`，单文件通常 1 轮审完）。 |
| `superimage_version` / `--superimage-version` | `2026-07-macos-v1` | 非 Blackwell 节点（3090/A100/H200）用默认值；Blackwell 节点覆盖为 `2026-10-blackwell-v1`。 |
| `enable_vision` / `--enable-vision` | `false` | 当前 vLLM 以 `image=0` 启动时保持 `false`；服务端开启图像输入后再传 `--enable-vision`。 |

---

## 3. 并行跑 4–8 个（或更多）Agent Session

`persistent_agent` 每路自动隔离端口（`_find_free_port()`）、工作区（`work/`）、模型缓存（`work/.home/.cache`）和日志，所有并行方案直接复用同一份 `prod.json`。

### 3.1 方案 A：单次多卡 Slurm `salloc` 内并行（4 卡 / 8 卡）

```bash
JOB_ID=43593
EXP="chaii_p8_$(date +%m%d_%H%M)"
NUM_RUNS=4   # 4 或 8，不超过该 allocation 的 GPU 总数

PIDS=()
cleanup() {
  trap - INT TERM
  ((${#PIDS[@]})) && kill -TERM "${PIDS[@]}" 2>/dev/null || true
  wait "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup INT TERM

for i in $(seq 0 $((NUM_RUNS - 1))); do
  srun --jobid="${JOB_ID}" --ntasks=1 --cpus-per-task=4 --gres=gpu:1 bash -c "
    export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false
    PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
      --config src/persistent_agent/configs/prod.json \
      --competition-id chaii-hindi-and-tamil-question-answering \
      --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
      --output-dir outputs/persistent_agent/${EXP}/run_${i} \
      --log-file outputs/persistent_agent/${EXP}/persistent_agent_${EXP}_run_${i}.log
  " &
  PIDS+=($!)
  sleep 30   # 错峰启动，避免所有 session 在 t=0 同时冷启动砸向 vLLM
done
wait "${PIDS[@]}"
trap - INT TERM
```

### 3.2 方案 B：提交 `sbatch` 数组作业（跨节点 4–24 路）

前提是 vLLM 服务监听跨节点可达的 IP:port：

```bash
#SBATCH --array=0-7
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=6
#SBATCH --time=24:00:00
#SBATCH --output=logs/slurm_pa_%A_%a.out

sleep $((SLURM_ARRAY_TASK_ID * 30))   # 错峰启动
export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false
PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
  --config src/persistent_agent/configs/prod.json \
  --competition-id chaii-hindi-and-tamil-question-answering \
  --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
  --output-dir "outputs/persistent_agent/chaii_arr_${SLURM_ARRAY_JOB_ID}/run_${SLURM_ARRAY_TASK_ID}" \
  --log-file "outputs/persistent_agent/chaii_arr_${SLURM_ARRAY_JOB_ID}/persistent_agent_arr_${SLURM_ARRAY_JOB_ID}_${SLURM_ARRAY_TASK_ID}.log" \
  --base-url "http://<vllm_host>:8000/v1" \
  --analysis-base-url "http://<vllm_host>:8000/v1"
```

### 3.3 方案 C：无 Slurm 的多卡裸机（有 Singularity）

```bash
EXP="chaii_local_$(date +%m%d_%H%M)"
PIDS=()
cleanup() {
  trap - INT TERM
  ((${#PIDS[@]})) && kill -TERM "${PIDS[@]}" 2>/dev/null || true
  wait "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup INT TERM

for gpu in 0 1 2 3; do
  CUDA_VISIBLE_DEVICES=${gpu} OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false \
  PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
    --config src/persistent_agent/configs/prod.json \
    --competition-id chaii-hindi-and-tamil-question-answering \
    --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
    --output-dir "outputs/persistent_agent/${EXP}/run_${gpu}" \
    --log-file "outputs/persistent_agent/${EXP}/persistent_agent_${EXP}_run_${gpu}.log" \
    > /dev/null 2>&1 &
  PIDS+=($!)
  sleep 30
done
wait "${PIDS[@]}"
trap - INT TERM
```

### 3.4 多路并行注意事项

1. **vLLM KV Cache 与并发**：建议开启 `--enable-prefix-caching` 和 `fp8` KV cache。若 24 路共享一个 10×160K 容量的 vLLM 服务，盯住 vLLM 日志里的 `GPU KV cache usage`（长期 >85%）、`Prefix cache hit rate`（跌到 <40%）和 `Preemptions`（持续 >0），出现抖动时把 `--compact-trigger-tokens` 覆盖到 `80000–96000`。
2. **CPU 线程隔离**：每路设置 `OMP_NUM_THREADS=4`、`MKL_NUM_THREADS=4`、`TOKENIZERS_PARALLELISM=false`，避免多路 PyTorch DataLoader 互相抢占 CPU。
3. **磁盘配额**：每路独立在 `work/.home/.cache/huggingface` 缓存模型权重（约 2–6GB/路），按并发路数预留磁盘空间。

---

## 4. 实时监控与排障

### 4.1 一键汇总所有并行 Session 进度

```bash
python3 - << 'EOF'
import json
from pathlib import Path

root = Path("outputs/persistent_agent")
for run_dir in sorted(root.glob("**/session_state.json")):
    d = run_dir.parent
    s = json.loads(run_dir.read_text())
    eps = [json.loads(l) for l in (d / "episodes.jsonl").read_text().splitlines()] if (d / "episodes.jsonl").exists() else []
    passed = [e for e in eps if e.get("passed")]
    best_test = max((e["test_score"] for e in eps if e.get("test_score") is not None), default=None)
    best_pass = max((e["test_score"] for e in passed if e.get("test_score") is not None), default=None)
    print(
        f"{str(d.relative_to(root)):35s} | ep={s['episode_id']:2d} seg={s['segment_id']} "
        f"cmp={s['compactions']} tok={s['last_prompt_tokens']:6d} | "
        f"eps={len(eps):2d} pass={len(passed):2d} | best_test={best_test} best_pass={best_pass}"
    )
EOF
```

### 4.2 常见问题速查

- **vLLM 报 400 `At most 0 image(s)`**：服务端禁用了图像输入，确认未传 `--enable-vision`（`prod.json` 默认 `false`）。
- **vLLM 报 400 `"auto" tool choice requires --enable-auto-tool-choice`**：确认 `prod.json` 中 `tool_mode` 为 `"qwen_xml"`。
- **本地请求返回 Squid 代理 HTML 错误页**：`127.0.0.1`/`localhost` 已自动绕过代理；若访问跨节点内网 IP，请把该 IP 加入 `no_proxy`。
- **Slurm 取消作业后短时间内 `step creation temporarily disabled`**：等待几十秒待 Slurm 回收 step 后自动恢复。
- **查看某轮实际执行的精确源码**：`git -C <output_dir>/work show episode-003:solution.py` 或 `git -C <output_dir>/work diff episode-002 episode-003`。

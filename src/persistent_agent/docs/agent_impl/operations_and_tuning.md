# Persistent Workspace Agent 操作、调参指南与多路并行方案

本文整理日常运行命令、超参数调优经验、监控排障方法，以及在 Slurm 集群或裸机上并行跑 **4–8 个 Agent Session** 的实操方案。

---

## 1. 单路启动与续跑

### 1.1 在已有 Slurm `salloc` 上启动（推荐）

```bash
srun --jobid=43593 --ntasks=1 --cpus-per-task=6 --gres=gpu:1 bash -c '
PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
  --competition-id chaii-hindi-and-tamil-question-answering \
  --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
  --output-dir outputs/persistent_agent/chaii_run1 \
  --log-file logs/persistent_agent_chaii_run1.log \
  --superimage-version 2026-07-macos-v1 \
  --reasoning-effort medium \
  --compact-trigger-tokens 120000 \
  --compact-context-limit-tokens 160000 \
  --cold-start-edit-timeout 1800 \
  --episode-edit-timeout 1200 \
  --max-debug-bash-timeout 600 \
  --train-timeout 7200 \
  --analysis-max-turns 4 \
  --max-episodes 20
'
```

### 1.2 跨机器 / 跨显卡续跑

只需指向同一个 `--output-dir` 并加上 `--resume`（可顺手调大 `--max-episodes` 或换新节点/新显卡型号）：

```bash
... --output-dir outputs/persistent_agent/chaii_run1 --max-episodes 30 --resume
```

- 续跑会自动加载 `session_state.json` 和已有 `work/`（代码、`.git` 历史、`.home/.cache` 缓存的预训练权重全部保留）。
- 若换了显卡型号（如 3090 → 4090 / H200），宿主会自动在对话末尾注入一行新硬件提示。

### 1.3 使用 JSON 配置文件启动

所有参数都支持先写进 JSON（格式见任意已运行目录的 `config.json`），再用 `--config my_run.json` 启动，CLI 参数会覆盖 JSON 中的同名字段。

---

## 2. 超参数说明与调参经验

| 参数（CLI / `SessionConfig`） | 默认值 | 含义与实测调参经验 |
| --- | --- | --- |
| `--compact-trigger-tokens` | `120000` | 触发 Compact 的真实 `prompt_tokens` 阈值。**共享 130K vLLM 时建议压到 `60000–80000`**；独占 160K vLLM 时用默认 `120000`；多路并行（4–8 路）共享同一 vLLM 时建议 `48000–64000` 以减轻 KV cache 换出抖动。 |
| `--compact-context-limit-tokens` | `160000` | Compact 硬上限（`prompt + completion <= limit`）。必须严格小于 vLLM 启动时的 `--max-model-len`（留至少 8K–10K 余量，如 130K 服务设 `120000`）。 |
| `--turn-max-tokens` | `8192` | 普通工具轮单次生成上限（含 `<think>`）。不建议设太大（>12K），否则单轮过度思考会拖慢迭代并迅速顶爆上下文。 |
| `--compact-max-tokens` | `8192` | Compact 摘要生成上限（含思考），通常实际可见摘要在 1K–2K tokens，压缩后新 segment 约 5K–6K tokens。 |
| `--reasoning-effort` | `medium` | 推理强度。`chaii` 实测 `medium` + `preserve_thinking=True` 命中 prefix cache 后，连续工具轮响应可低至 `4–5s`；若做复杂架构改动可试 `high`，但注意控制单轮耗时。 |
| `--cold-start-edit-timeout` | `1800` | Episode 1 冷启动有效编辑预算（秒，**已扣除 vLLM 等待时间**）。30 分钟足够探索数据、搭建模块化代码并做 1-batch 冒烟测试。 |
| `--episode-edit-timeout` | `1200` | Episode 2+ 常规有效编辑预算（秒，已扣除 vLLM 等待时间）。20 分钟适合修改代码、跑小规模验证并主动提交。 |
| `--edit-wall-timeout` | `3600` | 单次编辑窗墙钟兜底上限（含 vLLM 排队）。共享 vLLM 极度拥堵时可放宽到 `5400`。 |
| `--max-debug-bash-timeout` | `600` | 编辑窗单次 `bash` 超时硬上限（10 分钟）。足以应付偶发的前台大文件检查/下载，同时阻止 Agent 在编辑窗里偷跑 1 小时完整训练。 |
| `--train-timeout` | `7200` | 宿主接管执行 `submit_and_evaluate` 的训练上限（2 小时）。`chaii` 等多折 Transformer 任务通常 30–70 分钟跑完，2 小时足够大模型 5-fold 训练。 |
| `--analysis-max-turns` | `4` | 只读底模 Analysis Agent 最大轮数。内联 `solution.py` 和 `git diff` 后，单文件通常 1 轮（~20s）即可审完；多文件项目设 `4–6` 轮足够。 |
| `--superimage-version` | `2026-07-macos-v1` | 3090/A100/H200 等非 Blackwell 节点用 `2026-07-macos-v1`；Blackwell 节点切 `2026-10-blackwell-v1`。 |
| `--enable-vision` / `--no-vision` | 默认关闭 | vLLM 若以 `image=0` 启动必须保持关闭；开启多模态图像输入后再加 `--enable-vision` 激活 `read_image`。 |

---

## 3. 并行跑 4–8 个 Agent Session 的实操方案

`persistent_agent` 在设计上已经把每路运行的所有共享冲突点隔离开：
- **端口自动隔离**：每个 `SingularityExecutor` 调用 `_find_free_port()` 拿空闲临时端口，同机跑 8 个容器不会撞端口。
- **工作区与缓存隔离**：只要每路传不同的 `--output-dir` 和 `--log-file`，各自的 `work/`、`.git`、`.home/.cache`、`session_state.json`、`episodes.jsonl` 完全独立。
- **GPU 隔离**：每路独立绑定 1 张 GPU（通过 Slurm `--gres=gpu:1` 或 `CUDA_VISIBLE_DEVICES`）。

### 3.1 方案 A：单次多卡 Slurm `salloc` 内并行（4 卡或 8 卡，最省事）

假设已申请到一个 4 卡或 8 卡 allocation（例如 `JOB_ID=43593`，或在多卡节点上 `salloc -N 1 --gres=gpu:8 --cpus-per-task=48 -t 24:00:00`）：

```bash
JOB_ID=43593
EXP="chaii_p8_$(date +%m%d_%H%M)"
NUM_RUNS=4   # 4 或 8，不超过该 allocation 的总 GPU 数

for i in $(seq 0 $((NUM_RUNS - 1))); do
  srun --jobid="${JOB_ID}" --ntasks=1 --cpus-per-task=4 --gres=gpu:1 --exclusive bash -c "
    export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false
    PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
      --competition-id chaii-hindi-and-tamil-question-answering \
      --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
      --output-dir outputs/persistent_agent/${EXP}/run_${i} \
      --log-file logs/persistent_agent_${EXP}_run_${i}.log \
      --superimage-version 2026-07-macos-v1 \
      --reasoning-effort medium \
      --compact-trigger-tokens 64000 \
      --compact-context-limit-tokens 120000 \
      --train-timeout 7200 \
      --max-episodes 20
  " &
done
wait
```

> 说明：老版本 Slurm 若不支持 `--exclusive` 在单节点多 step 共享，去掉 `--exclusive` 即可，Slurm 的 `--gres=gpu:1` 会自动给每个 step 分配不同的 `CUDA_VISIBLE_DEVICES`。

### 3.2 方案 B：提交 4–8 个独立 `sbatch` 作业（跨节点自动调度）

当单台机器凑不齐 8 张卡，或者希望每路独立排队/重跑时，直接用 `sbatch` 数组作业（前提是 vLLM 地址是跨节点可达的 IP:port，而不是仅绑定单机 `127.0.0.1`）：

```bash
#SBATCH --array=0-7
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=6
#SBATCH --time=24:00:00
#SBATCH --output=logs/slurm_pa_%A_%a.out

export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false
PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
  --competition-id chaii-hindi-and-tamil-question-answering \
  --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
  --output-dir "outputs/persistent_agent/chaii_arr_${SLURM_ARRAY_JOB_ID}/run_${SLURM_ARRAY_TASK_ID}" \
  --log-file "logs/persistent_agent_arr_${SLURM_ARRAY_JOB_ID}_${SLURM_ARRAY_TASK_ID}.log" \
  --base-url "http://<vllm_host>:8000/v1" \
  --analysis-base-url "http://<vllm_host>:8000/v1"
```

### 3.3 方案 C：无 Slurm 的多卡裸机（有 Singularity）

直接在宿主机按卡号起后台进程即可：

```bash
EXP="chaii_local_$(date +%m%d_%H%M)"
for gpu in 0 1 2 3; do
  CUDA_VISIBLE_DEVICES=${gpu} OMP_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false \
  PYTHONPATH=src /research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python -m persistent_agent.src.run_session \
    --competition-id chaii-hindi-and-tamil-question-answering \
    --warmup-dir data/mlebench_warmup/chaii-hindi-and-tamil-question-answering/v1 \
    --output-dir "outputs/persistent_agent/${EXP}/run_${gpu}" \
    --log-file "logs/persistent_agent_${EXP}_run_${gpu}.log" \
    > /dev/null 2>&1 &
done
```

### 3.4 4–8 路并行的 4 个注意事项

1. **vLLM 并发与 KV Cache**：8 路并行时可能同时有 8 个长上下文请求命中 vLLM，建议 vLLM 开启 `--enable-prefix-caching`、使用 `fp8` KV cache、`--max-num-seqs >= 16`；若单卡/双卡 vLLM 显存紧张，把 `--compact-trigger-tokens` 降到 `48000–64000`，避免 KV cache 反复抢占换出。
2. **CPU 线程隔离**：务必给每路设 `OMP_NUM_THREADS=4`、`MKL_NUM_THREADS=4`、`TOKENIZERS_PARALLELISM=false`，避免 8 个 PyTorch DataLoader 抢光宿主机 CPU 拖慢数据加载。
3. **磁盘配额**：每路独立在 `work/.home/.cache/huggingface` 缓存下载的模型权重（单路约 2–6GB），8 路并行需预留 ~40–50GB 磁盘空间。
4. **独立任务混跑**：也可以 8 张卡分别跑 4 个不同 MLEBench 任务 × 2 个种子，只要按 `run_<i>` 替换 `--competition-id` 和 `--warmup-dir` 即可。

---

## 4. 实时监控与排障命令

### 4.1 一键汇总多路并行进度与最佳分数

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

- **vLLM 报 400 `At most 0 image(s)`**：当前 vLLM 以纯文本模式启动，去掉 `--enable-vision` 即可（默认已关闭）。
- **vLLM 报 400 `"auto" tool choice requires --enable-auto-tool-choice`**：确认 `LLMConfig.tool_mode` 为 `"qwen_xml"`（默认），不要切到 `"native"` 除非 vLLM 启动时加了 parser 参数。
- **本地请求返回 Squid 代理 HTML 错误页**：`client.py` 和 `llm_client.py` 已对 `127.0.0.1`/`localhost` 自动绕过代理；若用内网 IP 访问跨节点 vLLM，请把该 IP 加入 `no_proxy`。
- **Slurm 取消任务后短时间内 `step creation temporarily disabled`**：等待几十秒让 Slurm 回收已取消 step 即可自动恢复。
- **查看某轮实际执行的精确源码**：直接执行 `git -C <output_dir>/work show episode-003:solution.py` 或 `git -C <output_dir>/work diff episode-002 episode-003`。

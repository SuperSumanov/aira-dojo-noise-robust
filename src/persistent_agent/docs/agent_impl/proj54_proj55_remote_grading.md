# proj54 / proj55 本地运行与外部 Grading 服务

本文说明如何在 **proj55 本地 conda** 上运行 persistent MLE Agent，同时由 **proj54**
提供外部 grading 服务；并记录实现细节、patch 安装、数据清理、运行命令和冒烟验收。

---

## 1. 目标与拓扑

proj54 和 proj55 是两台独立的裸机节点，仓库与数据盘不共享：

| 节点 | 运行时 | GPU | 角色 |
| --- | --- | --- | --- |
| proj54 | 裸机 + Singularity（无 Slurm） | 2×3090（vLLM）+ 2×2080 Ti | 持有 private/warmup 答案，运行可信 grader service；vLLM 服务端 |
| proj55 | 无可用 GPU Docker/Singularity，直接调用本地 conda Python | 4×2080 Ti | 运行 Agent session、代码、训练和只写 public 数据；不保留 private 测试集 |

Agent 执行与评分完全分离：

```text
             proj55                                         proj54
┌──────────────────────────────────┐        ┌──────────────────────────────────┐
│ persistent_agent session         │        │ grader_server.py (trusted)       │
│  - Agent/Analysis LLM client     │        │  - HostGrader / WarmupGrader     │
│  - LocalCondaExecutor            │        │  - private/warmup answers        │
│  - workspace/ + public data      │        │  - audit log                     │
│  - RemoteGrader client           │        │                                  │
└───────────────┬──────────────────┘        └──────────────▲───────────────────┘
                │                                          │
                │ POST /v1/grade (token, streaming CSV)    │
                └──────────────────────────────────────────┘
                │
                │ vLLM localhost:8000（已转发）
                ▼
        qwen3.8-27b serving
```

核心原则：

1. **执行留在 proj55**：Agent 读写代码、跑 `bash`、调试、完整训练均在 proj55 的 session
   workspace 中发生。
2. **评分只在 proj54**：每次 episode 结束后，proj55 只上传 `submission.csv`（或空 body），
   proj54 用本地 private/warmup 数据评分并返回报告。proj55 永远拿不到测试答案。
3. **无容器节点靠 Prompt 约束资源争抢**：proj55 的本地 mode 无法提供 cgroup/namespace
   隔离，系统 prompt 会明确要求：不修改 `CUDA_VISIBLE_DEVICES`、不杀无关进程、不重置 GPU、
   不安装依赖、限制线程/DataLoader、不得写 `data/`。这不是安全沙箱，不能运行不可信代码。
4. **public 数据保留、private 数据删除**：proj55 仍保留 `prepared/public/` 或 warmup 的
   `public/`（其中 `test.csv` 是无标签输入，Agent 必须用它生成提交）；只删除 `private/`
   和 `private.tar`。

---

## 2. 代码实现

### 2.1 配置与 CLI

[`SessionConfig`](../../src/config.py) 新增：

- 执行后端：
  - `runtime_backend`: `"singularity"`（默认）或 `"local_conda"`
  - `local_python`: proj55 的 conda Python 可执行文件
  - `local_env`: 本地运行附加环境变量（例如离线开关）
  - `public_data_dir`: 可选，显式指定 Agent 工作区 `data/` 指向的 public 数据目录
- Grading 后端：
  - `grader_backend`: `"local"`（默认）或 `"remote"`
  - `grader_url`: 外部 grader 服务 base URL
  - `grader_api_key`: 服务鉴权 token，默认读取 `PERSISTENT_AGENT_GRADER_KEY`
  - `grader_timeout_s`
  - `grader_max_submission_bytes`

[`run_session.py`](../../src/run_session.py) 增加对应 CLI：

```text
--runtime-backend {singularity,local_conda}
--local-python /path/to/conda/bin/python
--public-data-dir /path/to/public
--grader-backend {local,remote}
--grader-url http://HOST:PORT
--grader-api-key TOKEN
--grader-timeout 900
--max-turns-per-episode N
--default-entry-command "..."
--default-entry-file ...
--default-submission-path ...
```

`grader_backend=remote` 时不会构造 `HostGrader`，也不会读取本机 `private/`。
`public_data_dir` 的解析顺序为：

1. `--public-data-dir`
2. `<warmup_dir>/public`
3. `<mlebench_data_dir>/<competition_id>/prepared/public`

### 2.2 proj55 本地 conda 执行器

[`LocalCondaExecutor`](../../src/executor/singularity.py) 继承本地 daemon 生命周期：

- 直接用指定 conda Python 启动 `executor/daemon.py`，不经过 Singularity/Docker。
- 将 `PATH` 的头部设为 `local_python` 所在目录，Agent 的 `python` 命令因此指向指定 conda 环境。
- 设置独立的 `HOME=<work>/.home`、`PYTHONUSERBASE=<work>/.local`、HF/Torch/Matplotlib 缓存目录，
  保持不同 session 的缓存隔离。
- 创建 `<work>/data -> <public_data_dir>` 符号链接；session 的 `.gitignore` 会忽略 `data`。
- 显式保留 launcher 传入的 `CUDA_VISIBLE_DEVICES`、`CUDA_DEVICE_ORDER`；若 `local_env`
  试图覆盖，启动直接报错。
- 移除父进程的 `PYTHONHOME`/`PYTHONPATH`，避免宿主仓库路径污染 Agent 运行环境。

[`daemon.py`](../../src/executor/daemon.py) 的路径策略同步支持外置只读 public 目录：

- `read_file`、`list_files`、`grep_files` 可以从 `data/` 解析到 external `public_data_dir`，
  返回路径仍显示为 `data/...`。
- `write_file`、`edit_file` 和任何指向 `data/` 的写入都会被拒绝。
- 该保护覆盖 daemon 文件工具；Agent 的任意 `bash` 仍无 OS 级写保护，因此需要 system prompt
  明确约束 agent 不得修改 `data/`。

### 2.3 外部 Grading 服务与客户端

服务端：[`grader_server.py`](../../src/grader_server.py)

- 在 proj54 上一次性加载 `HostGrader`（含 warmup manifest/private answers 验证）。
- 使用 `ThreadingHTTPServer` 监听 HTTP，所有接口校验 `X-Auth-Token`。
- `/health`：返回服务存活与 competition id。
- `/v1/metadata`：返回公开元数据（competition id、metric、`lower_is_better`、
  `task_description`、是否 warmup）。不返回答案。
- `/v1/grade`：接收 `application/octet-stream` 原始 CSV 流，避免 base64 内存膨胀；
  元数据通过请求头传递：

  ```text
  X-Auth-Token
  X-Persistent-Competition-Id
  X-Persistent-Exec-Ok: true|false
  X-Persistent-Submission-Name: submission.csv
  X-Persistent-Episode-Id: 1
  ```

- 服务端将上传内容写入临时目录，调用 `HostGrader.grade()`，返回完整 `GradeResult`
  （含 `report`、`warmup_feedback`、warmup/test 分数），临时提交随后自动删除。
- 可选 `--audit-log` 记录每次请求的时间、来源、字节数、SHA-256、valid 和分数；不记录答案。
- `GraderService` 用锁串行执行底层 grader，允许多个 proj55 session 共享同一服务。

客户端：[`remote_grader.py`](../../src/remote_grader.py)

- 启动时调用 `/v1/metadata`，校验 competition id，并取得 `task_description` 与
  `lower_is_better`。
- 评分时用 `http.client` 直接流式上传本地 `submission.csv`，不走 HTTP proxy。
- 在 proj55 的 `episodes/ep_XXX/` 下写回 `grading_report.json` / `warmup_report.json`，
  对外行为与本地 `HostGrader` 一致。

### 2.4 Prompt 约束与节点 Patch

persistent agent 的 system prompt 已内置以下约束：

- 不得改写 `CUDA_VISIBLE_DEVICES`，只能使用 runtime 已暴露的 GPU。
- 常见 ML/数据/CV/NLP 包已预装；先尝试 import；禁止通过 `pip` / `conda` / `apt` /
  `subprocess` / `pip --target` 安装、下载或 vendor 依赖。
- `local_conda` 额外注入本地共享机器的资源纪律：不修改 `data/`、不杀无关进程、不 reset GPU、
  控制 CPU/DataLoader 并发。

三个 patch 也已扩展到 persistent agent：

| Patch | 适用节点 | persistent agent 扩展 |
| --- | --- | --- |
| `singularity_nvidia_opencl_runtime.patch` | proj54 | 给 `SingularityExecutor` 自动发现并绑定 NVIDIA OpenCL ICD 与 `libnvidia-nvvm.so.4`，并新增对应测试 |
| `preserve_cuda_visible_devices_in_code_prompts.patch` | proj54、proj55 | 将 GPU 可见性约束也加入 persistent agent 的只读 Analysis prompt，并新增 prompt guard 测试 |
| `forbid_agent_package_installation.patch` | proj55 | 将包可用性/禁止安装规则也加入 persistent agent Analysis prompt，并新增 prompt guard 测试 |

注意：Analysis prompt 的扩展由 patch 引入；主 Agent prompt 的约束已直接内置，因此即使暂时
未应用 patch，Agent 侧约束仍然生效。

---

## 3. 前置准备

以下命令都从各自节点的仓库根目录执行：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
source /home/zjchen/miniconda3/etc/profile.d/conda.sh
conda activate aira-dojo
```

### 3.1 确认 proj54 持有权威评分数据

proj54 必须有目标任务完整的：

- `data/mlebench/<task>/prepared/private/`
- `data/mlebench/<task>/prepared/private.tar`（若数据集准备流程生成）
- `data/mlebench_warmup/<task>/<version>/private/`（使用 warmup 时）
- 以及对应的 `public/` 与 `leaderboard`

可用下面的命令检查（以 `chaii` 为例）：

```bash
TASK=chaii-hindi-and-tamil-question-answering
ls data/mlebench/$TASK/prepared/private
ls data/mlebench_warmup/$TASK/v1/private
```

### 3.2 安装节点 Patch

> patch 依赖当前仓库里的 persistent agent 代码，先把两端仓库更新到本次实现所在版本。

proj54：

```bash
git apply --check src/mle_critic/patches/singularity_nvidia_opencl_runtime.patch
git apply src/mle_critic/patches/singularity_nvidia_opencl_runtime.patch
git apply --check src/mle_critic/patches/preserve_cuda_visible_devices_in_code_prompts.patch
git apply src/mle_critic/patches/preserve_cuda_visible_devices_in_code_prompts.patch
```

proj55：

```bash
git apply --check src/mle_critic/patches/preserve_cuda_visible_devices_in_code_prompts.patch
git apply src/mle_critic/patches/preserve_cuda_visible_devices_in_code_prompts.patch
git apply --check src/mle_critic/patches/forbid_agent_package_installation.patch
git apply src/mle_critic/patches/forbid_agent_package_installation.patch
```

需要撤回时使用 `git apply -R <patch>`。可以用以下命令确认相关约束生效：

```bash
PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python -m pytest -q \
  src/persistent_agent/tests
```

### 3.3 确认 vLLM 与 `.env`

两端 `.env` 中的 `HOST_QWEN3_8_27B` 都应指向本机转发地址 `http://127.0.0.1:8000/v1`，
`PRIMARY_KEY_QWEN3_8_27B` 使用服务端要求的 key。不要在终端或日志中打印 key：

```bash
set -a
source .env
set +a
curl --noproxy '*' -sS \
  -H "Authorization: Bearer ${PRIMARY_KEY_QWEN3_8_27B}" \
  "${HOST_QWEN3_8_27B}/models"
```

期望看到 `qwen3.8-27b`。如果 proj55 的 `HOST_QWEN3_8_27B` 写作 proj54 的 LAN 地址，需把它加入
`NO_PROXY`/`no_proxy`；当前推荐的 localhost 转发方式无需额外配置。

### 3.4 配置 grader service token

在 proj54 和 proj55 的 `.env` 中设置**相同的随机值**（不要提交到 git）：

```bash
openssl rand -hex 24   # 生成一次，分别写入两端 .env 的 PERSISTENT_AGENT_GRADER_KEY
```

也可只在启动命令所在 shell 中 export，不写入 `.env`：

```bash
export PERSISTENT_AGENT_GRADER_KEY='<same-secret-on-both-nodes>'
```

---

## 4. 清理 proj55 上的 private 测试集

proj55 只保留 `public/`；`public/test.csv` 是**无标签测试输入**，必须保留。
需要删除的是完整数据与 warmup 数据下的 `private/` 和 `private.tar`。

最稳妥的做法是先在 proj54 留一份恢复备份，再清空 proj55 的所有 private 路径。备份要放在
proj54 的 `tmp/` 等非评分目录，不要混入 `data/mlebench`：

```bash
# 在 proj54 执行：把 proj55 的 private/private.tar 流式备份到本机
mkdir -p tmp/proj55_private_backup_$(date +%Y%m%d)
ssh proj55 'cd /data/home/zjchen/aira-dojo-noise-robust && \
  find data/mlebench data/mlebench_warmup -maxdepth 4 \
    \( -type d -name private -o -type f -name private.tar \) -print0 | \
  tar --null -T - -cf -' | \
  tar -xf - -C "tmp/proj55_private_backup_$(date +%Y%m%d)"
```

随后在 proj55 删除全部 `private/` 和 `private.tar`：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
ROOT="$PWD"
mapfile -d '' TARGETS < <(
  find "$ROOT/data/mlebench" "$ROOT/data/mlebench_warmup" -maxdepth 4 \
    \( -type d -name private -o -type f -name private.tar \) -print0
)
for p in "${TARGETS[@]}"; do
  case "$p" in
    "$ROOT/data/mlebench/"*|"$ROOT/data/mlebench_warmup/"*) ;;
    *) echo "refusing unexpected path: $p" >&2; exit 1 ;;
  esac
done
rm -rf -- "${TARGETS[@]}"
```

如果只需要清理 persistent Agent 当前使用的三个 warmup 任务，也可以精确执行：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
for TASK in \
  chaii-hindi-and-tamil-question-answering \
  dog-breed-identification \
  tgs-salt-identification-challenge
do
  rm -rf "data/mlebench/${TASK}/prepared/private"
  rm -f  "data/mlebench/${TASK}/prepared/private.tar"
  rm -rf "data/mlebench_warmup/${TASK}/v1/private"
done
```

清理后验证：

```bash
find data/mlebench data/mlebench_warmup -maxdepth 4 \
  \( -name private -o -name private.tar \) -print
```

本次实际执行的是全量清理：proj55 的 16 个 `private/` / `private.tar` 均已删除，
备份保存在 proj54 的 `tmp/proj55_private_backup_20261227/`。全量清理后验证命令应无输出，
同时 `public/test.csv`、`public/train.csv`、`sample_submission.csv` 和 `description.md`
仍存在。若后续要在 proj54 评分某个新任务，需先把该任务的 private 数据恢复到 proj54 对应
的 `prepared/` 或 warmup 目录，再启动 grader service。

---

## 5. 启动 proj54 Grading 服务

### 5.1 开发 / 受信任 LAN 直连

在 proj54 启动一个针对当前任务的服务进程：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
source /home/zjchen/miniconda3/etc/profile.d/conda.sh
conda activate aira-dojo
set -a
source .env
set +a

TASK=dog-breed-identification
PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  -m persistent_agent.src.grader_server \
  --host 0.0.0.0 \
  --port 8765 \
  --competition-id "$TASK" \
  --mlebench-data-dir "$PWD/data/mlebench" \
  --warmup-dir "$PWD/data/mlebench_warmup/${TASK}/v1" \
  --audit-log "logs/persistent_agent_grader_${TASK}.jsonl"
```

在 proj55 上检查（`RemoteGrader` 会在客户端代码里绕过 proxy；手工 curl 时显式 `--noproxy '*'`）：

```bash
curl --noproxy '*' -sS \
  -H "X-Auth-Token: ${PERSISTENT_AGENT_GRADER_KEY}" \
  http://192.168.50.54:8765/health
```

### 5.2 仅回环监听 + SSH tunnel（更保守）

proj54 将 `--host` 改为 `127.0.0.1`，然后在 proj55 建立本地转发：

```bash
ssh -NT \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -L 127.0.0.1:8765:127.0.0.1:8765 \
  proj54
```

随后 proj55 使用 `--grader-url http://127.0.0.1:8765`。这种方式不需要 proj54 监听 LAN，
且与当前 vLLM 的 forwarding 运维方式一致。

一个 grader 服务进程只绑定一个 competition。需要并行运行多个任务时，为每个任务启动不同端口
（例如 8765、8766）或在多个工作目录分别启动；同一任务的多路 session 可共享一个服务。

---

## 6. 生产配置启动 Session

所有运行统一使用 [prod.json](../../configs/prod.json) 作为基准生产参数（默认值见
[operations_and_tuning.md](operations_and_tuning.md)）。`prod.json` 已设置：

- `compact_trigger_tokens=120000`、`compact_context_limit_tokens=160000`
- `reasoning_effort=medium`、`cold_start_edit_timeout_s=1800`、`episode_edit_timeout_s=1200`
- `max_debug_bash_timeout_s=600`、`train_timeout_s=7200`、`analysis_max_turns=4`
- `max_episodes=200`（仅通过 Analysis 验收的提交计为 1 个 episode）、`superimage_version=2026-07-macos-v1`

### 6.1 proj54 单路（Singularity + 本地 grading）

proj54 持有 private/warmup 数据，默认直接使用本地 `HostGrader`：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
source /home/zjchen/miniconda3/etc/profile.d/conda.sh
conda activate aira-dojo
set -a
source .env
set +a

export CUDA_VISIBLE_DEVICES=0
export OMP_NUM_THREADS=4
export MKL_NUM_THREADS=4
export OPENBLAS_NUM_THREADS=4
export TOKENIZERS_PARALLELISM=false

TASK=dog-breed-identification
PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  -m persistent_agent.src.run_session \
  --config src/persistent_agent/configs/prod.json \
  --competition-id "$TASK" \
  --warmup-dir "data/mlebench_warmup/${TASK}/v1" \
  --output-dir "outputs/persistent_agent/proj54_${TASK}_run1" \
  --log-file "outputs/persistent_agent/proj54_${TASK}_run1/persistent_agent_proj54_${TASK}_run1.log"
```

### 6.2 proj55 单路（local_conda + remote grading）

确保 `data/` 中只保留 public 数据后，在 proj55 执行：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
source /home/zjchen/miniconda3/etc/profile.d/conda.sh
conda activate aira-dojo
set -a
source .env
set +a

export CUDA_VISIBLE_DEVICES=0
export OMP_NUM_THREADS=4
export MKL_NUM_THREADS=4
export OPENBLAS_NUM_THREADS=4
export TOKENIZERS_PARALLELISM=false

TASK=dog-breed-identification
PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  -m persistent_agent.src.run_session \
  --config src/persistent_agent/configs/prod.json \
  --runtime-backend local_conda \
  --local-python /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  --grader-backend remote \
  --grader-url http://192.168.50.54:8765 \
  --competition-id "$TASK" \
  --mlebench-data-dir "$PWD/data/mlebench" \
  --warmup-dir "$PWD/data/mlebench_warmup/${TASK}/v1" \
  --output-dir "outputs/persistent_agent/proj55_${TASK}_run1" \
  --log-file "outputs/persistent_agent/proj55_${TASK}_run1/persistent_agent_proj55_${TASK}_run1.log"
```

说明：

- 上述命令直接使用 `prod.json` 的统一默认参数。如果 vLLM 的 `--max-model-len` 不足以给 160K
  compact 上限留出 8K–10K 余量（例如只有 130K），或多路共享 vLLM 时 KV cache 抖动明显，
  再在 CLI 末尾按 [operations_and_tuning.md](operations_and_tuning.md) 的建议覆盖
  `--compact-trigger-tokens` 和 `--compact-context-limit-tokens`。
- 建议每个 session 显式设置 `CUDA_VISIBLE_DEVICES`（单卡填 `0`，多卡填 `0,1` 等）以及
  `OMP/MKL/OPENBLAS_NUM_THREADS`；persistent agent 会保留这些变量，并在 prompt 中约束 Agent
  不要修改它们。
- `--local-python` 必须指向实际的 conda 环境解释器，不要只写 `python`，以免命中 `/usr/bin/python3`。
- 本地 backend 会在 `<output-dir>/work/` 下自动创建 `data` 符号链接；`session_state.json`、
  git 历史、`.home/.cache` 均留在该 output 目录内，方便续跑。
- 继续已有运行只需在相同命令基础上加 `--resume`，并按需修改 `--max-episodes`：

```bash
PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  -m persistent_agent.src.run_session \
  --config src/persistent_agent/configs/prod.json \
  --runtime-backend local_conda \
  --local-python /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  --grader-backend remote \
  --grader-url http://192.168.50.54:8765 \
  --competition-id dog-breed-identification \
  --mlebench-data-dir "$PWD/data/mlebench" \
  --warmup-dir "$PWD/data/mlebench_warmup/dog-breed-identification/v1" \
  --output-dir outputs/persistent_agent/proj55_dog-breed-identification_run1 \
  --log-file outputs/persistent_agent/proj55_dog-breed-identification_run1/persistent_agent_proj55_dog-breed-identification_run1.log \
  --resume --max-episodes 30
```

### 6.3 两节点各 4 路并发（dog-breed-identification）

先在 proj54 启动 dog-breed grader 服务（见第 5 节），然后分别在两台节点执行对应命令。

proj54（4 路 Singularity，每路一张卡、本地 grading）：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
source /home/zjchen/miniconda3/etc/profile.d/conda.sh
conda activate aira-dojo
set -a
source .env
set +a

TASK=dog-breed-identification
EXP="dog_breed_proj54_$(date +%m%d_%H%M)"
PIDS=()
cleanup() {
  trap - INT TERM
  ((${#PIDS[@]})) && kill -TERM "${PIDS[@]}" 2>/dev/null || true
  wait "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup INT TERM

for GPU in 0 1 2 3; do
  CUDA_VISIBLE_DEVICES=$GPU OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false \
    PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
    -m persistent_agent.src.run_session \
    --config src/persistent_agent/configs/prod.json \
    --competition-id "$TASK" \
    --warmup-dir "data/mlebench_warmup/${TASK}/v1" \
    --output-dir "outputs/persistent_agent/${EXP}/run_${GPU}" \
    --log-file "outputs/persistent_agent/${EXP}/persistent_agent_${EXP}_run_${GPU}.log" &
  PIDS+=($!)
  sleep 30
done
wait "${PIDS[@]}"
trap - INT TERM
```

proj55（4 路 local_conda，每路一张卡、共享 proj54 remote grader）：

```bash
cd /data/home/zjchen/aira-dojo-noise-robust
source /home/zjchen/miniconda3/etc/profile.d/conda.sh
conda activate aira-dojo
set -a
source .env
set +a

TASK=dog-breed-identification
EXP="dog_breed_proj55_$(date +%m%d_%H%M)"
PIDS=()
cleanup() {
  trap - INT TERM
  ((${#PIDS[@]})) && kill -TERM "${PIDS[@]}" 2>/dev/null || true
  wait "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup INT TERM

for GPU in 0 1 2 3; do
  CUDA_VISIBLE_DEVICES=$GPU OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 TOKENIZERS_PARALLELISM=false \
    PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
    -m persistent_agent.src.run_session \
    --config src/persistent_agent/configs/prod.json \
    --runtime-backend local_conda \
    --local-python /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
    --grader-backend remote \
    --grader-url http://192.168.50.54:8765 \
    --competition-id "$TASK" \
    --mlebench-data-dir "$PWD/data/mlebench" \
    --warmup-dir "data/mlebench_warmup/${TASK}/v1" \
    --output-dir "outputs/persistent_agent/${EXP}/run_${GPU}" \
    --log-file "outputs/persistent_agent/${EXP}/persistent_agent_${EXP}_run_${GPU}.log" &
  PIDS+=($!)
  sleep 30
done
wait "${PIDS[@]}"
trap - INT TERM
```

proj55 没有容器/cgroup，GPU、CPU、内存和磁盘都是协作式隔离：必须避免多个 session 抢同一张
GPU、过度增加 DataLoader workers，或让多个 agent 同时向共享 conda 目录安装包。

---

## 7. 短运行冒烟验收

冒烟目标：在 proj55 上确认 **vLLM tool-call → local conda 执行 → 上传 proj54 → 远端评分 →
报告落盘** 全链路可用，不等待真实训练。

1. proj54 启动 grader 服务（按第 5 节，任务为 `chaii-hindi-and-tamil-question-answering`）。
2. proj55 清理该任务的 `private/` 与 `private.tar`（至少 warmup private 必须已删除）。
3. 在 proj55 执行一个只允许模型交互 1 轮、然后用默认命令产出可评分 CSV 的短 session：

```bash
TASK=chaii-hindi-and-tamil-question-answering
PYTHONPATH=src /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  -m persistent_agent.src.run_session \
  --runtime-backend local_conda \
  --local-python /home/zjchen/miniconda3/envs/aira-dojo/bin/python \
  --grader-backend remote \
  --grader-url http://192.168.50.54:8765 \
  --competition-id "$TASK" \
  --mlebench-data-dir "$PWD/data/mlebench" \
  --warmup-dir "$PWD/data/mlebench_warmup/${TASK}/v1" \
  --output-dir "outputs/persistent_agent/proj55_remote_smoke" \
  --log-file "outputs/persistent_agent/proj55_remote_smoke/persistent_agent_proj55_remote_smoke.log" \
  --max-episodes 1 \
  --max-turns-per-episode 1 \
  --cold-start-edit-timeout 120 \
  --episode-edit-timeout 120 \
  --max-debug-bash-timeout 15 \
  --turn-max-tokens 2048 \
  --train-timeout 120 \
  --analysis-max-turns 1 \
  --default-entry-command "cp data/sample_submission.csv submission.csv"
```

验收观察点：

- proj55 日志中出现一次 `agent_turn` 实际调用 vLLM；若模型输出工具调用，由本地 conda
  环境执行。
- `episodes.jsonl`（以及 `episodes/ep_001/`）中应满足：
  - `train_exit_code == 0`、`train_timed_out == false`
  - `valid_submission == true`
  - `warmup_score` 和 `grading_report.score` 非空
  - Analysis 未耗尽（冒烟脚本故意没有真实 CV，`is_bug=true` 可以接受；关键是评分链路成功）
- proj54 的 grader audit log 出现一条 `submission_bytes > 0`、`valid_submission: true` 的记录。
- `episodes/ep_001/grading_report.json` 和 `warmup_report.json` 由 proj55 客户端写回。

快速查看结果：

```bash
python - <<'PY'
import json
from pathlib import Path

d = Path("outputs/persistent_agent/proj55_remote_smoke")
print(json.loads((d / "episodes/ep_001/grading_report.json").read_text()))
print(json.loads((d / "episodes/ep_001/warmup_report.json").read_text()))
for line in (d / "episodes.jsonl").read_text().splitlines():
    r = json.loads(line)
    print({k: r.get(k) for k in
           ("valid_submission", "warmup_score", "test_score",
            "train_exit_code", "analysis_skipped", "passed")})
PY
```

---

## 8. 监控、恢复与排障

### 8.1 常用检查

```bash
# proj54 grader 服务
curl --noproxy '*' -H "X-Auth-Token: ${PERSISTENT_AGENT_GRADER_KEY}" \
  http://192.168.50.54:8765/health

# proj54 审计记录
tail -n 20 logs/persistent_agent_grader_dog-breed-identification.jsonl

# proj55 session 状态
tail -n 20 outputs/persistent_agent/proj55_dog-breed-identification_run1/persistent_agent_proj55_dog-breed-identification_run1.log
```

### 8.2 常见问题

| 现象 | 排查 |
| --- | --- |
| `HTTP 401 unauthorized` | 两端 `PERSISTENT_AGENT_GRADER_KEY` 不一致，或 grader server 启动 shell 未 export 该变量 |
| `Remote grader serves ..., but ... requested` | proj54 服务启动的 `--competition-id` 与 proj55 session 不同；为不同任务起单独端口或重启服务 |
| proj55 启动时报 `Public data directory not found` | `--warmup-dir` 下缺少 `public/`，或完整数据路径下缺少 `prepared/public/`；改传 `--public-data-dir` |
| 启动时报 `WarmupGrader ... private/manifest.json` | 误用了 `--grader-backend local`，或 proj55 上仍保留 private 数据；确认使用 remote grader |
| `Path escapes workspace` / 无法读 `data/` | 确认 `local_conda` 已创建 `<work>/data` 符号链接，且 `public_data_dir` 指向正确目录 |
| proj55 上 `python` 仍指向 `/usr/bin/python3` | 检查 `--local-python` 路径，以及启动时 `PATH`；不要只写裸 `python`。可在日志首条 `bash` 中执行 `which python` 验证 |
| vLLM 请求挂住或返回代理错误 | 确认两块节点 `HOST_QWEN3_8_27B` 指向 `127.0.0.1:8000`；若直连 proj54 LAN IP，将其加入 `NO_PROXY/no_proxy` |
| proj54 启动 grader 报 `private` 或 manifest 校验失败 | private 数据缺失、被修改或 warmup v1 不完整；从备份恢复/重新 prepare，禁止在 proj55 残留 private |
| 多个 session 同时跑时互相拖慢 | 每路独立 `CUDA_VISIBLE_DEVICES`，设置 `OMP/MKL/OPENBLAS_NUM_THREADS=4`，控制 DataLoader workers；不要在同一张卡上跑多路完整训练 |
| 续跑后 `data` 链接不存在或指向旧路径 | 重启 session 时 `LocalCondaExecutor` 会重新创建/更新 `<work>/data` 链接；确保 `public_data_dir` 仍存在 |

### 8.3 安全边界提醒

local_conda 模式没有容器、namespace 或 cgroup 隔离：

- Agent 可以看到当前用户的宿主文件和全部 GPU；`CUDA_VISIBLE_DEVICES` 只是 CUDA runtime 的协作式过滤。
- 不要在此模式运行不可信模型生成代码或陌生 competition 数据。
- 真正隔离仍需修复/恢复 Singularity 或 GPU Docker；本方案用于当前 proj55 的受控研究环境。

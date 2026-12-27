# Persistent Workspace Agent 实现方案（v3）

## 1. 目标与验收标准

在 `src/persistent_agent/` 下构建一套独立、轻量、易改的持续运行 MLE Workspace Agent（目录布局对齐 `src/mle_policy`）：

1. **Agent 专注探索、改代码与轻量验证**：在 `/workspace` 内持续运行，使用 `bash`（含 `git`）、文件读写编辑、多模态 `read_image` 和 `submit_and_evaluate` 工具。System prompt 引导其**优先通过动手尝试和快速实验获取反馈，而不是在思考里自我较劲**。
2. **宿主接管完整训练 + Warmup 评测 + 只读底模 Analysis Agent 审阅**：
   - 完整训练只在 `submit_and_evaluate`（或编辑窗超时兜底）时由宿主在工作区内执行（默认上限 2 小时，可配）。
   - 宿主运行 `WarmupGrader` 计算 warmup 分数与私有 test 分数，再由**独立的只读底模 Analysis Agent** 审阅代码和日志，核查训练/验证/测试是否完全对齐、有无数据泄漏或 hack，提取 CV 分数并严格判定放行与否。
3. **跨硬件无缝续跑**：续跑仅依赖宿主机落盘的 `session_state.json` 和持久 `work/` 目录，不绑定 Slurm job ID、开机时钟或特定显卡型号，可在任意机器/显卡（2080 / 3090 / 4090 / H200 等）上随时恢复。
4. **原生对接下游 RL / Hindsight 训练**：单次调用粒度日志 + Compact 分段隔离 + Episode 节点记录，直接服务 `src/mle_policy/src/data/path/` 的路径价值估计、GRPO 和 OPSD。

### 验收目标（End-to-End）

- **环境**：当前 24h 双卡 `salloc`（`job_id=43593`）+ 已转发到 `http://127.0.0.1:8000/v1` 的多模态 `qwen3.8-27b` vLLM 服务。
- **任务**：`chaii-hindi-and-tamil-question-answering`（使用 `data/mlebench_warmup/chaii-hindi-and-tamil-question-answering` 跑通完整 Warmup + 只读 Analysis Agent 闭环）。
- **通过条件**：
  1. 在 `job_id=43593` 上通过 Singularity + GPU 稳定启动、运行与退出清理，容器内 `/workspace/data` 只读、`private/` 不可见、超时后无残留 GPU 进程。
  2. 稳定完成多次 Compaction（先用小阈值快速验证，再以 120K/160K 跑长时运行），上下文严格不超过 160K 硬上限；验证中断后换进程/硬件续跑成功。
  3. 至少产出一个通过只读 Analysis Agent 放行、且在 `chaii` 上 **test score > 0.5** 的有效 solution。

---

## 2. 架构与执行路径

### 2.1 整体进程模型

采用**单进程宿主编排 + 容器内轻量 HTTP 执行器**：

```mermaid
flowchart LR
    subgraph Host["单次 Run 宿主进程 (Trusted, src/persistent_agent/src/run_session.py)"]
        Loop["PersistentSession\n(多 Episode / 编辑窗计时 / 120K Compact / 跨硬件续跑)"]
        AgentLLM["Agent LLM Client\n(vLLM localhost:8000, qwen3.8-27b 多模态)"]
        AnalysisAgent["Read-Only Analysis Agent\n(独立底模, 仅 read_file/list_files/grep, 不进 RL)"]
        ExecClient["ExecutorClient (HTTP)"]
        Grader["Host Grader\n(WarmupGrader / MLEBench Grader)"]
        Trace["Trace & Checkpoint\n(llm_calls.jsonl / episodes.jsonl / session_state.json)"]
    end

    subgraph Container["Singularity 容器 (--containall --cleanenv --no-home --nv)"]
        Daemon["exec_daemon.py\n(轻量 HTTP 服务, /workspace:rw, /workspace/data:ro)"]
        Subproc["bash / git / debug / 完整训练子进程"]
    end

    Private["宿主机 private/ 测试集答案\n(容器不可见)"]

    Loop --> AgentLLM
    Loop --> ExecClient --> Daemon --> Subproc
    Loop --> Grader --> Private
    Loop --> AnalysisAgent --> ExecClient
    Loop --> Trace
```

### 2.2 执行路径说明（关于无 Singularity 裸节点）

- **本期支持**：`srun_pool + singularity` 和 `local_gpu_pool + singularity` 共用同一套 `SingularityExecutor`（启动 `exec_daemon.py`，复刻现有 `--containall --cleanenv --no-home --nv` 挂载与 `DOJO_WORKER_IDENTITY_PATH` 追踪）。
- **无 Singularity 裸节点为何本期暂不做**：不是因为工程量大（`ExecutorClient` 走 HTTP、`Grader` 接口解耦后，补一个本地 conda 执行器 + 远程 HTTP Grader 只有约 150 行代码），主要原因是：（1）当前没有该裸节点的实测环境，盲写无法验收；（2）裸节点没有容器隔离，Agent 有任意 `bash` 权限，防误删/防误杀同机进程以及跨节点部署远程打分服务都需要针对实际机器做验证。接口边界会保持干净，后续需要时直接插入即可，不返工。

---

## 3. 核心机制设计

### 3.1 可调超参数（`SessionConfig`）

所有时间和长度约束全部暴露为显式配置/CLI 超参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `episode_edit_timeout_s` | `900` (15 min) | 单次 episode 编辑窗上限，可放宽（如 1200 / 1800） |
| `default_bash_timeout_s` | `120` (2 min) | `bash` 工具未指定 timeout 时的默认超时 |
| `max_debug_bash_timeout_s` | `300` (5 min) | 编辑窗内单次 `bash` 的超时硬上限（防止在编辑窗跑完整训练） |
| `train_timeout_s` | `7200` (2 h) | 宿主接管执行 `submit_and_evaluate` 完整训练的超时上限 |
| `compact_trigger_tokens` | `120_000` | 触发 Compact 的上下文 token 阈值 |
| `compact_context_limit_tokens` | `160_000` | Compact 轮次的上下文硬上限（`prompt + completion <= 160K`） |
| `turn_max_tokens` | `8_192` | 普通工具轮单次生成上限 |
| `compact_max_tokens` | `8_192` | Compact 摘要单次生成上限 |
| `max_tool_output_chars` | `8_000` | 工具输出截断阈值（保留前 40% + 后 60%） |
| `default_entry_command` | `"python solution.py"` | 超时兜底运行的默认入口命令 |
| `default_entry_file` | `"solution.py"` | 默认入口脚本路径 |
| `analysis_max_turns` | `8` | 只读 Analysis Agent 的最大审阅轮数 |
| `max_episodes` / `session_timeout_s` | `20` / `86400` | Session 级 episode 数量与总时长上限 |

### 3.2 Agent 工具集（OpenAI 原生 Function Calling）

对接 `http://127.0.0.1:8000/v1` 的 `qwen3.8-27b`（通过 `.env` 读取 `HOST_QWEN3_8_27B`、`PRIMARY_KEY_QWEN3_8_27B`，支持 CLI 覆盖）：

1. `bash(command: str, timeout_s: int = default_bash_timeout_s)`：在 `/workspace` 执行非交互命令（`bash --noprofile --norc -c`），超时钳制在 `max_debug_bash_timeout_s` 以内；独立进程组 `start_new_session=True`，超时 `killpg` 强杀整棵子进程树。Git 直接通过 `bash` 使用（Session 初始化时建好独立 `.git` 和 `.gitignore`）。
2. `read_file(path: str, start_line: int = 1, end_line: int | None = None)`：带行号读取 `/workspace` 下文件（默认最多 250 行）。
3. `edit_file(path: str, old_str: str, new_str: str)`：Claude Code 风格精确唯一匹配替换。
4. `write_file(path: str, content: str)`：创建或覆盖 `/workspace` 下文件。
5. `read_image(path: str)`：默认开启（`enable_vision=True`）。读取 `/workspace` 下 PNG/JPEG，限制最大长边 1280px、大小 ≤ 1MB，转为 base64 `image_url` 返回（兼容 Qwen3.8-VL 对话模板）。
6. `submit_and_evaluate(entry_command: str = "python solution.py", entry_file: str = "solution.py", submission_path: str = "submission.csv", summary: str = "")`：结束编辑窗，交由宿主执行完整训练、Warmup 评测与只读 Analysis Agent 审阅。

每次工具观察末尾统一附带宿主状态条：
`[Episode 2 | Edit time: 6m12s / 15m00s (remaining 8m48s) | Context: 42.3k / 120.0k]`
剩余编辑时间不足 180 秒时追加一次收尾提醒。

### 3.3 宿主训练接管 + Warmup 评测 + 只读底模 Analysis Agent

当 Agent 调用 `submit_and_evaluate`（或编辑窗超时触发兜底 `default_entry_command`）时：

1. **清理与完整训练**：宿主通过 `exec_daemon` 杀掉残留 debug 进程，删除旧 `submission.csv`，以 `train_timeout_s`（默认 2h）在容器内执行 `entry_command`，收集完整 stdout/stderr、exit_code、耗时。
2. **代码快照**：自动在 `/workspace` 内 `git add`（按 `.gitignore` 忽略 `data/`、大权重和 csv）并打 tag `episode-{id:03d}`。
3. **Warmup / MLEBench 评测**：宿主机直接读取 `work/<submission_path>`，调用 `WarmupGrader.grade()`（或标准 `evaluate_submission`）得到：
   - `warmup_feedback`（含 warmup 小子集分数与格式状态，对 Agent 和 Analysis 可见）；
   - `test_score` & `grading_report`（仅宿主落盘，**绝不进入 Agent 或 Analysis 上下文**）。
   - 评测完成后立即删除 `work/<submission_path>`，防止下一轮误复用旧提交。
4. **只读底模 Analysis Agent 审阅**（核心新增）：
   - 使用独立的底模 `analysis_llm`（默认 `qwen3.8-27b` 底模，`temperature=0.3`，不挂 LoRA），所有轮次标记 `call_type="analysis"`, `trainable=False`，不进 RL 训练。
   - **物理级只读工具集**（全部走 `exec_daemon` 的只读接口，**无 bash、无写文件**）：
     - `read_file(path, start_line, end_line)`
     - `list_files(path=".", max_depth=3)`
     - `grep_files(pattern, path=".")`（纯 Python 在 `/workspace` 内搜索，跳过 `.git/` 和 `data/`）
     - `submit_review(is_bug: bool, summary: str, metric: float | None)`（终止工具，复用 `analyze_warmup.py` 的严格 schema）
   - **初始输入**：任务描述、`entry_command`、`entry_file`、相对上一 episode 的 `git diff --stat`、截断后的训练日志、`warmup_feedback`。
   - **审阅目标**（沿用并强化 `analyze_warmup.yaml`）：重点核查**训练 / 验证（CV）/ 测试推理链路是否完全对齐**、是否存在数据泄漏、特征/后处理不一致、ID 错位、硬编码或 hack 行为；当代码拆成多个模块时，Analysis Agent 可主动 `read_file` / `grep_files` 逐个核查，最后调用 `submit_review` 给出 `{is_bug, summary, metric}`（`metric` 严格为脚本自报 CV，而非 warmup 分）。
   - **放行判定**：若 `exit_code != 0`、`timed_out`、`valid_submission == False` 或 `is_bug == True`，宿主明确告知 Agent **未通过验收**，返回具体诊断和修复建议，要求修正后再推进；若通过，则更新最佳记录并进入下一 episode。

### 3.4 Compact 机制（120K 触发 / 160K 硬上限）

- 每次正常轮次后检查 vLLM 返回的 `usage.prompt_tokens`，达到 `compact_trigger_tokens`（默认 `120_000`）时触发 Compact。
- 实际 Compact 请求的 `max_tokens = min(compact_max_tokens, compact_context_limit_tokens - prompt_tokens - 1024)`；若 `prompt_tokens` 已逼近 `160_000 - 4096`，先丢弃最早的非系统 tool observation 再发起 Compact，硬保证绝不超过 `160_000`。
- Compact 完成后 `segment_id += 1`，重建上下文为 `[system_prompt, task_prompt, handoff_summary + 宿主权威状态块]`（含 `git status`、历史 episode 表格、最佳 CV、当前剩余时间）。

### 3.5 跨硬件无缝续跑（`session_state.json`）

- 彻底去掉对 Slurm job ID、宿主机 `boot_id`、`time.monotonic()` 和特定 GPU 型号的绑定。
- 每完成一轮 LLM 调用或一个 episode，原子落盘 `session_state.json`，记录：`episode_id`、`segment_id`、`turn_id`、当前活跃 segment 的 `messages`、历史 `episodes` 摘要、当前 episode 已消耗编辑秒数 `edit_elapsed_s`、总已消耗秒数 `session_elapsed_s`、以及 `best_episode`。
- 续跑时（`--resume`）：
  1. 重新动态探测当前节点硬件（GPU 型号/显存/CPU 核数），若硬件变化则在上下文注入一行轻量提示（如 `[Session resumed on NVIDIA RTX 4090 (24GB)]`）。
  2. 基于已有 `work/` 目录拉起新的 Singularity `exec_daemon.py`（所有代码、git 历史、笔记、中间文件全部保留）。
  3. 从 `session_state.json` 恢复 `messages` 和剩余计时，无缝继续执行。

---

## 4. 目录结构（对齐 `src/mle_policy`）

```text
src/persistent_agent/
├── docs/
│   └── agent_impl/
│       └── plan.md                  # 本方案文档
├── src/
│   ├── __init__.py
│   ├── config.py                    # 扁平 dataclass 配置（全超参数化）
│   ├── llm_client.py                # OpenAI-compatible 客户端（.env / localhost:8000 / 多模态 / token_ids）
│   ├── prompts.py                   # System prompt（鼓励动手尝试）、Compact prompt、只读 Analysis Agent prompt
│   ├── tools.py                     # Agent 工具 schema + 只读 Analysis 工具 schema + 40%/60% 截断
│   ├── executor/
│   │   ├── __init__.py
│   │   ├── daemon.py                # 容器内轻量 HTTP 服务（exec / read / edit / write / read_image / list / grep / kill_all）
│   │   ├── client.py                # HTTP 客户端
│   │   └── singularity.py           # Singularity 容器生命周期管理（--containall --nv / identity / 清理）
│   ├── evaluation.py                # 宿主完整训练接管 + WarmupGrader/MLEBench 评测 + 只读 Analysis Agent
│   ├── session.py                   # PersistentSession 主循环（编辑窗 / Compact / 兜底 / 跨硬件续跑）
│   ├── trace.py                     # llm_calls.jsonl / episodes.jsonl / session_state.json
│   └── run_session.py               # 独立 CLI 入口
└── tests/
    ├── test_daemon.py               # 执行器单测（bash/killpg/edit/read_image/list/grep/越界拦截）
    └── test_session.py              # Mock LLM 全链路单测（工具循环/Compact/超时兜底/只读Analysis/跨硬件续跑）
```

---

## 5. 分步实施与验证计划

1. **Step 1：执行层 (`src/executor/`) + 单测**
   - 实现 `daemon.py`（含只读 `list_files` / `grep_files` 接口）、`client.py`、`singularity.py`。
   - 跑通 `tests/test_daemon.py`，并在 `job_id=43593` 上实测 Singularity + GPU + 只读挂载 + 超时 `killpg` 清理。
2. **Step 2：LLM 客户端、工具、Prompt 与评测/只读 Analysis 层**
   - 实现 `config.py`、`llm_client.py`、`tools.py`、`prompts.py`、`evaluation.py`。
   - 实测 `http://127.0.0.1:8000/v1` 的 `qwen3.8-27b`（tool calling、多模态图片输入、只读 Analysis Agent 的 `submit_review`），验证 `WarmupGrader` 加载 `chaii` warmup 目录。
3. **Step 3：核心 Session 循环、日志与跨硬件续跑**
   - 实现 `session.py`、`trace.py`、`run_session.py`。
   - 跑通 `tests/test_session.py`（覆盖工具循环、120K/160K Compact、编辑窗超时兜底、只读 Analysis 打回、中断后 `--resume` 续跑）。
4. **Step 4：端到端验收（`job_id=43593` + `chaii` warmup）**
   - 先用小阈值（如 `compact_trigger_tokens=16000`）快速冒烟验证真实 vLLM 下的工具调用、Compact 交接、只读 Analysis Agent 和续跑。
   - 切回正式参数（`120K / 160K`、`train_timeout_s=7200`）在 `job_id=43593` 上完整运行 `chaii-hindi-and-tamil-question-answering`，验证多次稳定 Compact 并产出 **test score > 0.5** 的有效方案。

---

## 6. 首轮实测复盘与下一轮改进计划（2026-12-27）

### 6.1 首轮实测已验证的能力（`chaii_acceptance_v2` & `v3`）

在 `job_id=43593`（`gpu29`, 2×RTX 3090）+ 共享 130K 上下文 `qwen3.8-27b` vLLM 环境下完成了首轮长时实测（`v2` 累计运行 **14.5 小时 / 14 个 episode**，`v3` 运行 2 个 episode）：

- **基础设施与隔离稳定**：Singularity 容器（`--containall --nv`）14.5 小时零崩溃，`/workspace/data` 只读、`private/` 不可见、代理透传可正常下载 HuggingFace 模型、退出后双卡显存归零（`1 MiB / 24576 MiB`）无残留进程。
- **工具协议对齐**：切换到 `qwen3_coder` 原生 `<tool_call><function=...><parameter=...>` XML 格式后，多行 Python 代码读写/编辑解析稳定（不再出现 JSON-in-XML 漏引号问题）。
- **Compaction 与跨进程续跑**：`v2` 在 32K 阈值下稳定完成 **4 次真实 Compaction**（`segment 0 → 4`，每次从 `32K–38K` 压回 `~5K`），并通过 `--resume` 跨进程无缝从 Episode 8 续跑到 Episode 14。
- **分数轨迹**：`v2` 持续单调爬坡（`0.0108 → 0.1378 → 0.1934 → 0.2149 → 0.2226 → 0.3147 → 0.3371 → 0.3445 → 0.3832`），Episodes 11–14 连续 4 轮通过只读 Analysis 放行，但距离 `test > 0.5` 验收线仍有差距且爬坡速度偏慢。

### 6.2 首轮暴露的关键问题（基于真实轨迹数据）

1. **只读 Analysis Agent 开销过大且易误杀**：
   - `v2` 14 个 episode 中，Agent 自身调用 **112 次 LLM（219.7 min）**，只读 Analysis Agent 竟然调用了 **98 次 LLM（161.5 min）**，几乎与 Agent 本体持平。
   - **根因**：Analysis 初始 prompt 未直接附带 `entry_file`（`solution.py`）代码，导致每次都要花 5–8 轮 `list_files`/`read_file` 去读主脚本；早期还叠加了 `bool("False")` 布尔解析 bug 和末轮耗尽预算问题（这两个已打补丁），直接导致 Ep 5–10 连续 5 个 episode（近 5 小时）原地打转修“假 bug”。
2. **编辑窗计时受共享 vLLM 排队干扰，频繁误触发兜底**：
   - `v2` 14 个 episode 中有 **6 次**触发了 `forced_fallback=True`；共享 vLLM 拥堵时单次生成耗时 5–9 分钟，2–3 轮生成就直接吃满 15 分钟编辑窗，把正在写/改代码的 Agent 拦腰截断。
3. **冷启动（Episode 1–2）0 训练产出**：
   - `v2` 和 `v3` 的前 2 个 episode 都是 `train=0.0m`（前 30–60 分钟全耗在探索和下载模型上，没有先写出最小可运行 `solution.py`）。
4. **基座跑通后陷入弱模型局部微调**：
   - `v2` 在 Ep 11–14 放行后一直停留在 `xlm-roberta-base` 上调 `REPEATS 1→2→3→2`（每轮跑 10–15 个 fold 耗 45–70 分钟），没有切换到更强的任务匹配预训练骨干（如 QA 预训练大模型）。
5. **（已定位的小问题）**：`logging.basicConfig` 需加 `force=True`（已补，在 `v3` 上验证 `logs/` 落盘正常）；当前 `vLLM` 共享服务设了 `image=0`，多模态 `read_image` 需等开启图像输入后再实测。

### 6.3 下一轮改进计划（待讨论确认后实施）

1. **轻量化只读 Analysis Agent（目标：减少约 80% 的 Analysis 耗时）**
   - 初始 prompt 直接内联 `entry_file` 全文（如上限 24KB）和相对上一轮的 `git diff`（上限 8KB），把 `analysis_max_turns` 默认降到 `4`。单文件场景争取 1–2 轮直接 `submit_review`，涉及其他自定义模块时再用 `read_file` / `grep_files` 补读。
   - **补充：执行失败直接反馈。** 入口命令非零退出或超时时，将退出状态、报错和运行日志直接返回给主 Agent，跳过本轮只读 Analysis。执行成功后，把运行日志、提交校验结果和独立 warmup 反馈与源码一起交给审查模型。
   - **补充：保持原有放行标准。** 继续严格检查数据泄漏、CV 指标计算、验证与测试推理的一致性，以及 CV 与 warmup 的异常差距，避免 Agent 只针对 CV 分数优化。审查计时采用下述有效耗时口径，轮数上限单独计算。

2. **优化编辑窗计时、放宽单次调试上限与同步语义说明**
   - 编辑窗按有效编辑和工具执行耗时计费，保留合理的 turn 上限和兜底墙钟保护。**补充：编辑和 Analysis 都扣除完整的 vLLM 请求耗时，包括排队和推理**；总运行时间仍按实际墙钟统计，方便比较相同时间内的提分速度。
   - **补充：单独放宽冷启动窗口。** 常规编辑窗适当延长；从空工作区起步的首轮再多留时间，覆盖数据探索、环境检查、搭建入口和首次调试。后续轮次复用已有工作区，恢复常规预算。保留超时自动执行默认入口的机制，先观察重复运行同一方案的情况是否缓解。
   - `max_debug_bash_timeout_s` 默认放宽到 `600s`（10 分钟）。保留同步 `bash`，不增加后台任务或流式轮询工具。每个 run 的 `/workspace/.home/.cache` 从零开始，同一 run 内跨 episode 复用，不挂载宿主机模型缓存。
   - 在 System Prompt 中说明：`bash` 命令退出时会清理子进程组，`nohup` / `&` 无法让下载延续到下一次调用。确认模型可用时优先用 `HfApi().model_info` 或只拉取 tokenizer/config，大权重留给 `submit_and_evaluate` 的 2 小时训练窗口下载并缓存。

3. **强化 System Prompt 的 MLE 工程节奏引导**
   - Episode 1 优先跑通最小端到端 baseline `solution.py` 并提交，尽早获得真实的执行、CV 和 warmup 反馈，避免前 30–60 分钟全部花在探索和下载上。
   - baseline 跑通后，优先考虑模型骨干升级、任务特定建模、数据与后处理等可能带来较大收益的改动，避免在弱基座上反复增加 repeat。具体方案和实验顺序由 Agent 根据结果决定。
   - **补充：把模块化和产物复用作为默认工作方式。** `solution.py` 保持为可运行入口，预处理、训练、推理和后处理按需拆分。耗时步骤完成后及时保存中间数据、checkpoint 或验证集与测试集预测，记录对应的数据划分和配置。只改后处理时可直接复用预测，追加 fold 时只训练新增部分；入口应能在缺少产物时从原始数据重新生成。

4. **下一轮验收目标**
   - 改完并补齐单测后，在 `job_id=43593` 上跑一轮干净验收，验证 Analysis 耗时显著下降、前 1–2 轮快速出有效 baseline、稳定完成多次 Compaction，并产出 **`test score > 0.5`** 的通过方案；达标后补齐 `implementation.md` 代码解析文档。
   - **补充验收项**：对照 v2 检查冷启动和常规轮次的超时自动提交情况，确认执行失败能直接反馈、成功提交仍经过严格审查；抽查多文件方案能否从本轮 Git 快照找回实际执行的源码。

**补充工程修复**

- **Git 快照**：v3 的前三轮都记录为初始化提交 `6d3b19c`，第 3 轮实际运行的源码仍未跟踪。将快照移到正式执行前，纳入入口、依赖模块和配置，排除 `.hf/`、模型权重及大型缓存。检查 Git 命令的退出状态和超时结果；失败时明确记录错误，避免将旧 HEAD 当作本轮版本或用它生成审查 diff。
- **读图工具**：当前 vLLM 关闭视觉路径以腾出显存给 KV cache。下一轮暂时移除 `read_image` 的工具注册和相关提示，等服务重新支持图像输入后再恢复并实测。
- **Interleaved Thinking 与推理强度**：显式配置 `reasoning_effort="medium"`；在同一个 Compact 分段内，多轮上下文原样保留 assistant 的 `<think>...</think>`（对齐 Claude Code / Codex / Qwen3 多轮分布并命中 vLLM prefix cache），跨 Compact 时随旧上下文一并清空。

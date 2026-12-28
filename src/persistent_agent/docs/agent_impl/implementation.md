# Persistent Workspace Agent 代码实现解析

本文按模块和调用链路逐层拆解 `src/persistent_agent/src/` 的具体实现，方便直接对照源码 review、排障和二次开发。

---

## 1. 启动与控制流总览

入口在 [run_session.py](../../src/run_session.py#L117-L170) 的 `main()`：

1. `parse_args()` + `build_config()` 构造扁平的 [SessionConfig](../../src/config.py#L49-L120)，并将快照保存为 `<output_dir>/config.json`。
2. `logging.basicConfig(..., force=True)` 同时挂 `StreamHandler` 和 `FileHandler(<log_file>)`（用 `force=True` 覆盖 `mlebench`/`dojo` import 阶段提前注册的 root logger）。
3. 实例化三个核心依赖：
   - [HostGrader](../../src/evaluation.py#L47-L138)：在宿主机受信任进程内加载 `mlebench` 竞赛对象和 `WarmupGrader`（`private/` 答案路径只留在宿主机）。
   - 两个独立的 [OpenAIChatClient](../../src/llm_client.py#L222-L370)：`agent_llm`（可挂策略/LoRA）和 `analysis_llm`（固定使用底模，默认 `temperature=0.3`）。
   - [SingularityExecutor](../../src/executor/singularity.py#L174-L275)：以 context manager 拉起容器内 `daemon.py`，退出时自动 `kill_all()` + 强杀容器进程组。
4. 创建 [PersistentSession](../../src/session.py#L100-L780) 并调用 `session.run()` 进入多 Episode 主循环。

```mermaid
flowchart TD
    Main["run_session.main()"] --> Grader["HostGrader (宿主机读取 private/)"]
    Main --> Sing["SingularityExecutor.__enter__()"]
    Sing --> Daemon["容器内 daemon.py (127.0.0.1:ephemeral_port)"]
    Main --> Session["PersistentSession.run()"]
    Session --> Edit["_run_edit_window()\n(统一墙钟计时 / 主动与兜底 Compact / 工具分发)"]
    Edit --> Eval["_run_episode_evaluation()"]
    Eval --> Git["1. _snapshot_git_episode()\n(训练前 commit + tag)"]
    Git --> Train["2. executor.exec(entry_command, train_timeout_s)"]
    Train --> Grade["3. grader.grade() + 删除 submission.csv"]
    Grade --> Branch{"exec_ok?"}
    Branch -- "否" --> Skip["跳过 Analysis\n直接回传报错与日志"]
    Branch -- "是" --> Audit["4. run_readonly_analysis()\n(内联 solution.py + git diff, 物理只读)"]
    Skip --> Next["写入 episodes.jsonl & session_state.json\nepisode_id += 1"]
    Audit --> Next
```

---

## 2. 执行层：`src/executor/`

### 2.1 容器内守护进程：[daemon.py](../../src/executor/daemon.py)

纯 Python 标准库实现（仅 `read_image` 可选调用 `PIL.Image`），使用 `ThreadingHTTPServer(("127.0.0.1", port), Handler)`，所有请求必须携带 `X-Auth-Token`（与启动环境变量 `PERSISTENT_AGENT_TOKEN` 比对，避免令牌暴露在 `ps aux` 命令行中）。

- **路径安全检查**（[`_resolve_workspace_path`](../../src/executor/daemon.py#L64-L74) & [`_is_under_readonly_data`](../../src/executor/daemon.py#L76-L78)）：
  - 所有相对/绝对路径都 `resolve()` 后校验 `resolved.is_relative_to(workspace)`，拒绝 `../` 越界。
  - `edit_file` / `write_file` 额外拒绝写入 `/workspace/data`。
- **HTTP 路由与实现**：
  - `GET /health`：返回 `{"ok": True, "pid": ..., "workspace": ...}`，供宿主机启动探测。
  - `POST /exec`（[`handle_exec`](../../src/executor/daemon.py#L86-L175)）：
    - 用 `subprocess.Popen(["/bin/bash", "--noprofile", "--norc", "-c", command], start_new_session=True, stdin=DEVNULL)` 起独立进程组，并把 `proc.pid` 登记到线程安全的 `DaemonState._active_pgids`。
    - 用 `selectors.DefaultSelector` 非阻塞轮询 `stdout`/`stderr`，内存缓冲硬上限 `MAX_EXEC_OUTPUT_BYTES = 2 MiB`（超出部分计数为 `truncated_bytes` 并丢弃，防 OOM）。
    - 一旦超时：立即 `os.killpg(proc.pid, signal.SIGKILL)`，再给 2 秒管道排空宽限，防止逃逸孙进程占着管道不关。
    - `finally` 块无条件再补一次 `os.killpg(proc.pid, signal.SIGKILL)`，因此任何 `nohup` / `&` 后台子进程在命令返回时都会被清理，杜绝 GPU 显存泄漏。
  - `POST /read_file`（[`handle_read_file`](../../src/executor/daemon.py#L178-L215)）：上限 4 MiB，默认返回 250 行带 `1: ...` 行号。
  - `POST /edit_file`（[`handle_edit_file`](../../src/executor/daemon.py#L218-L244)）：要求 `old_str` 在文件中出现次数严格等于 1，否则返回 400 报错。
  - `POST /write_file`（[`handle_write_file`](../../src/executor/daemon.py#L247-L260)）：自动创建父目录并 UTF-8 覆盖写入。
  - `POST /read_image`（[`handle_read_image`](../../src/executor/daemon.py#L263-L302)）：支持 PNG/JPEG/WEBP，超 1280px 或 1 MiB 自动缩放并 base64 编码返回。
  - `POST /list_files`（[`handle_list_files`](../../src/executor/daemon.py#L305-L338)）& `POST /grep_files`（[`handle_grep_files`](../../src/executor/daemon.py#L341-L388)）：纯只读接口，跳过 `.git`/`__pycache__`/`.home`/`.local`（`grep_files` 额外跳过 `data/`、二进制文件和 >2 MiB 文件），供只读 Analysis Agent 使用。
  - `POST /kill_all`：遍历 `DaemonState._active_pgids` 全部发送 `SIGKILL`。

### 2.2 宿主机客户端与容器生命周期：[client.py](../../src/executor/client.py) & [singularity.py](../../src/executor/singularity.py)

- `ExecutorClient` 使用 `urllib.request.build_opener(ProxyHandler({}))`，**显式绕过宿主机 `http_proxy`**；`/exec` 的 socket 超时设为 `timeout_s + 30.0`，确保超时先由容器内 `daemon.py` 捕获并返回结构化 `timed_out=True` 回执。
- `_ManagedDaemonBase` 负责：
  1. `_find_free_port()` 绑定 `("127.0.0.1", 0)` 拿空闲临时端口（**天然支持同机多路并行不撞端口**）；
  2. `secrets.token_hex(24)` 生成每次运行独享的鉴权令牌；
  3. 轮询 `GET /health` 直到就绪，若进程提前退出直接把容器 stderr/stdout 最后 4000 字符抛出来；
  4. `_publish_container_identity()` 若检测到 `DOJO_WORKER_IDENTITY_PATH`，按现有 `srun_pool`/`local_gpu_pool` 规范写入 `container_pid`/`container_pgid`/`container_process_start_ticks`；
  5. 注册 `atexit` 并在 `close()` 中依次 `kill_all()` → `SIGTERM`（等 5s）→ `SIGKILL` 整个进程组。
- `SingularityExecutor._build_command_and_env()` 组装：
  - `singularity exec --containall --cleanenv --no-home --nv`
  - 绑定 `working_dir:/workspace:rw`、`public_data_dir:/workspace/data:ro`、`daemon.py:/opt/persistent_agent/daemon.py:ro`
  - 透传 `CUDA_VISIBLE_DEVICES`、`CUDA_DEVICE_ORDER` 以及宿主机 `http_proxy`/`https_proxy`（并补 `no_proxy=127.0.0.1,localhost`），容器内设 `HOME=/workspace/.home`、`PYTHONUSERBASE=/workspace/.local`、`TQDM_DISABLE=1`、`WANDB_DISABLED=1`。
- `LocalDaemonExecutor` 直接用当前 Python 拉起 `daemon.py`，专供 CPU 单元测试（不依赖 Singularity）。

---

## 3. LLM 客户端与工具协议：[llm_client.py](../../src/llm_client.py) & [tools.py](../../src/tools.py)

- **代理与重试**：`_is_local_url(cfg.base_url)` 命中 `127.0.0.1`/`localhost` 时关闭 `httpx.Client(trust_env=False)`；连接错误/超时/5xx/429 重试 5 次（退避 `30s/90s/180s/180s`），单次 HTTP 超时 `3600s`，4xx（非 429）直接 fail fast。
- **推理强度**：`cfg.reasoning_effort` 非空时自动注入 `extra_body["chat_template_kwargs"] = {"enable_thinking": True, "reasoning_effort": cfg.reasoning_effort}`。
- **双模式协议翻译**（对上层 `session.py` / `evaluation.py` 完全透明，内部统一使用标准 OpenAI `role="tool"` + `tool_calls` 消息格式）：
  - `tool_mode="qwen_xml"`（默认）：
    - 发送前由 [`_to_qwen_xml_wire_messages`](../../src/llm_client.py#L169-L219) 将 tool 定义渲染为 Qwen3-Coder 原生 `<tools><function>...</function></tools>` 拼到 system prompt 末尾，并将 `role="tool"` 转成 `<tool_response>...</tool_response>` user 消息（相邻多条 tool 消息自动合并保证 user/assistant 交替）。
    - 接收后由 [`_split_thinking`](../../src/llm_client.py#L52-L59) 按 `</think>` 拆出 `(reasoning_content, visible_content)`，**只在 `visible_content` 上运行 [`_parse_qwen_xml_tool_calls`](../../src/llm_client.py#L61-L111)**（先尝试 JSON-in-XML，再解析 `<function=name><parameter=k>v</parameter></function>`，且仅剥掉参数首尾各 1 个 `\n` 保留完整 Python 缩进）。
  - `tool_mode="native"`：直接走 OpenAI 原生 `tools=` 和 `tool_choice=`。
- **Interleaved Thinking**：当 `cfg.preserve_thinking=True`（默认）时，`assistant_message["content"]` 保留完整 `raw_content`（含 `<think>...</think>`），使同一 Compact 分段内保持多轮推理连贯并命中 vLLM prefix cache；同时 `reasoning_content` 仍单独落盘到 `llm_calls.jsonl`。
- **输出截断**（[`clean_and_truncate`](../../src/tools.py#L11-L29)）：清 ANSI 转义码、折叠 `\r` 进度条，超 `max_tool_output_chars`（默认 8000）时保留**前 40% + 后 60%**。

---

## 4. Session 主循环、计时、Compact 与续跑：[session.py](../../src/session.py)

### 4.1 状态字段与跨硬件续跑

`PersistentSession` 将全部运行状态原子写入 `<output_dir>/session_state.json`（临时文件 + `fsync` + `os.replace`，见 [trace.py](../../src/trace.py#L31-L38)）：
- 游标：`episode_id`、`segment_id`、`turn_id`、`compactions`、`last_prompt_tokens`
- 计时：`edit_elapsed_s`（本轮编辑窗墙钟，含思考/LLM 推理耗时）、`session_elapsed_s`（总墙钟）
- 历史：`hardware_info`、`best_episode`、`episodes`（公开摘要，**不含 `test_score`**）、`initial_task_prompt`、`messages`（仅当前活跃 segment）

启动时 `_detect_hardware()` 通过容器内 `nvidia-smi` / `nproc` / `free -h` 实时探测硬件；`--resume` 时 `_restore_or_init()` 读回 `session_state.json`，若检测到硬件变化就在 `messages` 末尾追加一行 `[Host notice: session resumed on new hardware -> ...]`，不依赖 Slurm job ID、开机时钟或特定显卡型号。

### 4.2 编辑窗计时（`_run_edit_window`）

- 预算判定：Episode 1 用 `cold_start_edit_timeout_s`（默认 3600s），Episode 2+ 用 `episode_edit_timeout_s`（默认 3600s），并与 `max_turns_per_episode`（默认 80）共同约束单轮编辑窗。
- 统一墙钟计时：`edit_elapsed_s` 直接累加每轮真实墙钟耗时（含思考与 LLM 推理时间），与状态栏展示的 `Edit time: Xs / Ys (remaining Zs)` 严格 1:1 对齐。
- 每次 `bash` 超时钳制为 `min(requested, max_debug_bash_timeout_s, max(15, remaining_edit_s))`。
- 若模型输出了 `<tool_call>` 但解析失败，显式回传 XML 格式纠错提示，避免静默空转。

### 4.3 主动 `compact` 工具与 160K 兜底 Compact（`_apply_compaction` & `_maybe_compact`）

1. **主动 `compact(summary: str)` 工具**：Agent 可随时调用 `compact` 传入非空交接摘要主动开启新 segment（空摘要返回工具错误、不切段）；若同轮同时调用了其他工具与 `compact`，先执行其他工具，再切新 segment 并将本轮工具观测结果挂入新 segment，避免丢失刚执行的结果。
2. **宿主自动兜底 Compact（`_maybe_compact`）**：当真实 `last_prompt_tokens` 达到 `compact_trigger_tokens` 时触发；先按 `_trim_messages_for_hard_limit` 保住 `compact_context_limit_tokens` 硬上限，再追加 `COMPACT_USER_PROMPT` 生成交接摘要（日志标记 `call_type="auto_compact", trainable=True`，与主动 `agent_turn` 区分）。
3. **统一重建（`_apply_compaction`）**：两者共用同一切段逻辑：`segment_id += 1`、`compactions += 1`、`last_prompt_tokens = 0`，将 `messages` 重建为 `[system_prompt, initial_task_prompt, handoff_summary + build_authoritative_state_block(...)]`（若有同轮工具输出则附在其后），立即落盘 checkpoint。

### 4.4 训练前 Git 快照与评测/只读审查（`_snapshot_git_episode` & `_run_episode_evaluation`）

1. **先杀残留 + 训练前快照**：先 `executor.kill_all()`，立即执行 `git add -A` → `git commit` → `git tag -f episode-XXX` → `git rev-parse --short HEAD`（`.gitignore` 屏蔽 `data/`、`.hf/`、`.cache/`、`pretrained/`、`checkpoints/`、`models/`、`*.pt`/`*.safetensors`/`*.bin`/`*.npy`/`submission.csv` 等）。任一步非零退出或超时都会记录 `git_error` 并置 `git_commit=None`。同时提取相对上一 episode 的 `git diff --stat` 和代码文件 `git diff`。
2. **宿主完整训练**：读取 `entry_file` 源码，删掉旧 `submission.csv`，执行 `executor.exec(req.entry_command, timeout_s=cfg.train_timeout_s)`。
3. **宿主机打分**：`HostGrader.grade()` 在宿主机上跑 `WarmupGrader.grade()`（或 `validate_submission` + `evaluate_submission`），将报告写入 `<output_dir>/episodes/ep_XXX/grading_report.json`，然后立刻删除 `work/<submission_path>`。
4. **条件只读 Analysis**：
   - 若 `not exec_ok`（非零退出或超时）：**跳过 Analysis**（`analysis_skipped=True, analysis_turns=0`），直接把退出码、超时标志和训练日志回传给主 Agent。
   - 若 `exec_ok`：调用 [`run_readonly_analysis`](../../src/evaluation.py#L179-L303)，初始 prompt 直接内联 `entry_file`（≤24KB）和 `git diff`（≤8KB），最多跑 `analysis_max_turns`（默认 4）轮，末轮注入强提示要求调用 `submit_review(is_bug, summary, metric)`。所有 Analysis 调用记入 `llm_calls.jsonl` 时标记 `call_type="analysis", trainable=False`。
5. **反馈隔离**：发回 Agent 的消息只含 `warmup_feedback`、`is_bug`、`cv_metric`、`analysis_summary` 和截断训练日志，**绝不包含 `test_score`**。

---

## 5. 日志与产物结构（对接下游 RL / Hindsight）

每个 `<output_dir>` 目录包含：

- `config.json`：完整 `SessionConfig` 快照。
- `session_state.json`：每轮原子更新的断点续跑状态。
- `llm_calls.jsonl`：每次调用一行，核心字段：`episode_id`、`parent_episode_id`、`segment_id`、`turn_id`、`call_type`（`agent_turn` / `auto_compact` / `analysis`）、`trainable`、`messages`、`assistant_message`、`reasoning_content`、`prompt_tokens`、`completion_tokens`、`finish_reason`、`duration_s`、`raw_extra`。
- `episodes.jsonl`：每个提交节点一行，核心字段：`episode_id`、`parent_episode_id`、`git_commit`、`git_error`、`entry_command`、`forced_fallback`、`edit_duration_s`、`train_exit_code`、`train_timed_out`、`train_duration_s`、`valid_submission`、`is_bug`、`passed`、`cv_metric`、`warmup_score`、`test_score`、`analysis_skipped`、`analysis_turns`、`analysis_wall_s`、`analysis_effective_s`、`analysis_summary`。
- `episodes/ep_XXX/grading_report.json` & `warmup_report.json`：宿主机原始评测报告。
- `work/`：持久工作区与独立 `.git` 仓库（每个 episode 对应一个 `episode-XXX` git tag，可随时 `git show episode-003:solution.py` 找回实际执行源码）。

"""Core persistent workspace agent session loop with compaction and hardware-agnostic resume."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import SessionConfig
from .evaluation import AnalysisResult, GraderProtocol, run_readonly_analysis
from .executor.client import ExecutorClient, ExecutorError
from .llm_client import OpenAIChatClient
from .prompts import (
    COMPACT_USER_PROMPT,
    build_agent_system_prompt,
    build_authoritative_state_block,
    build_initial_task_prompt,
)
from .tools import build_agent_tools, clean_and_truncate, format_exec_observation
from .trace import TraceStore

log = logging.getLogger(__name__)

_DEFAULT_GITIGNORE = """# Ignore read-only data mount, caches, model weights, and heavy artifacts
data
data/
.home/
.local/
.hf/
.cache/
pretrained/
checkpoints/
models/
artifacts/
outputs/
__pycache__/
*.pyc
*.pt
*.pth
*.ckpt
*.bin
*.safetensors
*.onnx
*.h5
*.model
*.spm
*.vocab
*.npy
*.npz
*.pkl
*.pickle
*.parquet
*.feather
*.zip
*.tar
*.gz
*.log
submission.csv
"""


@dataclass
class _SubmissionRequest:
    entry_command: str
    entry_file: str
    submission_path: str
    summary: str
    forced_fallback: bool
    tool_call_id: str | None = None


@dataclass
class _GitSnapshot:
    commit: str | None
    diff_stat: str
    diff_text: str
    error: str | None = None


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Rough char/4 fallback when vLLM usage is not yet available."""
    chars = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    chars += len(part.get("text", ""))
                else:
                    chars += 1500
        if "tool_calls" in msg:
            chars += len(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return chars // 4


class PersistentSession:
    """Drives multi-episode persistent exploration, compaction, host training, and resume."""

    def __init__(
        self,
        *,
        cfg: SessionConfig,
        executor: ExecutorClient,
        agent_llm: OpenAIChatClient,
        analysis_llm: OpenAIChatClient,
        grader: GraderProtocol,
        working_dir: Path,
        output_dir: Path,
        resume: bool = False,
    ) -> None:
        self.cfg = cfg
        self.executor = executor
        self.agent_llm = agent_llm
        self.analysis_llm = analysis_llm
        self.grader = grader
        self.working_dir = Path(working_dir).resolve()
        self.output_dir = Path(output_dir).resolve()
        self.trace = TraceStore(self.output_dir)

        self.agent_tools = build_agent_tools(
            enable_vision=cfg.enable_vision,
            default_bash_timeout_s=cfg.default_bash_timeout_s,
            max_debug_bash_timeout_s=cfg.max_debug_bash_timeout_s,
            default_entry_command=cfg.default_entry_command,
            default_entry_file=cfg.default_entry_file,
            default_submission_path=cfg.default_submission_path,
        )

        # Mutable session state (checkpointed to session_state.json)
        self.episode_id = 1
        self.attempt_id = 1
        self.submission_id = 0
        self.last_snapshot_tag: str | None = None
        self.segment_id = 0
        self.turn_id = 0
        self.compactions = 0
        self.last_prompt_tokens = 0
        # edit_elapsed_s and session_elapsed_s both track real wall-clock time (including LLM latency).
        self.edit_elapsed_s = 0.0
        self.session_elapsed_s = 0.0
        self.episodes: list[dict[str, Any]] = []
        self.best_episode: dict[str, Any] | None = None
        self.hardware_info = self._detect_hardware()
        self.system_prompt = build_agent_system_prompt(cfg)
        self.initial_task_prompt = ""
        self.messages: list[dict[str, Any]] = []

        if resume:
            self._restore_or_init()
        else:
            self._init_fresh()

    def _current_edit_budget_s(self) -> float:
        if self.episode_id == 1 and self.attempt_id == 1:
            return self.cfg.cold_start_edit_timeout_s
        return self.cfg.episode_edit_timeout_s

    # ------------------------------------------------------------------
    # Initialization, git workspace setup, and hardware-agnostic resume
    # ------------------------------------------------------------------

    def _detect_hardware(self) -> str:
        res = self.executor.exec(
            "gpu=$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null || echo 'CPU-only'); "
            "cpus=$(nproc 2>/dev/null || echo '?'); "
            "mem=$(free -h 2>/dev/null | awk '/Mem:/{print $2}'); "
            "echo \"GPU: ${gpu} | CPUs: ${cpus} | RAM: ${mem} | CUDA_VISIBLE_DEVICES: ${CUDA_VISIBLE_DEVICES:-unset}\"",
            timeout_s=15.0,
        )
        return res["stdout"].strip() or "Unknown hardware"

    def _init_git_workspace(self) -> None:
        self.executor.exec(
            "if [ ! -d .git ]; then "
            "git init -q && "
            "git config user.name 'persistent-agent' && "
            "git config user.email 'agent@local'; "
            "fi",
            timeout_s=20.0,
        )
        gitignore = self.working_dir / ".gitignore"
        if not gitignore.exists():
            self.executor.write_file(".gitignore", _DEFAULT_GITIGNORE)
            self.executor.exec("git add .gitignore && git commit -q -m 'init workspace' || true", timeout_s=20.0)

    def _init_fresh(self) -> None:
        self._init_git_workspace()
        listed = self.executor.list_files(".", max_depth=2, max_entries=50)
        ws_files = [e["path"] for e in listed["entries"]]
        self.initial_task_prompt = build_initial_task_prompt(
            task_description=self.grader.task_description,
            hardware_info=self.hardware_info,
            workspace_files=ws_files,
            cfg=self.cfg,
        )
        self.messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self.initial_task_prompt},
        ]
        self._checkpoint()

    def _restore_or_init(self) -> None:
        state = self.trace.load_state()
        if state is None:
            log.info("No existing session_state.json found in %s; starting fresh.", self.output_dir)
            self._init_fresh()
            return

        self._init_git_workspace()
        self.episode_id = int(state["episode_id"])
        self.attempt_id = int(state.get("attempt_id", 1))
        self.submission_id = int(state.get("submission_id", len(state.get("episodes", []))))
        self.last_snapshot_tag = state.get("last_snapshot_tag")
        self.segment_id = int(state["segment_id"])
        self.turn_id = int(state["turn_id"])
        self.compactions = int(state.get("compactions", 0))
        self.last_prompt_tokens = int(state.get("last_prompt_tokens", 0))
        self.edit_elapsed_s = float(state.get("edit_elapsed_s", 0.0))
        self.session_elapsed_s = float(state.get("session_elapsed_s", 0.0))
        self.episodes = list(state.get("episodes", []))
        self.best_episode = state.get("best_episode")
        self.initial_task_prompt = state.get("initial_task_prompt", "")
        self.messages = list(state["messages"])

        prev_hw = state.get("hardware_info", "")
        if prev_hw and prev_hw != self.hardware_info:
            self.messages.append(
                {
                    "role": "user",
                    "content": (
                        f"[Host notice: session resumed on new hardware -> {self.hardware_info}. "
                        "Your workspace files and git history are intact.]"
                    ),
                }
            )
            log.info("Resumed session on new hardware: %s -> %s", prev_hw, self.hardware_info)
        else:
            log.info(
                "Resumed session at episode=%d segment=%d turn=%d",
                self.episode_id,
                self.segment_id,
                self.turn_id,
            )
        self._checkpoint()

    def _checkpoint(self) -> None:
        self.trace.save_state(
            {
                "episode_id": self.episode_id,
                "attempt_id": self.attempt_id,
                "submission_id": self.submission_id,
                "last_snapshot_tag": self.last_snapshot_tag,
                "segment_id": self.segment_id,
                "turn_id": self.turn_id,
                "compactions": self.compactions,
                "last_prompt_tokens": self.last_prompt_tokens,
                "edit_elapsed_s": round(self.edit_elapsed_s, 3),
                "session_elapsed_s": round(self.session_elapsed_s, 3),
                "hardware_info": self.hardware_info,
                "best_episode": self.best_episode,
                "episodes": self.episodes,
                "initial_task_prompt": self.initial_task_prompt,
                "messages": self.messages,
            }
        )

    # ------------------------------------------------------------------
    # Compaction (120K trigger / 160K hard ceiling)
    # ------------------------------------------------------------------

    def _trim_messages_for_hard_limit(self) -> None:
        """Drop oldest non-system tool observations if context approaches the hard limit."""
        budget = self.cfg.compact_context_limit_tokens - 4096
        while len(self.messages) > 4 and _estimate_tokens(self.messages) > budget:
            trimmed_any = False
            for idx in range(2, len(self.messages) - 2):
                msg = self.messages[idx]
                content = msg.get("content")
                if msg.get("role") == "tool" and isinstance(content, str) and len(content) > 400:
                    msg["content"] = content[:200] + "\n[... trimmed prior to compaction ...]"
                    trimmed_any = True
                    break
            if not trimmed_any:
                self.messages.pop(2)

    def _apply_compaction(
        self,
        handoff: str,
        *,
        post_compact_observations: list[tuple[str, str]] | None = None,
        post_compact_vision: list[dict[str, Any]] | None = None,
    ) -> None:
        git_status = self.executor.exec("git status --short", timeout_s=15.0)["stdout"]
        recent_commits = self.executor.exec("git log --oneline -n 5 2>/dev/null || true", timeout_s=15.0)["stdout"]
        auth_state = build_authoritative_state_block(
            episode_id=self.episode_id,
            edit_elapsed_s=self.edit_elapsed_s,
            edit_timeout_s=self._current_edit_budget_s(),
            git_status=git_status,
            recent_commits=recent_commits,
            episodes=self.episodes,
            hardware_note=self.hardware_info,
        )

        self.segment_id += 1
        self.compactions += 1
        self.messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self.initial_task_prompt},
            {
                "role": "user",
                "content": f"## Compacted Handoff Summary (Segment {self.segment_id})\n{handoff}\n\n{auth_state}",
            },
        ]
        if post_compact_observations:
            obs_blocks = [f"### {name}\n{text}" for name, text in post_compact_observations]
            self.messages.append(
                {
                    "role": "user",
                    "content": "## Tool Output From Compaction Turn\n"
                    + "\n\n".join(obs_blocks)
                    + self._status_footer(),
                }
            )
        if post_compact_vision:
            self.messages.extend(post_compact_vision)
        self.last_prompt_tokens = 0
        self._checkpoint()
        log.info(
            "Compaction complete -> segment=%d, estimated_tokens=%d",
            self.segment_id,
            _estimate_tokens(self.messages),
        )

    def _maybe_compact(self) -> bool:
        effective_tokens = self.last_prompt_tokens if self.last_prompt_tokens > 0 else _estimate_tokens(self.messages)
        if effective_tokens < self.cfg.compact_trigger_tokens:
            return False

        log.info(
            "Triggering auto-compaction (episode=%d segment=%d tokens=%d trigger=%d)",
            self.episode_id,
            self.segment_id,
            effective_tokens,
            self.cfg.compact_trigger_tokens,
        )
        self._trim_messages_for_hard_limit()

        compact_messages = [*self.messages, {"role": "user", "content": COMPACT_USER_PROMPT}]
        est_prompt = max(self.last_prompt_tokens, _estimate_tokens(compact_messages))
        headroom = self.cfg.compact_context_limit_tokens - est_prompt - 1024
        max_tokens = max(1024, min(self.cfg.compact_max_tokens, headroom))

        self.turn_id += 1
        resp = self.agent_llm.chat(
            messages=compact_messages,
            max_tokens=max_tokens,
            tools=None,
        )
        self.edit_elapsed_s += resp.duration_s
        self.session_elapsed_s += resp.duration_s
        self.trace.append_llm_call(
            {
                "episode_id": self.episode_id,
                "parent_episode_id": self.episode_id - 1 if self.episode_id > 1 else None,
                "segment_id": self.segment_id,
                "turn_id": self.turn_id,
                "call_type": "auto_compact",
                "trainable": True,
                "messages": compact_messages,
                "assistant_message": resp.assistant_message,
                "reasoning_content": resp.reasoning_content,
                "prompt_tokens": resp.prompt_tokens,
                "completion_tokens": resp.completion_tokens,
                "finish_reason": resp.finish_reason,
                "duration_s": resp.duration_s,
                "raw_extra": resp.raw_extra,
            }
        )

        handoff = (resp.content or "").strip() or "(empty summary)"
        self._apply_compaction(handoff)
        return True

    # ------------------------------------------------------------------
    # Tool execution in the editing window
    # ------------------------------------------------------------------

    def _status_footer(self) -> str:
        budget_s = self._current_edit_budget_s()
        rem = max(0.0, budget_s - self.edit_elapsed_s)
        tok_k = (self.last_prompt_tokens if self.last_prompt_tokens > 0 else _estimate_tokens(self.messages)) / 1000.0
        trig_k = self.cfg.compact_trigger_tokens / 1000.0
        footer = (
            f"\n[Episode {self.episode_id} | Edit time: {int(self.edit_elapsed_s)}s / "
            f"{int(budget_s)}s (remaining {int(rem)}s) | "
            f"Context: ~{tok_k:.1f}k / {trig_k:.1f}k]"
        )
        if 0 < rem <= 180:
            footer += (
                "\n[Warning: <3 minutes of edit time left. Finalize your code and call "
                "`submit_and_evaluate` soon, or the host will run the default entry command.]"
            )
        return footer

    def _run_tool(self, name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """Execute one non-submission tool. Returns (tool_text, optional_vision_user_message)."""
        try:
            if name == "bash":
                requested = float(args.get("timeout_s", self.cfg.default_bash_timeout_s))
                rem_edit = max(15.0, self._current_edit_budget_s() - self.edit_elapsed_s)
                timeout_s = min(requested, self.cfg.max_debug_bash_timeout_s, rem_edit)
                res = self.executor.exec(args["command"], timeout_s=timeout_s)
                return format_exec_observation(res, max_chars=self.cfg.max_tool_output_chars), None

            if name == "read_file":
                res = self.executor.read_file(
                    path=args["path"],
                    start_line=int(args.get("start_line", 1)),
                    end_line=int(args["end_line"]) if args.get("end_line") is not None else None,
                )
                header = f"{res['path']} (lines {res['start_line']}-{res['end_line']} of {res['total_lines']})"
                return clean_and_truncate(f"{header}\n{res['content']}", max_chars=self.cfg.max_tool_output_chars), None

            if name == "edit_file":
                res = self.executor.edit_file(args["path"], args["old_str"], args["new_str"])
                return f"Updated {res['path']} ({res['lines']} lines, {res['bytes']} bytes).", None

            if name == "write_file":
                res = self.executor.write_file(args["path"], args["content"])
                return f"Wrote {res['path']} ({res['lines']} lines, {res['bytes']} bytes).", None

            if name == "read_image":
                if not self.cfg.enable_vision:
                    return "Error: read_image is disabled in this session.", None
                res = self.executor.read_image(args["path"])
                vision_msg = {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": f"Attached image `{res['path']}` ({res['width']}x{res['height']}):",
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{res['mime_type']};base64,{res['base64']}"},
                        },
                    ],
                }
                return f"Loaded image {res['path']} ({res['width']}x{res['height']}); attached in next message.", vision_msg

            return f"Error: unknown tool '{name}'.", None
        except (ExecutorError, KeyError, ValueError, TypeError) as exc:
            return f"Tool error ({name}): {exc}", None

    def _run_edit_window(self) -> _SubmissionRequest:
        episode_turns = 0
        budget_s = self._current_edit_budget_s()
        while True:
            if self.edit_elapsed_s >= budget_s:
                log.info(
                    "Episode %d edit budget expired (%.1fs / %.1fs); forcing default submission.",
                    self.episode_id,
                    self.edit_elapsed_s,
                    budget_s,
                )
                return _SubmissionRequest(
                    entry_command=self.cfg.default_entry_command,
                    entry_file=self.cfg.default_entry_file,
                    submission_path=self.cfg.default_submission_path,
                    summary="Forced fallback submission on edit-window timeout.",
                    forced_fallback=True,
                )
            if episode_turns >= self.cfg.max_turns_per_episode:
                log.info("Episode %d hit max_turns_per_episode (%d); forcing default submission.", self.episode_id, episode_turns)
                return _SubmissionRequest(
                    entry_command=self.cfg.default_entry_command,
                    entry_file=self.cfg.default_entry_file,
                    submission_path=self.cfg.default_submission_path,
                    summary="Forced fallback submission on max turns.",
                    forced_fallback=True,
                )

            self._maybe_compact()

            step_start = time.monotonic()
            self.turn_id += 1
            episode_turns += 1
            resp = self.agent_llm.chat(
                messages=self.messages,
                max_tokens=self.cfg.turn_max_tokens,
                tools=self.agent_tools,
                tool_choice="auto",
            )
            self.last_prompt_tokens = resp.prompt_tokens or self.last_prompt_tokens

            self.trace.append_llm_call(
                {
                    "episode_id": self.episode_id,
                    "parent_episode_id": self.episode_id - 1 if self.episode_id > 1 else None,
                    "segment_id": self.segment_id,
                    "turn_id": self.turn_id,
                    "call_type": "agent_turn",
                    "trainable": True,
                    "messages": list(self.messages),
                    "assistant_message": resp.assistant_message,
                    "reasoning_content": resp.reasoning_content,
                    "prompt_tokens": resp.prompt_tokens,
                    "completion_tokens": resp.completion_tokens,
                    "finish_reason": resp.finish_reason,
                    "duration_s": resp.duration_s,
                    "raw_extra": resp.raw_extra,
                }
            )
            self.messages.append(resp.assistant_message)

            if not resp.tool_calls:
                wall_dt = time.monotonic() - step_start
                self.edit_elapsed_s += wall_dt
                self.session_elapsed_s += wall_dt
                if "<tool_call>" in resp.content:
                    nudge = (
                        "Error: your <tool_call> block could not be parsed. Use the exact format:\n"
                        "<tool_call>\n<function=TOOL_NAME>\n<parameter=PARAM_NAME>\nVALUE\n</parameter>\n</function>\n</tool_call>"
                    )
                else:
                    nudge = "Continue using tools to make progress, or call `submit_and_evaluate` when ready."
                self.messages.append({"role": "user", "content": nudge + self._status_footer()})
                self._checkpoint()
                continue

            pending_vision: list[dict[str, Any]] = []
            submission_req: _SubmissionRequest | None = None
            compact_summary: str | None = None
            turn_observations: list[tuple[str, str]] = []
            turn_tool_messages: list[dict[str, Any]] = []

            for tc in resp.tool_calls:
                try:
                    args = json.loads(tc.arguments) if tc.arguments else {}
                except json.JSONDecodeError as exc:
                    err_text = f"Invalid JSON arguments for {tc.name}: {exc}"
                    turn_observations.append((tc.name, err_text))
                    turn_tool_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": err_text + self._status_footer(),
                        }
                    )
                    continue

                if tc.name == "submit_and_evaluate":
                    submission_req = _SubmissionRequest(
                        entry_command=str(args.get("entry_command") or self.cfg.default_entry_command),
                        entry_file=str(args.get("entry_file") or self.cfg.default_entry_file),
                        submission_path=str(args.get("submission_path") or self.cfg.default_submission_path),
                        summary=str(args.get("summary") or ""),
                        forced_fallback=False,
                        tool_call_id=tc.id,
                    )
                    break

                if tc.name == "compact":
                    raw_summary = args.get("summary")
                    if not isinstance(raw_summary, str) or not raw_summary.strip():
                        err_text = "Tool error (compact): `summary` must be a non-empty string."
                        turn_observations.append(("compact", err_text))
                        turn_tool_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": err_text + self._status_footer(),
                            }
                        )
                    else:
                        compact_summary = raw_summary.strip()
                    continue

                obs_text, vision_msg = self._run_tool(tc.name, args)
                turn_observations.append((tc.name, obs_text))
                turn_tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": obs_text + self._status_footer(),
                    }
                )
                if vision_msg is not None:
                    pending_vision.append(vision_msg)

            wall_dt = time.monotonic() - step_start
            self.edit_elapsed_s += wall_dt
            self.session_elapsed_s += wall_dt

            if submission_req is not None:
                self.messages.extend(turn_tool_messages)
                self._checkpoint()
                return submission_req

            if compact_summary is not None:
                log.info(
                    "Agent invoked active compact (episode=%d segment=%d carried_obs=%d)",
                    self.episode_id,
                    self.segment_id,
                    len(turn_observations),
                )
                self._apply_compaction(
                    compact_summary,
                    post_compact_observations=turn_observations,
                    post_compact_vision=pending_vision,
                )
                continue

            self.messages.extend(turn_tool_messages)
            self.messages.extend(pending_vision)
            self._checkpoint()

    # ------------------------------------------------------------------
    # Pre-execution git snapshot, host training, grading, and read-only analysis
    # ------------------------------------------------------------------

    def _snapshot_git_episode(self) -> _GitSnapshot:
        """Snapshot exact source code BEFORE training runs; report failures explicitly."""
        tag = f"ep{self.episode_id:03d}-a{self.attempt_id:02d}"
        prev_tag = self.last_snapshot_tag

        add_res = self.executor.exec("git add -A", timeout_s=60.0)
        if add_res["exit_code"] != 0 or add_res["timed_out"]:
            err = f"git add -A failed (rc={add_res['exit_code']}, timed_out={add_res['timed_out']}): {add_res['stderr'][:400]}"
            log.error("Episode %d attempt %d snapshot error: %s", self.episode_id, self.attempt_id, err)
            return _GitSnapshot(commit=None, diff_stat="", diff_text="", error=err)

        commit_res = self.executor.exec(
            f"(git diff --cached --quiet || git commit -q -m '{tag}') && git tag -f '{tag}' && git rev-parse --short HEAD",
            timeout_s=60.0,
        )
        if commit_res["exit_code"] != 0 or commit_res["timed_out"]:
            err = f"git commit/tag failed (rc={commit_res['exit_code']}, timed_out={commit_res['timed_out']}): {commit_res['stderr'][:400]}"
            log.error("Episode %d attempt %d snapshot error: %s", self.episode_id, self.attempt_id, err)
            return _GitSnapshot(commit=None, diff_stat="", diff_text="", error=err)

        commit = commit_res["stdout"].strip().splitlines()[-1] if commit_res["stdout"].strip() else None
        if prev_tag:
            stat_res = self.executor.exec(
                f"git diff --stat '{prev_tag}' '{tag}' 2>/dev/null || true",
                timeout_s=20.0,
            )
            diff_res = self.executor.exec(
                f"git diff --unified=2 '{prev_tag}' '{tag}' -- '*.py' '*.json' '*.yaml' '*.yml' '*.sh' 2>/dev/null || true",
                timeout_s=20.0,
            )
            diff_stat = stat_res["stdout"]
            diff_text = diff_res["stdout"]
        else:
            diff_stat = self.executor.exec("git show --stat --format='' HEAD 2>/dev/null || true", timeout_s=15.0)["stdout"]
            diff_text = ""
        self.last_snapshot_tag = tag
        return _GitSnapshot(commit=commit, diff_stat=diff_stat, diff_text=diff_text, error=None)

    def _read_entry_source(self, entry_file: str) -> str:
        try:
            res = self.executor.read_file(entry_file, start_line=1, end_line=1000)
            return res["content"]
        except ExecutorError:
            return ""

    def _run_episode_evaluation(self, req: _SubmissionRequest) -> dict[str, Any]:
        eval_start = time.monotonic()
        self.executor.kill_all()

        # Snapshot exact source BEFORE running training so training artifacts cannot pollute git.
        snapshot = self._snapshot_git_episode()
        entry_source = self._read_entry_source(req.entry_file)

        sub_path = (self.working_dir / req.submission_path).resolve()
        if sub_path.is_relative_to(self.working_dir) and sub_path.exists():
            sub_path.unlink(missing_ok=True)

        log.info(
            "Episode %d training handoff: `%s` (timeout=%ds, forced=%s, commit=%s)",
            self.episode_id,
            req.entry_command,
            int(self.cfg.train_timeout_s),
            req.forced_fallback,
            snapshot.commit or "FAILED",
        )
        train_res = self.executor.exec(req.entry_command, timeout_s=self.cfg.train_timeout_s)
        exec_ok = train_res["exit_code"] == 0 and not train_res["timed_out"]
        train_log = format_exec_observation(train_res, max_chars=24_000)

        ep_results_dir = self.output_dir / "episodes" / f"ep_{self.episode_id:03d}_a{self.attempt_id:02d}"
        grade = self.grader.grade(
            submission_path=sub_path,
            results_output_dir=ep_results_dir,
            exec_ok=exec_ok,
        )

        # Clean submission file after grading so the next episode cannot reuse it.
        if sub_path.is_relative_to(self.working_dir) and sub_path.exists():
            sub_path.unlink(missing_ok=True)

        # Skip read-only Analysis on execution failure and return error/logs directly to the Agent.
        if not exec_ok:
            analysis = AnalysisResult(
                is_bug=True,
                summary=(
                    f"Execution failed (exit_code={train_res['exit_code']}, timed_out={train_res['timed_out']}); "
                    "read-only audit skipped. Fix the runtime error in the training log below."
                ),
                metric=None,
                turns_used=0,
                skipped=True,
            )
        else:
            analysis = run_readonly_analysis(
                analysis_llm=self.analysis_llm,
                executor=self.executor,
                cfg=self.cfg,
                task_description=self.grader.task_description,
                entry_command=req.entry_command,
                entry_file=req.entry_file,
                entry_source=entry_source,
                git_diff_stat=snapshot.diff_stat,
                git_diff=snapshot.diff_text,
                train_output=train_log,
                warmup_feedback=grade.warmup_feedback,
            )
            for call in analysis.calls:
                self.trace.append_llm_call(
                    {
                        "episode_id": self.episode_id,
                        "attempt_id": self.attempt_id,
                        "parent_episode_id": self.episode_id - 1 if self.episode_id > 1 else None,
                        "segment_id": self.segment_id,
                        "turn_id": call["turn"],
                        "call_type": "analysis",
                        "trainable": False,
                        "messages": call["messages"],
                        "assistant_message": call["assistant_message"],
                        "reasoning_content": call["reasoning_content"],
                        "prompt_tokens": call["prompt_tokens"],
                        "completion_tokens": call["completion_tokens"],
                        "finish_reason": call["finish_reason"],
                        "duration_s": call["duration_s"],
                        "raw_extra": call["raw_extra"],
                    }
                )

        passed = bool(exec_ok and grade.valid_submission and not analysis.is_bug)
        if passed and snapshot.commit:
            self.executor.exec(f"git tag -f 'episode-{self.episode_id:03d}' '{snapshot.commit}'", timeout_s=15.0)
        self.submission_id += 1
        self.session_elapsed_s += time.monotonic() - eval_start

        ep_record = {
            "submission_id": self.submission_id,
            "episode_id": self.episode_id,
            "attempt_id": self.attempt_id,
            "parent_episode_id": self.episode_id - 1 if self.episode_id > 1 else None,
            "git_commit": snapshot.commit,
            "git_error": snapshot.error,
            "entry_command": req.entry_command,
            "entry_file": req.entry_file,
            "submission_path": req.submission_path,
            "agent_summary": req.summary,
            "forced_fallback": req.forced_fallback,
            "edit_duration_s": round(self.edit_elapsed_s, 3),
            "train_exit_code": train_res["exit_code"],
            "train_timed_out": train_res["timed_out"],
            "train_duration_s": train_res["duration_s"],
            "valid_submission": grade.valid_submission,
            "is_bug": analysis.is_bug,
            "passed": passed,
            "cv_metric": analysis.metric,
            "warmup_score": grade.warmup_score,
            "test_score": grade.test_score,
            "analysis_skipped": analysis.skipped,
            "analysis_summary": analysis.summary,
            "analysis_turns": analysis.turns_used,
            "analysis_wall_s": analysis.wall_duration_s,
            "analysis_effective_s": analysis.effective_duration_s,
            "grading_report": grade.report,
        }
        self.trace.append_episode(ep_record)

        public_ep = {
            "submission_id": ep_record["submission_id"],
            "episode_id": ep_record["episode_id"],
            "attempt_id": ep_record["attempt_id"],
            "git_commit": snapshot.commit,
            "entry_command": req.entry_command,
            "forced_fallback": req.forced_fallback,
            "valid_submission": grade.valid_submission,
            "is_bug": analysis.is_bug,
            "passed": passed,
            "cv_metric": analysis.metric,
            "warmup_score": grade.warmup_score,
            "train_duration_s": train_res["duration_s"],
        }
        self.episodes.append(public_ep)
        self._update_best_episode(public_ep)

        verdict = "PASSED" if passed else "REJECTED (fix required)"
        feedback_lines = [
            f"## Episode {self.episode_id} Evaluation Result: {verdict}",
            f"- Command: `{req.entry_command}` (forced_fallback={req.forced_fallback})",
            f"- Training execution: exit_code={train_res['exit_code']}, timed_out={train_res['timed_out']}, duration={train_res['duration_s']}s",
            f"- Submission valid: {grade.valid_submission}",
            f"- Independent warmup feedback: {json.dumps(grade.warmup_feedback, ensure_ascii=False)}",
            f"- Independent read-only audit: skipped={analysis.skipped}, is_bug={analysis.is_bug}, extracted_cv_metric={analysis.metric}",
            f"- Audit summary: {analysis.summary}",
            "",
            "### Training Output (truncated)",
            clean_and_truncate(train_log, max_chars=self.cfg.max_tool_output_chars),
        ]
        if not passed:
            feedback_lines.append(
                "\nAction required: This submission did NOT pass acceptance. Diagnose and fix the root cause "
                "reported above before attempting unrelated new ideas."
            )
        else:
            next_edit_min = int(round(self.cfg.episode_edit_timeout_s / 60))
            feedback_lines.append(
                f"\nEpisode {self.episode_id} passed. You are now in Episode {self.episode_id + 1} with a fresh "
                f"{next_edit_min}-minute edit window. Plan your next high-leverage improvement."
            )

        feedback_text = "\n".join(feedback_lines)
        if req.tool_call_id is not None:
            self.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": req.tool_call_id,
                    "content": feedback_text,
                }
            )
        else:
            self.messages.append({"role": "user", "content": feedback_text})

        log.info(
            "Episode %d finished | passed=%s valid=%s is_bug=%s skipped_audit=%s cv=%s warmup=%s test=%s commit=%s",
            self.episode_id,
            passed,
            grade.valid_submission,
            analysis.is_bug,
            analysis.skipped,
            analysis.metric,
            grade.warmup_score,
            grade.test_score,
            snapshot.commit,
        )
        return ep_record

    def _update_best_episode(self, public_ep: dict[str, Any]) -> None:
        if not public_ep["passed"] or public_ep["cv_metric"] is None:
            return
        if self.best_episode is None or self.best_episode.get("cv_metric") is None:
            self.best_episode = public_ep
            return
        cur = float(public_ep["cv_metric"])
        best = float(self.best_episode["cv_metric"])
        if (cur < best) if self.grader.lower_is_better else (cur > best):
            self.best_episode = public_ep

    def run(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        while (
            self.episode_id <= self.cfg.max_episodes
            and self.session_elapsed_s < self.cfg.session_timeout_s
        ):
            req = self._run_edit_window()
            ep_record = self._run_episode_evaluation(req)
            results.append(ep_record)
            if ep_record["passed"]:
                self.episode_id += 1
                self.attempt_id = 1
            else:
                self.attempt_id += 1
            self.edit_elapsed_s = 0.0
            self._checkpoint()
        return results

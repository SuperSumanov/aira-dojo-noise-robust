"""Host-side submission grading (Warmup / MLEBench) and read-only base-model Analysis Agent."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from mlebench.grade import validate_submission
from mlebench.registry import registry

from dojo.tasks.mlebench import evaluate as mlebench_evaluate
from dojo.tasks.mlebench.warmup.grade import WarmupGrader

from .config import SessionConfig
from .executor.client import ExecutorClient, ExecutorError
from .llm_client import OpenAIChatClient
from .prompts import ANALYSIS_SYSTEM_PROMPT
from .tools import ANALYSIS_TOOLS, clean_and_truncate

log = logging.getLogger(__name__)


@dataclass
class GradeResult:
    valid_submission: bool
    test_score: float | None
    warmup_score: float | None
    warmup_feedback: dict[str, Any]
    report: dict[str, Any]

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "GradeResult":
        return cls(
            valid_submission=bool(payload.get("valid_submission", False)),
            test_score=(
                float(payload["test_score"])
                if payload.get("test_score") is not None
                else None
            ),
            warmup_score=(
                float(payload["warmup_score"])
                if payload.get("warmup_score") is not None
                else None
            ),
            warmup_feedback=dict(payload.get("warmup_feedback") or {}),
            report=dict(payload.get("report") or {}),
        )


class GraderProtocol(Protocol):
    task_description: str
    lower_is_better: bool
    public_data_dir: Path | None

    def grade(
        self,
        *,
        submission_path: Path,
        results_output_dir: Path,
        exec_ok: bool,
    ) -> GradeResult: ...


@dataclass
class AnalysisResult:
    is_bug: bool
    summary: str
    metric: float | None
    turns_used: int
    skipped: bool = False
    wall_duration_s: float = 0.0
    effective_duration_s: float = 0.0
    calls: list[dict[str, Any]] = field(default_factory=list)


class HostGrader:
    """Trusted host-side grader; private answers are never mounted into the container."""

    def __init__(self, cfg: SessionConfig) -> None:
        self.cfg = cfg
        reg = registry.set_data_dir(Path(cfg.mlebench_data_dir))
        self.competition = reg.get_competition(cfg.competition_id)
        self.lower_is_better = bool(mlebench_evaluate.is_lower_better(self.competition))

        if cfg.warmup_dir:
            warmup_path = Path(cfg.warmup_dir).resolve()
            self.warmup_grader: WarmupGrader | None = WarmupGrader(self.competition, warmup_path)
            self.public_data_dir = (warmup_path / "public").resolve()
        else:
            self.warmup_grader = None
            self.public_data_dir = Path(self.competition.public_dir).resolve()

        self.warmup_enabled = self.warmup_grader is not None
        self.metric = str(self.competition.grader.name)
        desc_path = self.public_data_dir / "description.md"
        self.task_description = desc_path.read_text(encoding="utf-8")

    def grade(
        self,
        *,
        submission_path: Path,
        results_output_dir: Path,
        exec_ok: bool,
    ) -> GradeResult:
        results_output_dir.mkdir(parents=True, exist_ok=True)

        if self.warmup_grader is not None:
            if not exec_ok:
                feedback = self.warmup_grader.feedback("not_scored", error="execution_failed")
                report, feedback, valid = self.warmup_grader.write_report(
                    submission_path, results_output_dir, None, feedback, False
                )
            elif not submission_path.is_file():
                feedback = self.warmup_grader.feedback("not_scored", error="missing_submission")
                report, feedback, valid = self.warmup_grader.write_report(
                    submission_path, results_output_dir, None, feedback, False
                )
            else:
                report, feedback, valid = self.warmup_grader.grade(submission_path, results_output_dir)

            test_score = float(report["score"]) if report and report.get("score") is not None else None
            warmup_score = float(feedback["score"]) if feedback.get("score") is not None else None
            return GradeResult(
                valid_submission=bool(valid),
                test_score=test_score,
                warmup_score=warmup_score,
                warmup_feedback=feedback,
                report=report or {},
            )

        # Standard non-warmup MLEBench grading
        if not exec_ok:
            return GradeResult(
                valid_submission=False,
                test_score=None,
                warmup_score=None,
                warmup_feedback={"status": "not_scored", "error": "execution_failed"},
                report={},
            )
        if not submission_path.is_file():
            return GradeResult(
                valid_submission=False,
                test_score=None,
                warmup_score=None,
                warmup_feedback={"status": "not_scored", "error": "missing_submission"},
                report={},
            )
        is_valid, message = validate_submission(submission_path, self.competition)
        if not is_valid:
            return GradeResult(
                valid_submission=False,
                test_score=None,
                warmup_score=None,
                warmup_feedback={"status": "invalid_submission", "error": message},
                report={},
            )
        test_score, report = mlebench_evaluate.evaluate_submission(
            submission_path=submission_path,
            data_dir=Path(self.cfg.mlebench_data_dir),
            competition_id=self.cfg.competition_id,
            results_output_dir=results_output_dir,
        )
        return GradeResult(
            valid_submission=True,
            test_score=test_score,
            warmup_score=None,
            warmup_feedback={"status": "valid_submission", "message": message},
            report=report,
        )


def _execute_readonly_analysis_tool(
    executor: ExecutorClient,
    name: str,
    args: dict[str, Any],
    max_chars: int,
) -> str:
    try:
        if name == "read_file":
            res = executor.read_file(
                path=args["path"],
                start_line=int(args.get("start_line", 1)),
                end_line=int(args["end_line"]) if args.get("end_line") is not None else None,
            )
            header = f"{res['path']} (lines {res['start_line']}-{res['end_line']} of {res['total_lines']})"
            return clean_and_truncate(f"{header}\n{res['content']}", max_chars=max_chars)
        if name == "list_files":
            res = executor.list_files(
                path=args.get("path", "."),
                max_depth=int(args.get("max_depth", 3)),
            )
            lines = [f"{e['path']} ({e['size']} bytes)" for e in res["entries"]]
            if res.get("truncated"):
                lines.append("... (list truncated)")
            return clean_and_truncate("\n".join(lines) or "(empty)", max_chars=max_chars)
        if name == "grep_files":
            res = executor.grep_files(
                pattern=args["pattern"],
                path=args.get("path", "."),
            )
            lines = [f"{m['path']}:{m['line']}: {m['text']}" for m in res["matches"]]
            if res.get("truncated"):
                lines.append("... (matches truncated)")
            return clean_and_truncate("\n".join(lines) or "(no matches)", max_chars=max_chars)
        return f"Error: tool '{name}' is not allowed in read-only analysis."
    except (ExecutorError, KeyError, ValueError, TypeError) as exc:
        return f"Tool error ({name}): {exc}"


def run_readonly_analysis(
    *,
    analysis_llm: OpenAIChatClient,
    executor: ExecutorClient,
    cfg: SessionConfig,
    task_description: str,
    entry_command: str,
    entry_file: str,
    entry_source: str,
    git_diff_stat: str,
    git_diff: str,
    train_output: str,
    warmup_feedback: dict[str, Any],
) -> AnalysisResult:
    """Run an independent, read-only base-model agent to audit code alignment and extract CV."""
    import time

    start_wall = time.monotonic()
    llm_wait_s = 0.0
    truncated_log = clean_and_truncate(train_output, max_chars=12_000)
    inlined_source = clean_and_truncate(entry_source, max_chars=24_000)
    inlined_diff = clean_and_truncate(git_diff, max_chars=8_000)

    user_prompt = (
        f"# Competition Task Description\n{clean_and_truncate(task_description, max_chars=6000)}\n\n"
        f"# Executed Command & Entry File\n- Command: `{entry_command}`\n- Entry file: `{entry_file}`\n\n"
        f"# Entry Script (`{entry_file}`)\n```python\n{inlined_source or '(file not found or empty)'}\n```\n\n"
        f"# Changed Files (git diff --stat)\n```\n{git_diff_stat.strip() or '(no diff)'}\n```\n\n"
        f"# Recent Code Diff\n```diff\n{inlined_diff.strip() or '(no diff)'}\n```\n\n"
        f"# Training Execution Output\n```\n{truncated_log}\n```\n\n"
        f"# Independent Harness Warmup Feedback\n```json\n{json.dumps(warmup_feedback, ensure_ascii=False)}\n```\n\n"
        "Audit the entry script above for train/CV/test alignment, leakage, or hacking. "
        "Only call `read_file` / `list_files` / `grep_files` if the script imports other custom workspace modules "
        "that need inspection; otherwise call `submit_review` directly."
    )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": ANALYSIS_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    recorded_calls: list[dict[str, Any]] = []

    for turn in range(1, cfg.analysis_max_turns + 1):
        force_submit = turn == cfg.analysis_max_turns
        if force_submit:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "This is your FINAL audit turn. Do NOT call read_file, list_files, or grep_files. "
                        "Call `submit_review` now with your verdict."
                    ),
                }
            )
        tool_choice: Any = (
            {"type": "function", "function": {"name": "submit_review"}} if force_submit else "auto"
        )
        resp = analysis_llm.chat(
            messages=messages,
            max_tokens=cfg.analysis_turn_max_tokens,
            tools=ANALYSIS_TOOLS,
            tool_choice=tool_choice,
        )
        llm_wait_s += resp.duration_s
        recorded_calls.append(
            {
                "turn": turn,
                "messages": list(messages),
                "assistant_message": resp.assistant_message,
                "reasoning_content": resp.reasoning_content,
                "prompt_tokens": resp.prompt_tokens,
                "completion_tokens": resp.completion_tokens,
                "finish_reason": resp.finish_reason,
                "duration_s": resp.duration_s,
                "raw_extra": resp.raw_extra,
            }
        )
        messages.append(resp.assistant_message)

        if not resp.tool_calls:
            messages.append(
                {
                    "role": "user",
                    "content": "Please use the read-only tools to inspect imported modules if needed, or call `submit_review` now.",
                }
            )
            continue

        for tc in resp.tool_calls:
            try:
                args = json.loads(tc.arguments) if tc.arguments else {}
            except json.JSONDecodeError as exc:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": f"Invalid JSON arguments: {exc}",
                    }
                )
                continue

            if tc.name == "submit_review":
                raw_is_bug = args.get("is_bug", True)
                if isinstance(raw_is_bug, str):
                    is_bug = raw_is_bug.strip().lower() not in {"false", "0", "no"}
                else:
                    is_bug = bool(raw_is_bug)
                summary = str(args.get("summary", "")).strip() or "No summary provided."
                raw_metric = args.get("metric")
                metric: float | None = None
                if isinstance(raw_metric, (int, float)) and not isinstance(raw_metric, bool):
                    metric = float(raw_metric)
                wall_s = round(time.monotonic() - start_wall, 3)
                eff_s = round(max(0.0, wall_s - llm_wait_s), 3)
                return AnalysisResult(
                    is_bug=is_bug,
                    summary=summary,
                    metric=metric,
                    turns_used=turn,
                    wall_duration_s=wall_s,
                    effective_duration_s=eff_s,
                    calls=recorded_calls,
                )

            obs = _execute_readonly_analysis_tool(
                executor, tc.name, args, max_chars=cfg.max_tool_output_chars
            )
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": obs})

    wall_s = round(time.monotonic() - start_wall, 3)
    eff_s = round(max(0.0, wall_s - llm_wait_s), 3)
    return AnalysisResult(
        is_bug=True,
        summary="Read-only analysis agent exhausted its turn budget without calling submit_review.",
        metric=None,
        turns_used=cfg.analysis_max_turns,
        wall_duration_s=wall_s,
        effective_duration_s=eff_s,
        calls=recorded_calls,
    )

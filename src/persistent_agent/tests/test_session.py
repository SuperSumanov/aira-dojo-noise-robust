"""End-to-end unit tests for PersistentSession with Mock LLM and LocalDaemonExecutor."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from persistent_agent.src.config import SessionConfig
from persistent_agent.src.evaluation import GradeResult
from persistent_agent.src.executor import LocalDaemonExecutor
from persistent_agent.src.llm_client import LLMResponse, ToolCall
from persistent_agent.src.session import PersistentSession


class FakeGrader:
    lower_is_better = False
    task_description = "Synthetic QA task. Write submission.csv with id,PredictionString."

    def __init__(self, scores: list[tuple[bool, float | None, float | None]]) -> None:
        self._scores = list(scores)

    def grade(self, *, submission_path: Path, results_output_dir: Path, exec_ok: bool) -> GradeResult:
        if not exec_ok or not submission_path.is_file():
            return GradeResult(
                valid_submission=False,
                test_score=None,
                warmup_score=None,
                warmup_feedback={"status": "not_scored", "error": "missing_or_failed"},
                report={},
            )
        valid, warmup, test = self._scores.pop(0)
        return GradeResult(
            valid_submission=valid,
            test_score=test,
            warmup_score=warmup,
            warmup_feedback={"status": "scored" if valid else "invalid_submission", "score": warmup},
            report={"score": test, "valid_submission": valid},
        )


class ScriptedLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def chat(self, *, messages, max_tokens, tools=None, tool_choice=None, **kwargs) -> LLMResponse:
        self.calls.append({"messages": list(messages), "max_tokens": max_tokens, "tools": tools})
        return self._responses.pop(0)


def _resp(
    content: str = "",
    tool_calls: list[tuple[str, dict[str, Any]]] | None = None,
    prompt_tokens: int = 500,
    completion_tokens: int = 50,
) -> LLMResponse:
    tcs = []
    raw_tcs = []
    for idx, (name, args) in enumerate(tool_calls or []):
        tid = f"call_{idx}"
        arg_str = json.dumps(args)
        tcs.append(ToolCall(id=tid, name=name, arguments=arg_str))
        raw_tcs.append({"id": tid, "type": "function", "function": {"name": name, "arguments": arg_str}})
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if raw_tcs:
        msg["tool_calls"] = raw_tcs
    return LLMResponse(
        content=content,
        reasoning_content=None,
        tool_calls=tcs,
        finish_reason="stop",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        assistant_message=msg,
        duration_s=0.05,
    )


def test_session_full_loop_compact_analysis_and_resume(tmp_path: Path):
    output_dir = tmp_path / "run"
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True)

    cfg = SessionConfig(
        output_dir=str(output_dir),
        max_episodes=2,
        compact_trigger_tokens=1500,
        compact_context_limit_tokens=4000,
        episode_edit_timeout_s=600.0,
        enable_vision=False,
    )

    good_script = (
        "from pathlib import Path\n"
        "Path('submission.csv').write_text('id,PredictionString\\n1,hello\\n')\n"
        "print('OOF CV: 0.62')\n"
    )

    # Episode 1: write_file -> high prompt_tokens triggers compact -> submit_and_evaluate (rejected by analysis)
    agent_llm_part1 = ScriptedLLM(
        [
            _resp(
                "Writing initial solution.",
                [("write_file", {"path": "solution.py", "content": good_script})],
                prompt_tokens=1600,  # exceeds compact_trigger_tokens=1500
            ),
            # Compact call
            _resp("Handoff: wrote solution.py, ready to submit.", prompt_tokens=1300),
            # Submit Episode 1 Attempt 1 (rejected by analysis -> stays on episode 1)
            _resp(
                "Submitting ep 1 attempt 1.",
                [("submit_and_evaluate", {"entry_command": "python3 solution.py", "entry_file": "solution.py"})],
                prompt_tokens=400,
            ),
            # Submit Episode 1 Attempt 2 (passes -> advances to episode 2)
            _resp(
                "Submitting ep 1 attempt 2.",
                [("submit_and_evaluate", {"entry_command": "python3 solution.py", "entry_file": "solution.py"})],
                prompt_tokens=450,
            ),
        ]
    )
    # Analysis agent rejects attempt 1, then approves attempt 2.
    analysis_llm_part1 = ScriptedLLM(
        [
            _resp("", [("read_file", {"path": "solution.py"})]),
            _resp("", [("submit_review", {"is_bug": True, "summary": "Missing CV split.", "metric": None})]),
            _resp("", [("submit_review", {"is_bug": False, "summary": "Fixed CV split.", "metric": 0.60})]),
        ]
    )
    grader_part1 = FakeGrader([(True, 0.55, 0.58), (True, 0.59, 0.61)])

    # Run until 1 passing episode completes (takes 2 attempts), then resume for Episode 2.
    cfg.max_episodes = 1
    with LocalDaemonExecutor(working_dir=work_dir) as ex:
        session1 = PersistentSession(
            cfg=cfg,
            executor=ex,
            agent_llm=agent_llm_part1,
            analysis_llm=analysis_llm_part1,
            grader=grader_part1,
            working_dir=work_dir,
            output_dir=output_dir,
            resume=False,
        )
        res1 = session1.run()

    assert len(res1) == 2
    assert res1[0]["episode_id"] == 1 and res1[0]["attempt_id"] == 1 and res1[0]["passed"] is False
    assert res1[1]["episode_id"] == 1 and res1[1]["attempt_id"] == 2 and res1[1]["passed"] is True
    assert res1[0]["test_score"] == pytest.approx(0.58)
    assert session1.episode_id == 2
    assert session1.attempt_id == 1
    assert session1.compactions == 1
    assert session1.segment_id == 1

    # Verify hidden test_score is NEVER leaked into agent messages or session_state.json.
    state = json.loads((output_dir / "session_state.json").read_text(encoding="utf-8"))
    assert "0.58" not in json.dumps(state["messages"])

    # Simulate hardware change and resume for Episode 2 (edit timeout triggers forced fallback).
    state["hardware_info"] = "GPU: NVIDIA GeForce RTX 2080 Ti | CPUs: 4 | RAM: 32Gi"
    (output_dir / "session_state.json").write_text(json.dumps(state), encoding="utf-8")

    cfg.max_episodes = 2
    cfg.episode_edit_timeout_s = 0.0  # force immediate fallback on episode 2
    cfg.default_entry_command = "python3 solution.py"

    agent_llm_part2 = ScriptedLLM([])
    analysis_llm_part2 = ScriptedLLM(
        [
            _resp("", [("submit_review", {"is_bug": False, "summary": "Aligned CV and test.", "metric": 0.62})]),
        ]
    )
    grader_part2 = FakeGrader([(True, 0.61, 0.64)])

    with LocalDaemonExecutor(working_dir=work_dir) as ex:
        session2 = PersistentSession(
            cfg=cfg,
            executor=ex,
            agent_llm=agent_llm_part2,
            analysis_llm=analysis_llm_part2,
            grader=grader_part2,
            working_dir=work_dir,
            output_dir=output_dir,
            resume=True,
        )
        res2 = session2.run()

    assert len(res2) == 1
    assert res2[0]["episode_id"] == 2
    assert res2[0]["attempt_id"] == 1
    assert res2[0]["forced_fallback"] is True
    assert res2[0]["passed"] is True
    assert res2[0]["cv_metric"] == pytest.approx(0.62)
    assert res2[0]["test_score"] == pytest.approx(0.64)
    assert session2.best_episode is not None
    assert session2.best_episode["episode_id"] == 2

    # Check JSONL traces
    llm_rows = [json.loads(l) for l in (output_dir / "llm_calls.jsonl").read_text().splitlines()]
    ep_rows = [json.loads(l) for l in (output_dir / "episodes.jsonl").read_text().splitlines()]
    assert len(ep_rows) == 3
    assert ep_rows[0]["git_commit"] is not None
    assert ep_rows[0]["git_error"] is None
    assert any(r["call_type"] == "auto_compact" and r["trainable"] is True for r in llm_rows)
    analysis_rows = [r for r in llm_rows if r["call_type"] == "analysis"]
    assert analysis_rows and all(r["trainable"] is False and len(r["messages"]) >= 2 for r in analysis_rows)
    # Verify entry_file source was inlined into the analysis prompt.
    assert "OOF CV: 0.62" in analysis_llm_part1.calls[0]["messages"][1]["content"]


def test_execution_failure_skips_analysis_and_ignores_hf_cache(tmp_path: Path):
    output_dir = tmp_path / "run_fail"
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True)

    cfg = SessionConfig(
        output_dir=str(output_dir),
        max_episodes=1,
        cold_start_edit_timeout_s=600.0,
        enable_vision=False,
    )

    bad_script = "raise RuntimeError('boom')\n"
    fixed_script = (
        "from pathlib import Path\n"
        "Path('submission.csv').write_text('id,PredictionString\\n1,ok\\n')\n"
        "print('OOF CV: 0.51')\n"
    )
    agent_llm = ScriptedLLM(
        [
            _resp("Creating failing script.", [("write_file", {"path": "solution.py", "content": bad_script})]),
            _resp("Submitting failing script.", [("submit_and_evaluate", {"entry_command": "python3 solution.py"})]),
            _resp("Fixing script.", [("write_file", {"path": "solution.py", "content": fixed_script})]),
            _resp("Submitting fixed script.", [("submit_and_evaluate", {"entry_command": "python3 solution.py"})]),
        ]
    )
    # Analysis LLM must NOT be called on Attempt 1 (execution failure), only on Attempt 2 (success).
    analysis_llm = ScriptedLLM(
        [
            _resp("", [("submit_review", {"is_bug": False, "summary": "Clean run.", "metric": 0.51})]),
        ]
    )
    grader = FakeGrader([(True, 0.50, 0.52)])

    with LocalDaemonExecutor(working_dir=work_dir) as ex:
        # Simulate a large .hf/ cache directory that must be ignored by git snapshot.
        (work_dir / ".hf").mkdir(exist_ok=True)
        (work_dir / ".hf" / "weights.bin").write_bytes(b"\x00" * 1024)

        session = PersistentSession(
            cfg=cfg,
            executor=ex,
            agent_llm=agent_llm,
            analysis_llm=analysis_llm,
            grader=grader,
            working_dir=work_dir,
            output_dir=output_dir,
            resume=False,
        )
        res = session.run()
        tracked = ex.exec("git ls-files")["stdout"]

    assert len(res) == 2
    assert res[0]["episode_id"] == 1 and res[0]["attempt_id"] == 1
    assert res[0]["passed"] is False
    assert res[0]["analysis_skipped"] is True
    assert res[0]["analysis_turns"] == 0
    assert res[1]["episode_id"] == 1 and res[1]["attempt_id"] == 2
    assert res[1]["passed"] is True
    assert len(analysis_llm.calls) == 1
    assert res[0]["git_commit"] is not None
    assert "solution.py" in tracked
    assert ".hf/weights.bin" not in tracked


def test_active_compact_tool_validation_and_same_turn_tool_carryover(tmp_path: Path):
    output_dir = tmp_path / "run_active_compact"
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True)

    cfg = SessionConfig(
        output_dir=str(output_dir),
        max_episodes=1,
        cold_start_edit_timeout_s=600.0,
        compact_trigger_tokens=100_000,
        enable_vision=False,
    )

    script = (
        "from pathlib import Path\n"
        "Path('submission.csv').write_text('id,PredictionString\\n1,ok\\n')\n"
        "print('OOF CV: 0.70')\n"
    )
    agent_llm = ScriptedLLM(
        [
            # Empty summary should fail without compacting.
            _resp("Trying empty compact.", [("compact", {"summary": "   "})]),
            # Same-turn write_file + valid compact should execute write_file and carry its result into segment 1.
            _resp(
                "Writing solution and compacting.",
                [
                    ("write_file", {"path": "solution.py", "content": script}),
                    ("compact", {"summary": "Pivoting cleanly after writing solution.py."}),
                ],
            ),
            # Submit in segment 1.
            _resp("Submitting.", [("submit_and_evaluate", {"entry_command": "python3 solution.py"})]),
        ]
    )
    analysis_llm = ScriptedLLM(
        [
            _resp("", [("submit_review", {"is_bug": False, "summary": "Good.", "metric": 0.70})]),
        ]
    )
    grader = FakeGrader([(True, 0.69, 0.71)])

    with LocalDaemonExecutor(working_dir=work_dir) as ex:
        session = PersistentSession(
            cfg=cfg,
            executor=ex,
            agent_llm=agent_llm,
            analysis_llm=analysis_llm,
            grader=grader,
            working_dir=work_dir,
            output_dir=output_dir,
            resume=False,
        )
        res = session.run()

    assert len(res) == 1 and res[0]["passed"] is True
    assert session.compactions == 1
    assert session.segment_id == 1

    # Turn 2 (after rejected empty compact) still in segment 0 with error message.
    turn2_msgs = agent_llm.calls[1]["messages"]
    assert any("summary` must be a non-empty string" in str(m.get("content", "")) for m in turn2_msgs)

    # Turn 3 (after valid active compact) is in segment 1 with handoff summary AND write_file output carried over.
    turn3_msgs = agent_llm.calls[2]["messages"]
    assert len(turn3_msgs) == 4
    assert "Pivoting cleanly after writing solution.py." in turn3_msgs[2]["content"]
    assert "Tool Output From Compaction Turn" in turn3_msgs[3]["content"]
    assert "Wrote solution.py" in turn3_msgs[3]["content"]
    assert (work_dir / "solution.py").is_file()

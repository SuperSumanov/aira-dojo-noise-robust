"""Tests for the external HTTP grader service and client."""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest

from persistent_agent.src.config import SessionConfig
from persistent_agent.src.evaluation import GradeResult
from persistent_agent.src.grader_server import GraderService, build_server
from persistent_agent.src.remote_grader import RemoteGrader, RemoteGraderError


@dataclass
class _Competition:
    id: str = "unit-task"


class _FakeHostGrader:
    def __init__(self) -> None:
        self.competition = _Competition()
        self.task_description = "Write submission.csv with columns id,score."
        self.lower_is_better = False
        self.warmup_enabled = True
        self.warmup_grader = object()
        self.metric = "accuracy"

    def grade(
        self,
        *,
        submission_path: Path,
        results_output_dir: Path,
        exec_ok: bool,
    ) -> GradeResult:
        results_output_dir.mkdir(parents=True, exist_ok=True)
        if not exec_ok:
            return GradeResult(False, None, None, {"status": "not_scored", "error": "execution_failed"}, {})
        if not submission_path.is_file():
            return GradeResult(False, None, None, {"status": "not_scored", "error": "missing_submission"}, {})
        text = submission_path.read_text(encoding="utf-8")
        valid = text.startswith("id,score")
        feedback = {"status": "scored" if valid else "invalid_submission", "score": 0.7 if valid else None}
        report = {"score": 0.8, "valid_submission": valid} if valid else {}
        return GradeResult(valid, 0.8 if valid else None, 0.7 if valid else None, feedback, report)


@contextmanager
def _running_service(tmp_path: Path) -> Iterator[tuple[str, str, Path]]:
    token = "unit-test-token"
    audit_path = tmp_path / "audit.jsonl"
    service = GraderService(_FakeHostGrader(), audit_log=audit_path)
    server = build_server("127.0.0.1", 0, service, token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", token, audit_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _config(url: str, token: str) -> SessionConfig:
    return SessionConfig(
        competition_id="unit-task",
        grader_backend="remote",
        grader_url=url,
        grader_api_key=token,
        grader_timeout_s=10.0,
    )


def test_remote_grader_metadata_and_streaming_grade(tmp_path: Path):
    public = tmp_path / "public"
    public.mkdir()
    submission = tmp_path / "submission.csv"
    submission.write_text("id,score\n1,0.5\n", encoding="utf-8")
    results = tmp_path / "episode"

    with _running_service(tmp_path) as (url, token, audit_path):
        grader = RemoteGrader(_config(url, token), public_data_dir=public)
        assert grader.task_description.startswith("Write submission.csv")
        assert grader.lower_is_better is False
        assert grader.warmup_enabled is True

        result = grader.grade(
            submission_path=submission,
            results_output_dir=results,
            exec_ok=True,
        )
        assert result.valid_submission is True
        assert result.test_score == pytest.approx(0.8)
        assert result.warmup_score == pytest.approx(0.7)
        assert json.loads((results / "grading_report.json").read_text())["score"] == pytest.approx(0.8)
        assert json.loads((results / "warmup_report.json").read_text())["score"] == pytest.approx(0.7)

        audit = json.loads(audit_path.read_text().splitlines()[0])
        assert audit["submission_bytes"] == submission.stat().st_size
        assert audit["submission_sha256"] == hashlib.sha256(submission.read_bytes()).hexdigest()
        assert audit["valid_submission"] is True


def test_remote_grader_missing_failed_and_auth_errors(tmp_path: Path):
    with _running_service(tmp_path) as (url, token, _):
        grader = RemoteGrader(_config(url, token))
        missing = grader.grade(
            submission_path=tmp_path / "does-not-exist.csv",
            results_output_dir=tmp_path / "missing",
            exec_ok=True,
        )
        assert missing.valid_submission is False
        assert missing.warmup_feedback["error"] == "missing_submission"

        submission = tmp_path / "submission.csv"
        submission.write_text("id,score\n1,0.5\n", encoding="utf-8")
        failed = grader.grade(
            submission_path=submission,
            results_output_dir=tmp_path / "failed",
            exec_ok=False,
        )
        assert failed.valid_submission is False
        assert failed.warmup_feedback["error"] == "execution_failed"

        with pytest.raises(RemoteGraderError, match="401"):
            RemoteGrader(_config(url, "wrong-token"))

        wrong_task = _config(url, token)
        wrong_task.competition_id = "other-task"
        with pytest.raises(RemoteGraderError, match="serves 'unit-task'"):
            RemoteGrader(wrong_task)

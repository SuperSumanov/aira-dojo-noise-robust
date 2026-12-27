"""Guardrail and CLI configuration tests for persistent_agent."""

from __future__ import annotations

from pathlib import Path

from persistent_agent.src.config import SessionConfig
from persistent_agent.src.prompts import build_agent_system_prompt
from persistent_agent.src.run_session import build_config, parse_args, resolve_public_data_dir


def test_agent_prompt_contains_runtime_guardrails():
    for backend in ("singularity", "local_conda"):
        prompt = build_agent_system_prompt(SessionConfig(runtime_backend=backend))
        assert (
            "Do not set, unset, or modify the `CUDA_VISIBLE_DEVICES` environment variable; "
            "use the GPU devices already exposed by the runtime."
        ) in prompt
        assert "Most common ML, data, image, and NLP" in prompt
        assert "first try importing" in prompt
        assert "Do not install, download, vendor, or otherwise add Python packages" in prompt
    local_prompt = build_agent_system_prompt(SessionConfig(runtime_backend="local_conda"))
    assert "no container isolation" in local_prompt
    assert "pkill" in local_prompt


def test_cli_builds_local_remote_config(tmp_path: Path):
    args = parse_args(
        [
            "--runtime-backend",
            "local_conda",
            "--local-python",
            "/opt/conda/bin/python",
            "--grader-backend",
            "remote",
            "--grader-url",
            "http://192.168.50.54:8765",
            "--grader-api-key",
            "token",
            "--max-turns-per-episode",
            "2",
        ]
    )
    cfg = build_config(args)
    assert cfg.runtime_backend == "local_conda"
    assert cfg.local_python == "/opt/conda/bin/python"
    assert cfg.grader_backend == "remote"
    assert cfg.grader_url == "http://192.168.50.54:8765"
    assert cfg.max_turns_per_episode == 2


def test_resolve_public_data_dir_uses_warmup_public(tmp_path: Path):
    public = tmp_path / "warmup" / "public"
    public.mkdir(parents=True)
    cfg = SessionConfig(
        warmup_dir=str(tmp_path / "warmup"),
        mlebench_data_dir=str(tmp_path / "missing"),
    )
    assert resolve_public_data_dir(cfg) == public.resolve()

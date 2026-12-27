"""Flat configuration dataclasses for the persistent workspace agent."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def load_dotenv_file(path: Path = Path(".env")) -> dict[str, str]:
    """Parse key=value pairs from a local .env file without mutating os.environ."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        values[key] = val
    return values


def _env_or_dotenv(name: str, default: str = "") -> str:
    if name in os.environ and os.environ[name]:
        return os.environ[name]
    return load_dotenv_file().get(name, default)


@dataclass
class LLMConfig:
    model: str = "qwen3.8-27b"
    base_url: str = field(default_factory=lambda: _env_or_dotenv("HOST_QWEN3_8_27B", "http://127.0.0.1:8000/v1"))
    api_key: str = field(default_factory=lambda: _env_or_dotenv("PRIMARY_KEY_QWEN3_8_27B", "EMPTY"))
    tool_mode: str = "qwen_xml"  # "qwen_xml" (Qwen3-Coder XML) or "native" (OpenAI tools API)
    reasoning_effort: str | None = "medium"
    preserve_thinking: bool = True
    temperature: float = 0.6
    top_p: float = 0.95
    timeout_s: float = 600.0
    extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass
class SessionConfig:
    # Task and data paths
    competition_id: str = "chaii-hindi-and-tamil-question-answering"
    mlebench_data_dir: str = field(
        default_factory=lambda: _env_or_dotenv(
            "MLE_BENCH_DATA_DIR",
            "/research/d2/gds/zzchen2/mle_project/aira-dojo-noise-robust/data/mlebench",
        )
    )
    warmup_dir: str | None = None
    public_data_dir: str | None = None
    output_dir: str = "outputs/persistent_agent/run"

    # Execution runtime: "singularity" (container) or "local_conda" (bare node).
    runtime_backend: str = "singularity"
    local_python: str = field(
        default_factory=lambda: _env_or_dotenv("PERSISTENT_AGENT_LOCAL_PYTHON", sys.executable)
    )
    local_env: dict[str, str] = field(default_factory=dict)

    # Singularity container runtime
    superimage_dir: str = field(
        default_factory=lambda: _env_or_dotenv(
            "SUPERIMAGE_DIR",
            "/research/d2/gds/zzchen2/mle_project/aira-dojo-noise-robust/build/superimage",
        )
    )
    superimage_version: str = "2026-07-macos-v1"
    read_only_overlays: list[str] = field(default_factory=list)
    read_only_binds: dict[str, str] = field(default_factory=dict)
    container_env: dict[str, str] = field(
        default_factory=lambda: {
            "HF_HUB_OFFLINE": "0",
            "NLTK_DATA": "/root/.nltk_data",
        }
    )

    # Grading: "local" (trusted host process) or "remote" (HTTP grader service).
    grader_backend: str = "local"
    grader_url: str = field(
        default_factory=lambda: _env_or_dotenv("PERSISTENT_AGENT_GRADER_URL", "")
    )
    grader_api_key: str = field(
        default_factory=lambda: _env_or_dotenv("PERSISTENT_AGENT_GRADER_KEY", "")
    )
    grader_timeout_s: float = 900.0
    grader_max_submission_bytes: int = 512 * 1024 * 1024

    # Agent time and token hyperparameters
    # Effective edit budgets deduct vLLM queueing + inference latency; edit_wall_timeout_s is a wall-clock safety cap.
    cold_start_edit_timeout_s: float = 1800.0
    episode_edit_timeout_s: float = 1200.0
    edit_wall_timeout_s: float = 3600.0
    default_bash_timeout_s: float = 120.0
    max_debug_bash_timeout_s: float = 600.0
    train_timeout_s: float = 7200.0
    compact_trigger_tokens: int = 120_000
    compact_context_limit_tokens: int = 160_000
    turn_max_tokens: int = 8_192
    compact_max_tokens: int = 8_192
    max_tool_output_chars: int = 8_000
    max_turns_per_episode: int = 80

    # Submission defaults
    default_entry_command: str = "python solution.py"
    default_entry_file: str = "solution.py"
    default_submission_path: str = "submission.csv"

    # Session limits and features
    max_episodes: int = 20
    session_timeout_s: float = 86_400.0
    enable_vision: bool = False

    # Read-only base-model analysis agent
    analysis_max_turns: int = 4
    analysis_turn_max_tokens: int = 4_096

    # Models (agent_llm can be a policy/LoRA; analysis_llm stays on the base model)
    agent_llm: LLMConfig = field(default_factory=LLMConfig)
    analysis_llm: LLMConfig = field(
        default_factory=lambda: LLMConfig(temperature=0.3, top_p=0.95)
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionConfig":
        payload = dict(data)
        if isinstance(payload.get("agent_llm"), dict):
            payload["agent_llm"] = LLMConfig(**payload["agent_llm"])
        if isinstance(payload.get("analysis_llm"), dict):
            payload["analysis_llm"] = LLMConfig(**payload["analysis_llm"])
        return cls(**payload)

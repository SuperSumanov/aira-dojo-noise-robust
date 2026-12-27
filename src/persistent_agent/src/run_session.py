"""Standalone CLI entrypoint for running or resuming a persistent MLE workspace agent."""

from __future__ import annotations

import argparse
import json
import logging
import signal
from pathlib import Path
from typing import Any, Sequence

from .config import SessionConfig
from .evaluation import GraderProtocol, HostGrader
from .executor import LocalCondaExecutor, SingularityExecutor
from .llm_client import OpenAIChatClient
from .remote_grader import RemoteGrader
from .session import PersistentSession

log = logging.getLogger(__name__)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a persistent MLE workspace agent session.")
    parser.add_argument("--config", type=Path, help="Optional JSON config file to load defaults from.")
    parser.add_argument("--competition-id", type=str)
    parser.add_argument("--mlebench-data-dir", type=str)
    parser.add_argument("--warmup-dir", type=str)
    parser.add_argument("--public-data-dir", type=str)
    parser.add_argument("--output-dir", type=str)
    parser.add_argument("--log-file", type=Path, help="Optional log file path (defaults to logs/persistent_agent_<run>.log).")
    parser.add_argument("--resume", action="store_true", help="Resume from existing output_dir/session_state.json.")

    # Execution runtime
    parser.add_argument(
        "--runtime-backend",
        choices=("singularity", "local_conda"),
        help="Run inside Singularity or directly with a node-local conda interpreter.",
    )
    parser.add_argument("--local-python", type=str, help="Python executable for local_conda runtime.")
    parser.add_argument("--superimage-dir", type=str)
    parser.add_argument("--superimage-version", type=str)

    # Grading backend
    parser.add_argument(
        "--grader-backend",
        choices=("local", "remote"),
        help="Grade on this host or call an external HTTP grader service.",
    )
    parser.add_argument("--grader-url", type=str, help="Base URL of the remote grader service.")
    parser.add_argument("--grader-api-key", type=str, help="Auth token for the remote grader.")
    parser.add_argument("--grader-timeout", type=float)

    # Time & token hyperparameters
    parser.add_argument("--cold-start-edit-timeout", type=float)
    parser.add_argument("--episode-edit-timeout", type=float)
    parser.add_argument("--edit-wall-timeout", type=float)
    parser.add_argument("--default-bash-timeout", type=float)
    parser.add_argument("--max-debug-bash-timeout", type=float)
    parser.add_argument("--train-timeout", type=float)
    parser.add_argument("--compact-trigger-tokens", type=int)
    parser.add_argument("--compact-context-limit-tokens", type=int)
    parser.add_argument("--turn-max-tokens", type=int)
    parser.add_argument("--compact-max-tokens", type=int)
    parser.add_argument("--max-tool-output-chars", type=int)
    parser.add_argument("--analysis-max-turns", type=int)
    parser.add_argument("--max-turns-per-episode", type=int)
    parser.add_argument("--max-episodes", type=int)
    parser.add_argument("--session-timeout", type=float)
    parser.add_argument("--default-entry-command", type=str)
    parser.add_argument("--default-entry-file", type=str)
    parser.add_argument("--default-submission-path", type=str)

    # Model endpoints
    parser.add_argument("--model", type=str)
    parser.add_argument("--base-url", type=str)
    parser.add_argument("--api-key", type=str)
    parser.add_argument("--reasoning-effort", type=str)
    parser.add_argument("--analysis-model", type=str)
    parser.add_argument("--analysis-base-url", type=str)
    parser.add_argument("--analysis-api-key", type=str)
    parser.add_argument("--enable-vision", action="store_true")
    parser.add_argument("--no-vision", action="store_true")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> SessionConfig:
    if args.config is not None:
        cfg = SessionConfig.from_dict(json.loads(args.config.read_text(encoding="utf-8")))
    else:
        cfg = SessionConfig()

    overrides = {
        "competition_id": args.competition_id,
        "mlebench_data_dir": args.mlebench_data_dir,
        "warmup_dir": args.warmup_dir,
        "public_data_dir": args.public_data_dir,
        "output_dir": args.output_dir,
        "runtime_backend": args.runtime_backend,
        "local_python": args.local_python,
        "superimage_dir": args.superimage_dir,
        "superimage_version": args.superimage_version,
        "grader_backend": args.grader_backend,
        "grader_url": args.grader_url,
        "grader_api_key": args.grader_api_key,
        "grader_timeout_s": args.grader_timeout,
        "cold_start_edit_timeout_s": args.cold_start_edit_timeout,
        "episode_edit_timeout_s": args.episode_edit_timeout,
        "edit_wall_timeout_s": args.edit_wall_timeout,
        "default_bash_timeout_s": args.default_bash_timeout,
        "max_debug_bash_timeout_s": args.max_debug_bash_timeout,
        "train_timeout_s": args.train_timeout,
        "compact_trigger_tokens": args.compact_trigger_tokens,
        "compact_context_limit_tokens": args.compact_context_limit_tokens,
        "turn_max_tokens": args.turn_max_tokens,
        "compact_max_tokens": args.compact_max_tokens,
        "max_tool_output_chars": args.max_tool_output_chars,
        "analysis_max_turns": args.analysis_max_turns,
        "max_turns_per_episode": args.max_turns_per_episode,
        "max_episodes": args.max_episodes,
        "session_timeout_s": args.session_timeout,
        "default_entry_command": args.default_entry_command,
        "default_entry_file": args.default_entry_file,
        "default_submission_path": args.default_submission_path,
    }
    for attr, val in overrides.items():
        if val is not None:
            setattr(cfg, attr, val)

    if args.enable_vision:
        cfg.enable_vision = True
    if args.no_vision:
        cfg.enable_vision = False
    if args.reasoning_effort:
        cfg.agent_llm.reasoning_effort = args.reasoning_effort
        cfg.analysis_llm.reasoning_effort = args.reasoning_effort
    if args.model:
        cfg.agent_llm.model = args.model
    if args.base_url:
        cfg.agent_llm.base_url = args.base_url
    if args.api_key:
        cfg.agent_llm.api_key = args.api_key
    if args.analysis_model:
        cfg.analysis_llm.model = args.analysis_model
    if args.analysis_base_url:
        cfg.analysis_llm.base_url = args.analysis_base_url
    if args.analysis_api_key:
        cfg.analysis_llm.api_key = args.analysis_api_key

    return cfg


def resolve_public_data_dir(cfg: SessionConfig) -> Path:
    candidates: list[Path] = []
    if cfg.public_data_dir:
        candidates.append(Path(cfg.public_data_dir).expanduser())
    else:
        if cfg.warmup_dir:
            candidates.append(Path(cfg.warmup_dir).expanduser() / "public")
        candidates.append(
            Path(cfg.mlebench_data_dir).expanduser() / cfg.competition_id / "prepared" / "public"
        )

    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_dir():
            return resolved
    checked = ", ".join(str(path) for path in candidates)
    raise FileNotFoundError(
        f"Public competition data was not found (checked: {checked}). "
        "Pass --public-data-dir pointing to the read-only public dataset."
    )


def build_grader(cfg: SessionConfig) -> GraderProtocol:
    if cfg.grader_backend == "local":
        return HostGrader(cfg)
    if cfg.grader_backend == "remote":
        public_data_dir = resolve_public_data_dir(cfg)
        return RemoteGrader(cfg, public_data_dir=public_data_dir)
    raise ValueError(f"Unsupported grader backend: {cfg.grader_backend!r}")


def main() -> None:
    args = parse_args()
    cfg = build_config(args)

    output_dir = Path(cfg.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    log_file = args.log_file or (Path("logs") / f"persistent_agent_{output_dir.name}.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
        force=True,
    )
    log.info("Logging to %s", log_file.resolve())

    def _handle_sigterm(signum: int, frame: Any) -> None:
        log.warning("Received signal %d; unwinding executor and exiting cleanly.", signum)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _handle_sigterm)
    cfg.save(output_dir / "config.json")
    working_dir = output_dir / "work"

    grader = build_grader(cfg)
    agent_llm = OpenAIChatClient(cfg.agent_llm)
    analysis_llm = OpenAIChatClient(cfg.analysis_llm)

    public_data_dir = grader.public_data_dir or resolve_public_data_dir(cfg)
    log.info(
        "Runtime=%s grader=%s public_data=%s",
        cfg.runtime_backend,
        cfg.grader_backend,
        public_data_dir,
    )
    if cfg.runtime_backend == "singularity":
        executor_context = SingularityExecutor(
            working_dir=working_dir,
            public_data_dir=public_data_dir,
            superimage_dir=Path(cfg.superimage_dir),
            superimage_version=cfg.superimage_version,
            read_only_overlays=[Path(p) for p in cfg.read_only_overlays],
            read_only_binds=cfg.read_only_binds,
            extra_env=cfg.container_env,
        )
    elif cfg.runtime_backend == "local_conda":
        executor_context = LocalCondaExecutor(
            working_dir=working_dir,
            public_data_dir=public_data_dir,
            python_executable=cfg.local_python,
            extra_env=cfg.local_env,
        )
    else:
        raise ValueError(f"Unsupported runtime backend: {cfg.runtime_backend!r}")

    with executor_context as executor:
        session = PersistentSession(
            cfg=cfg,
            executor=executor,
            agent_llm=agent_llm,
            analysis_llm=analysis_llm,
            grader=grader,
            working_dir=working_dir,
            output_dir=output_dir,
            resume=args.resume,
        )
        results = session.run()
        log.info("Session finished with %d episode(s) in %s", len(results), output_dir)


if __name__ == "__main__":
    main()

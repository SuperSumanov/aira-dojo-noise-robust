"""Standalone CLI entrypoint for running or resuming a persistent MLE workspace agent."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .config import SessionConfig
from .evaluation import HostGrader
from .executor import SingularityExecutor
from .llm_client import OpenAIChatClient
from .session import PersistentSession

log = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a persistent MLE workspace agent session.")
    parser.add_argument("--config", type=Path, help="Optional JSON config file to load defaults from.")
    parser.add_argument("--competition-id", type=str)
    parser.add_argument("--mlebench-data-dir", type=str)
    parser.add_argument("--warmup-dir", type=str)
    parser.add_argument("--output-dir", type=str)
    parser.add_argument("--log-file", type=Path, help="Optional log file path (defaults to logs/persistent_agent_<run>.log).")
    parser.add_argument("--resume", action="store_true", help="Resume from existing output_dir/session_state.json.")

    # Container runtime
    parser.add_argument("--superimage-dir", type=str)
    parser.add_argument("--superimage-version", type=str)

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
    parser.add_argument("--max-episodes", type=int)
    parser.add_argument("--session-timeout", type=float)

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
    return parser.parse_args()


def build_config(args: argparse.Namespace) -> SessionConfig:
    if args.config is not None:
        cfg = SessionConfig.from_dict(json.loads(args.config.read_text(encoding="utf-8")))
    else:
        cfg = SessionConfig()

    overrides = {
        "competition_id": args.competition_id,
        "mlebench_data_dir": args.mlebench_data_dir,
        "warmup_dir": args.warmup_dir,
        "output_dir": args.output_dir,
        "superimage_dir": args.superimage_dir,
        "superimage_version": args.superimage_version,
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
        "max_episodes": args.max_episodes,
        "session_timeout_s": args.session_timeout,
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
    cfg.save(output_dir / "config.json")
    working_dir = output_dir / "work"

    grader = HostGrader(cfg)
    agent_llm = OpenAIChatClient(cfg.agent_llm)
    analysis_llm = OpenAIChatClient(cfg.analysis_llm)

    with SingularityExecutor(
        working_dir=working_dir,
        public_data_dir=grader.public_data_dir,
        superimage_dir=Path(cfg.superimage_dir),
        superimage_version=cfg.superimage_version,
        read_only_overlays=[Path(p) for p in cfg.read_only_overlays],
        read_only_binds=cfg.read_only_binds,
        extra_env=cfg.container_env,
    ) as executor:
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

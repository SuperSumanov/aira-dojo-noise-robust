"""Run a two-window CPU fixture or operate each boundary separately."""
import argparse
import json
from pathlib import Path

from workflow import run_stage, load_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("run", "start", "resume", "verify"))
    parser.add_argument("--root", required=True, type=Path, help="new output directory for run/start")
    parser.add_argument("--config", type=Path, help="defaults to config.example.json on start")
    args = parser.parse_args()
    cfg = load_config(args.config) if args.config else None
    stages = ("start", "resume", "verify") if args.stage == "run" else (args.stage,)
    for stage in stages:
        report = run_stage(args.root, stage, config=cfg)
        print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

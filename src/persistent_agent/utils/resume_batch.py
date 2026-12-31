"""Batch-resume all ``run_*`` sessions under a persistent_agent experiment directory.

Each run reuses its own ``<run_dir>/config.json`` and appends to its existing log
``<exp_dir>/persistent_agent_<exp_name>_<run_name>.log``. Any extra arguments
(after ``--`` or unrecognized by this wrapper) are forwarded directly to
``python -m persistent_agent.src.run_session`` to override ``config.json`` fields.

Usage:
    # 1. Resume all 4 runs on a 4-GPU Slurm salloc allocation:
    python src/persistent_agent/utils/resume_batch.py \\
        outputs/persistent_agent/ai4code_p8_1231_1526 \\
        --jobid 43980

    # 2. Preview commands first without launching:
    python src/persistent_agent/utils/resume_batch.py \\
        outputs/persistent_agent/ai4code_p8_1231_1526 \\
        --jobid 43980 --dry-run

    # 3. Resume on a non-Slurm multi-GPU node (assigning GPUs 0,1,2,3):
    python src/persistent_agent/utils/resume_batch.py \\
        outputs/persistent_agent/ai4code_p8_1231_1526 \\
        --gpus 0,1,2,3

    # 4. Resume only selected runs and extend session timeout / switch vLLM URL:
    python src/persistent_agent/utils/resume_batch.py \\
        outputs/persistent_agent/ai4code_p8_1231_1526 \\
        --jobid 43980 \\
        --runs run_0,run_1 \\
        -- --session-timeout 172800 --base-url http://127.0.0.1:8000/v1
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_PYTHON = Path("/research/d2/gds/zzchen2/anaconda/envs/aira-dojo/bin/python")


def _natural_key(path: Path) -> tuple[int, str]:
    match = re.search(r"(\d+)$", path.name)
    return (int(match.group(1)) if match else 10**9, path.name)


def discover_runs(exp_dir: Path, selected: str | None) -> list[Path]:
    if not exp_dir.is_dir():
        raise NotADirectoryError(f"Experiment directory does not exist: {exp_dir}")

    if selected:
        names = [n.strip() for n in selected.split(",") if n.strip()]
        runs = [exp_dir / name for name in names]
    else:
        runs = sorted(
            (p for p in exp_dir.iterdir() if p.is_dir() and p.name.startswith("run_") and (p / "config.json").is_file()),
            key=_natural_key,
        )

    if not runs:
        raise FileNotFoundError(f"No resumable run_* directories with config.json found in {exp_dir}")
    for run_dir in runs:
        if not (run_dir / "config.json").is_file():
            raise FileNotFoundError(f"Missing config.json in {run_dir}")
    return runs


def build_session_cmd(
    *,
    python_exe: str,
    exp_dir: Path,
    run_dir: Path,
    extra_args: list[str],
) -> list[str]:
    log_file = exp_dir / f"persistent_agent_{exp_dir.name}_{run_dir.name}.log"
    return [
        python_exe,
        "-m",
        "persistent_agent.src.run_session",
        "--config",
        str(run_dir / "config.json"),
        "--output-dir",
        str(run_dir),
        "--log-file",
        str(log_file),
        "--resume",
        *extra_args,
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("exp_dir", type=Path, help="Experiment directory containing run_* folders")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--jobid", type=str, help="Slurm allocation job ID (launches via srun --gres=gpu:1)")
    mode.add_argument("--gpus", type=str, help="Comma-separated GPU IDs for local multi-GPU launch (e.g. 0,1,2,3)")
    parser.add_argument("--runs", type=str, help="Optional comma-separated run names to resume (e.g. run_0,run_2)")
    parser.add_argument("--cpus-per-task", type=int, default=4, help="CPUs per srun task (default: 4)")
    parser.add_argument("--stagger", type=float, default=30.0, help="Seconds between consecutive launches (default: 30)")
    parser.add_argument(
        "--python",
        type=str,
        default=str(DEFAULT_PYTHON) if DEFAULT_PYTHON.is_file() else sys.executable,
        help="Python executable for persistent_agent.src.run_session",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print launch commands without executing them")

    args, extra_args = parser.parse_known_args()
    if extra_args and extra_args[0] == "--":
        extra_args = extra_args[1:]

    exp_dir = args.exp_dir
    runs = discover_runs(exp_dir, args.runs)
    gpu_ids = [g.strip() for g in args.gpus.split(",") if g.strip()] if args.gpus else []
    if gpu_ids and len(gpu_ids) < len(runs):
        raise ValueError(f"Got {len(gpu_ids)} GPU(s) ({gpu_ids}) for {len(runs)} run(s); pass at least one GPU per run.")

    base_env = os.environ.copy()
    base_env["PYTHONPATH"] = f"src:{base_env['PYTHONPATH']}" if base_env.get("PYTHONPATH") else "src"
    base_env.setdefault("OMP_NUM_THREADS", "4")
    base_env.setdefault("MKL_NUM_THREADS", "4")
    base_env.setdefault("OPENBLAS_NUM_THREADS", "4")
    base_env.setdefault("TOKENIZERS_PARALLELISM", "false")

    launch_specs: list[tuple[Path, list[str], dict[str, str]]] = []
    for idx, run_dir in enumerate(runs):
        session_cmd = build_session_cmd(
            python_exe=args.python,
            exp_dir=exp_dir,
            run_dir=run_dir,
            extra_args=extra_args,
        )
        env = base_env.copy()
        if args.jobid:
            cmd = [
                "srun",
                f"--jobid={args.jobid}",
                "--ntasks=1",
                f"--cpus-per-task={args.cpus_per_task}",
                "--gres=gpu:1",
                *session_cmd,
            ]
        else:
            env["CUDA_VISIBLE_DEVICES"] = gpu_ids[idx]
            cmd = session_cmd
        launch_specs.append((run_dir, cmd, env))

    if args.dry_run:
        for idx, (run_dir, cmd, env) in enumerate(launch_specs):
            prefix = f"CUDA_VISIBLE_DEVICES={env['CUDA_VISIBLE_DEVICES']} " if not args.jobid else ""
            print(f"[{idx + 1}/{len(launch_specs)}] {run_dir.name}: {prefix}{shlex.join(cmd)}")
        return

    procs: list[tuple[str, subprocess.Popen[bytes]]] = []
    stopping = False

    def _handle_stop(signum: int, _frame: object) -> None:
        nonlocal stopping
        if stopping:
            return
        stopping = True
        print(f"\nReceived signal {signum}; sending SIGTERM to {len(procs)} resumed session(s)...", flush=True)
        for _name, proc in procs:
            if proc.poll() is None:
                proc.terminate()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    for idx, (run_dir, cmd, env) in enumerate(launch_specs):
        if stopping:
            break
        print(f"[{idx + 1}/{len(launch_specs)}] Resuming {run_dir} -> {shlex.join(cmd)}", flush=True)
        proc = subprocess.Popen(cmd, env=env)
        procs.append((run_dir.name, proc))
        if idx + 1 < len(launch_specs) and args.stagger > 0:
            deadline = time.monotonic() + args.stagger
            while not stopping and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

    exit_codes: dict[str, int] = {}
    for name, proc in procs:
        exit_codes[name] = proc.wait()
        print(f"[done] {name} exited with code {exit_codes[name]}", flush=True)

    if any(code != 0 for code in exit_codes.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()

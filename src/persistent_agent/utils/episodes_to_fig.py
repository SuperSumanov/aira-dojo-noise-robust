"""Plot metric progress over time aggregated over recursively discovered ``episodes.jsonl`` files.

Usage:
    # Print text table and save a 4x3 figure (1-hour bins):
    python src/persistent_agent/utils/episodes_to_fig.py \
        outputs/persistent_agent/chaii_p8_1228_1631 \
        --interval 3600 \
        --text \
        --output outputs/persistent_agent/chaii_p8_1228_1631/curves.png

    # Compare multiple experiment folders on the same plot:
    python src/persistent_agent/utils/episodes_to_fig.py \
        outputs/persistent_agent/chaii_p8_1228_1631 \
        outputs/persistent_agent/chaii_p8_1229_0115 \
        --interval 3600 \
        --warmup-weight 0.5 \
        --output outputs/persistent_agent/compare_chaii.png

Mirrors ``src/dojo/analysis_utils/journal_to_fig.py`` for persistent_agent runs.
Each ``episodes.jsonl`` line contains ``timestamp``, ``cv_metric``, ``warmup_score``,
``test_score``, ``passed``, and ``grading_report.is_lower_better``.

Ten curves are produced per folder:

``max_score`` / ``avg_max_score``
    Best official test score seen so far, taken over all runs / per run then averaged.
``max_metric`` / ``avg_max_metric``
    Same for the agent's out-of-fold CV metric.
``max_selected_score`` / ``avg_selected_score``
    For every run, pick the episode with the highest CV metric seen so far and
    report its official test score, then take the max / mean over runs.
``batch_selected_score``
    Across all runs under the folder, pick the episode with the highest CV metric
    seen so far and report its official test score.
``max_weighted_selected_score`` / ``avg_weighted_selected_score`` / ``batch_weighted_selected_score``
    Same selections ranked by ``(1 - w) * cv_metric + w * warmup_score`` (default ``w = 0.5``).
    Missing warmup leaves ``cv_metric`` unchanged.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
from statistics import mean
from typing import Any, Iterable, NamedTuple

CURVE_TITLES = {
    "max_score": "Max Score",
    "avg_max_score": "Avg Max Score",
    "max_metric": "Max Metric",
    "avg_max_metric": "Avg Max Metric",
    "max_selected_score": "Max Score @ Max Metric",
    "avg_selected_score": "Avg Score @ Max Metric",
    "batch_selected_score": "Score @ Batch Max Metric",
    "max_weighted_selected_score": "Max Score @ Max Weighted Metric",
    "avg_weighted_selected_score": "Avg Score @ Max Weighted Metric",
    "batch_weighted_selected_score": "Score @ Batch Max Weighted Metric",
}
CURVE_NAMES = tuple(CURVE_TITLES)


class Entry(NamedTuple):
    elapsed: float
    score: float | None
    metric: float | None
    weighted_metric: float | None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def find_episode_files(folder: str | Path) -> list[Path]:
    """Return all ``episodes.jsonl`` files below *folder*, ignoring ``work/`` directories."""
    root = Path(folder)
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {root}")
    return sorted(p for p in root.rglob("episodes.jsonl") if "work" not in p.relative_to(root).parts)


def _session_start_timestamp(episodes_path: Path, records: list[dict[str, Any]]) -> float | None:
    """Estimate session t=0 using the first LLM call timestamp, falling back to episode 1 duration."""
    llm_calls_path = episodes_path.parent / "llm_calls.jsonl"
    if llm_calls_path.is_file():
        with llm_calls_path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    first_call = json.loads(line)
                except json.JSONDecodeError:
                    break
                ts = _number(first_call.get("timestamp"))
                dur = _number(first_call.get("duration_s")) or 0.0
                if ts is not None:
                    return ts - dur
                break

    for rec in records:
        ts = _number(rec.get("timestamp"))
        if ts is not None:
            dur = (
                (_number(rec.get("edit_duration_s")) or 0.0)
                + (_number(rec.get("train_duration_s")) or 0.0)
                + (_number(rec.get("analysis_wall_s")) or 0.0)
            )
            return ts - dur
    return None


def read_episodes(path: str | Path, *, include_rejected: bool = False) -> list[dict[str, Any]]:
    """Read one ``episodes.jsonl``, orienting all scores so higher is better."""
    raw_rows: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                raw_rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    records: list[dict[str, Any]] = []
    for row in raw_rows:
        if not include_rejected and not row.get("passed"):
            continue
        report = row.get("grading_report") or {}
        sign = -1.0 if report.get("is_lower_better") else 1.0
        metric = _number(row.get("cv_metric"))
        warmup = _number(row.get("warmup_score"))
        score = _number(row.get("test_score"))
        records.append(
            {
                "timestamp": _number(row.get("timestamp")),
                "metric": sign * metric if metric is not None else None,
                "warmup": sign * warmup if warmup is not None else None,
                "score": sign * score if score is not None else None,
                "edit_duration_s": _number(row.get("edit_duration_s")),
                "train_duration_s": _number(row.get("train_duration_s")),
                "analysis_wall_s": _number(row.get("analysis_wall_s")),
            }
        )
    return records


def aggregate_folder(
    folder: str | Path,
    interval: float,
    warmup_weight: float = 0.5,
    *,
    include_rejected: bool = False,
) -> tuple[list[float], dict[str, list[float | None]]]:
    """Compute the ten time-series curves across all runs under *folder*."""
    if interval <= 0:
        raise ValueError("interval must be positive")
    if not 0 <= warmup_weight <= 1:
        raise ValueError("warmup_weight must be in [0, 1]")

    runs: list[list[Entry]] = []
    max_elapsed = 0.0
    for ep_path in find_episode_files(folder):
        all_rows = read_episodes(ep_path, include_rejected=True)
        start_ts = _session_start_timestamp(ep_path, all_rows)
        if start_ts is None:
            continue

        records = all_rows if include_rejected else read_episodes(ep_path, include_rejected=False)
        entries: list[Entry] = []
        for rec in records:
            ts = rec["timestamp"]
            if ts is None:
                continue
            elapsed = max(0.0, ts - start_ts)
            metric = rec["metric"]
            warmup = rec["warmup"]
            weighted = metric
            if metric is not None and warmup is not None:
                weighted = (1.0 - warmup_weight) * metric + warmup_weight * warmup
            entries.append(Entry(elapsed, rec["score"], metric, weighted))
            max_elapsed = max(max_elapsed, elapsed)
        if entries:
            runs.append(entries)

    if not runs:
        return [], {name: [] for name in CURVE_NAMES}

    times = [index * interval for index in range(math.floor(max_elapsed / interval) + 1)]
    curves: dict[str, list[float | None]] = {name: [] for name in CURVE_NAMES}
    for cutoff in times:
        per_run_scores: list[float] = []
        per_run_metrics: list[float] = []
        candidates: list[list[Entry]] = []
        for entries in runs:
            selected = [entry for entry in entries if entry.elapsed <= cutoff]
            scores = [entry.score for entry in selected if entry.score is not None]
            if scores:
                per_run_scores.append(max(scores))
            valid = [entry for entry in selected if entry.metric is not None]
            if valid:
                candidates.append(valid)
                per_run_metrics.append(max(entry.metric for entry in valid))

        curves["max_score"].append(max(per_run_scores, default=None))
        curves["avg_max_score"].append(mean(per_run_scores) if per_run_scores else None)
        curves["max_metric"].append(max(per_run_metrics, default=None))
        curves["avg_max_metric"].append(mean(per_run_metrics) if per_run_metrics else None)
        for suffix, rank in (
            ("selected_score", lambda entry: entry.metric),
            ("weighted_selected_score", lambda entry: entry.weighted_metric),
        ):
            winners = [max(run, key=rank) for run in candidates]
            scores = [entry.score for entry in winners if entry.score is not None]
            batch = max(winners, key=rank, default=None)
            curves[f"max_{suffix}"].append(max(scores, default=None))
            curves[f"avg_{suffix}"].append(mean(scores) if scores else None)
            curves[f"batch_{suffix}"].append(batch.score if batch else None)
    return times, curves


def _default_title(folders: list[Path]) -> str | None:
    if not folders:
        return None
    try:
        common = Path(os.path.commonpath([folder.resolve() for folder in folders]))
    except ValueError:
        return None
    parts = [part for part in common.parts if part not in (common.anchor, os.sep)]
    return "/".join(parts[-3:]) if parts else None


def plot_folders(
    folders: Iterable[str | Path],
    interval: float,
    output: str | Path | None = None,
    title: str | None = None,
    warmup_weight: float = 0.5,
    *,
    include_rejected: bool = False,
) -> Any:
    """Plot one line per folder for each aggregate metric."""
    import matplotlib

    if output is not None:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    folder_paths = [Path(folder) for folder in folders]
    folder_results = [
        (folder, aggregate_folder(folder, interval, warmup_weight, include_rejected=include_rejected))
        for folder in folder_paths
    ]

    rows = math.ceil(len(CURVE_NAMES) / 3)
    figure, axes = plt.subplots(rows, 3, figsize=(18, 4 * rows), sharex=False)
    figure.suptitle(title if title is not None else _default_title(folder_paths), fontsize=14)
    axes_by_name = dict(zip(CURVE_NAMES, axes.flat))
    for folder, (times, curves) in folder_results:
        label = folder.name or str(folder)
        hours = [t / 3600.0 for t in times]
        for name, axis in axes_by_name.items():
            values = [math.nan if value is None else value for value in curves[name]]
            axis.plot(hours, values, marker="o", label=label)
            axis.set_title(CURVE_TITLES[name])
            axis.set_xlabel("Hours since session start")
            axis.grid(True, alpha=0.3)

    for axis in axes.flat[len(CURVE_NAMES):]:
        axis.set_visible(False)
    for axis in axes_by_name.values():
        if folder_results:
            axis.legend()

    figure.tight_layout()
    if output is not None:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        figure.savefig(output, dpi=150)
    return figure


def format_folder_text(folder: str | Path, times: list[float], curves: dict[str, list[float | None]]) -> str:
    """Render one folder's curves as a plain-text table."""
    path = Path(folder)
    lines = [f"# {path}  runs={len(find_episode_files(path))}  points={len(times)}"]
    header = ["hours", *CURVE_NAMES]
    widths = [max(16, len(name)) for name in header]
    lines.append("  ".join(name.rjust(width) for name, width in zip(header, widths)))

    for index, seconds in enumerate(times):
        cells = [f"{seconds / 3600.0:.2f}"]
        for name in CURVE_NAMES:
            value = curves[name][index]
            cells.append("-" if value is None else f"{value:.4f}")
        lines.append("  ".join(cell.rjust(width) for cell, width in zip(cells, widths)))

    last = []
    for name in CURVE_NAMES:
        values = [value for value in curves[name] if value is not None]
        last.append(f"{name}={values[-1]:.4f}" if values else f"{name}=-")
    lines.append("last: " + "  ".join(last))
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", nargs="+", help="Experiment folders to search recursively for episodes.jsonl")
    parser.add_argument("--interval", type=float, required=True, help="Time interval in seconds (e.g. 3600)")
    parser.add_argument("--warmup-weight", type=float, default=0.5, help="Warmup share in weighted selection (0-1)")
    parser.add_argument("--output", type=Path, help="Output image path (otherwise display interactively)")
    parser.add_argument("--text", action="store_true", help="Print the curves as plain text")
    parser.add_argument("--title", help="Figure title (defaults to the folders' common parent)")
    parser.add_argument("--include-rejected", action="store_true", help="Include rejected/failed episodes in curves")
    args = parser.parse_args()

    if args.text:
        for folder in args.folders:
            times, curves = aggregate_folder(
                folder,
                args.interval,
                args.warmup_weight,
                include_rejected=args.include_rejected,
            )
            print(format_folder_text(folder, times, curves))

    if args.output is not None or not args.text:
        import matplotlib.pyplot as plt

        figure = plot_folders(
            args.folders,
            args.interval,
            args.output,
            args.title,
            args.warmup_weight,
            include_rejected=args.include_rejected,
        )
        if args.output is None:
            plt.show()
        else:
            plt.close(figure)


if __name__ == "__main__":
    main()

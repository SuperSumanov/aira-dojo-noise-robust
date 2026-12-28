"""Plot metric progress aggregated over recursively discovered journals.

Each ``JOURNAL.jsonl`` line is expected to contain a node object under
``data``, with ``metric``, ``metric_info/score`` and ``creation_time`` fields.  Missing
fields are represented as ``None`` while parsing and are ignored by numeric
aggregations.

Ten curves are produced per folder:

``max_score`` / ``avg_max_score``
    The best official score seen so far, taken over all runs / per run then
    averaged.  This is the "did we ever find something good" view.
``max_metric`` / ``avg_max_metric``
    Same for the internal validation metric.  This is what the search itself
    optimises.
``max_selected_score`` / ``avg_selected_score``
    For every run, pick the node with the highest internal metric seen so far
    and report *its* official score (that is the node the solver would submit
    when it stops).  Then take the max / the mean over runs.  A widening gap
    between these curves and ``max_metric`` is the signal that the internal
    metric is being hacked.
``batch_selected_score``
    Across all runs under the input folder, pick the node with the highest
    internal metric seen so far and report its official score. Equal metrics
    retain the first node in sorted journal path / file order. If that node
    has no official score, the value is missing.
``max_weighted_selected_score`` / ``avg_weighted_selected_score`` / ``batch_weighted_selected_score``
    Same selections ranked by (1 - w) * metric + w * warmup (default w=0.5).
    Missing warmup leaves the metric unchanged. A valid metric is required.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any, Iterable, NamedTuple

import matplotlib.pyplot as plt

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


def _parse_time(value: Any) -> datetime | float | None:
    """Convert a serialized creation time to a comparable value."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def read_journal(path: str | Path) -> list[dict[str, Any]]:
    """Read one journal, orienting all scores so higher is better."""
    records: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            try:
                node = json.loads(line)["data"]
            except json.JSONDecodeError:
                continue
            is_lower_better = node.get("metric_info/is_lower_better")
            sign = -1 if (is_lower_better is not None and float(is_lower_better) > 0.5) else 1
            warmup = node.get("metric_info/warmup/score")
            if warmup is None:
                warmup = ((node.get("metric_info") or {}).get("warmup") or {}).get("score")
            warmup = _number(warmup)
            records.append(
                {
                    "metric": sign * node["metric"] if node.get("metric") is not None else None,
                    "warmup": sign * warmup if warmup is not None else None,
                    "score": sign * node["metric_info/score"] if node.get("metric_info/score") is not None else None,
                    "creation_time": node.get("creation_time"),
                }
            )
    return records


def find_journals(folder: str | Path) -> list[Path]:
    """Return all uppercase ``JOURNAL.jsonl`` files below *folder*."""
    root = Path(folder)
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {root}")
    return sorted(root.rglob("JOURNAL.jsonl"))


def _elapsed_seconds(value: datetime | float, start: datetime | float) -> float | None:
    try:
        elapsed = (value - start).total_seconds() if isinstance(value, datetime) else value - start
        return float(elapsed)
    except (TypeError, ValueError):
        return None


def aggregate_folder(
    folder: str | Path, interval: float, warmup_weight: float = 0.5,
) -> tuple[list[float], dict[str, list[float | None]]]:
    """Compute the curves for all journals under one folder."""
    if interval <= 0:
        raise ValueError("interval must be positive")
    if not 0 <= warmup_weight <= 1:
        raise ValueError("warmup_weight must be in [0, 1]")
    journals: list[list[Entry]] = []
    max_elapsed = 0.0
    for journal_path in find_journals(folder):
        raw = read_journal(journal_path)
        times = [_parse_time(record["creation_time"]) for record in raw]
        # The reference is explicitly the first node, even if later nodes
        # happen to have valid timestamps.  Such a journal cannot be placed
        # on the requested relative time axis and is therefore skipped.
        if not times or times[0] is None:
            continue
        start = times[0]
        entries: list[Entry] = []
        for record, timestamp in zip(raw, times):
            if timestamp is None:
                continue
            elapsed = _elapsed_seconds(timestamp, start)
            if elapsed is None or elapsed < 0:
                continue
            metric = _number(record["metric"])
            warmup = record["warmup"]
            weighted = metric
            if metric is not None and warmup is not None:
                weighted = (1 - warmup_weight) * metric + warmup_weight * warmup
            entries.append(Entry(elapsed, _number(record["score"]), metric, weighted))
            max_elapsed = max(max_elapsed, elapsed)
        if entries:
            journals.append(entries)

    if not journals:
        return [], {name: [] for name in CURVE_NAMES}
    times = [index * interval for index in range(math.floor(max_elapsed / interval) + 1)]
    curves: dict[str, list[float | None]] = {name: [] for name in CURVE_NAMES}
    for cutoff in times:
        per_journal_scores: list[float] = []
        per_journal_metrics: list[float] = []
        candidates = []
        for entries in journals:
            selected = [entry for entry in entries if entry.elapsed <= cutoff]
            scores = [entry.score for entry in selected if entry.score is not None]
            if scores:
                per_journal_scores.append(max(scores))
            valid = [entry for entry in selected if entry.metric is not None]
            if valid:
                candidates.append(valid)
                per_journal_metrics.append(max(entry.metric for entry in valid))
        curves["max_score"].append(max(per_journal_scores, default=None))
        curves["avg_max_score"].append(mean(per_journal_scores) if per_journal_scores else None)
        curves["max_metric"].append(max(per_journal_metrics, default=None))
        curves["avg_max_metric"].append(mean(per_journal_metrics) if per_journal_metrics else None)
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
    """Derive a figure title from the deepest folder all inputs share."""
    if not folders:
        return None
    try:
        common = Path(os.path.commonpath([folder.resolve() for folder in folders]))
    except ValueError:
        return None
    parts = [part for part in common.parts if part not in (common.anchor, os.sep)]
    if not parts:
        return None
    return "/".join(parts[-3:])


def plot_folders(
    folders: Iterable[str | Path],
    interval: float,
    output: str | Path | None = None,
    title: str | None = None,
    warmup_weight: float = 0.5,
) -> Any:
    """Plot one line per folder for each aggregate metric."""
    import matplotlib.pyplot as plt

    folder_paths = [Path(folder) for folder in folders]
    folder_results = [(folder, aggregate_folder(folder, interval, warmup_weight)) for folder in folder_paths]
    rows = math.ceil(len(CURVE_NAMES) / 3)
    figure, axes = plt.subplots(rows, 3, figsize=(18, 4 * rows), sharex=False)
    figure.suptitle(title if title is not None else _default_title(folder_paths), fontsize=14)
    axes_by_name = dict(zip(CURVE_NAMES, axes.flat))
    for folder, (times, curves) in folder_results:
        label = folder.name or str(folder)
        for name, axis in axes_by_name.items():
            values = [math.nan if value is None else value for value in curves[name]]
            axis.plot(times, values, marker="o", label=label)
            axis.set_title(CURVE_TITLES[name])
            axis.set_xlabel("Seconds since first node")
            axis.grid(True, alpha=0.3)
    for axis in axes.flat[len(CURVE_NAMES):]:
        axis.set_visible(False)
    for axis in axes_by_name.values():
        if folder_results:
            axis.legend()
    figure.tight_layout()
    if output is not None:
        figure.savefig(output, dpi=150)
    return figure


def format_folder_text(folder: str | Path, times: list[float], curves: dict[str, list[float | None]]) -> str:
    """Render one folder's curves as a plain-text table."""
    path = Path(folder)
    lines = [f"# {path}  journals={len(find_journals(path))}  points={len(times)}"]
    header = ["hours", *CURVE_NAMES]
    widths = [max(20, len(name)) for name in header]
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", help="Folders to search recursively")
    parser.add_argument("--interval", type=float, required=True, help="Time interval in seconds")
    parser.add_argument("--warmup-weight", type=float, default=0.5, help="Warmup share in weighted selection (0–1)")
    parser.add_argument("--output", type=Path, help="Output image path (otherwise display interactively)")
    parser.add_argument("--text", action="store_true", help="Print the curves as plain text")
    parser.add_argument("--title", help="Figure title (defaults to the folders' common parent)")
    args = parser.parse_args()

    if args.text:
        for folder in args.folders:
            times, curves = aggregate_folder(folder, args.interval, args.warmup_weight)
            print(format_folder_text(folder, times, curves))

    if args.output is not None or not args.text:
        figure = plot_folders(args.folders, args.interval, args.output, args.title, args.warmup_weight)
        if args.output is None:
            plt.show()
        else:
            plt.close(figure)


if __name__ == "__main__":
    main()

"""Report how selected solution scores change with elapsed search time.

Run from the repository root:
    python src/dojo/analysis_utils/journal_score_correlation.py \
        data/augmented_mle_critic/raw_journal/wh/1112

Pass multiple folders to compare batches side by side in Markdown. Use
--interval 1800 for half-hour samples or --windows 0-8 8-16 to replace the
default windows (in hours). Redirect stdout to save a Markdown report.

Each journal starts at its first node. At every cutoff, avg_selected_score
is the mean official score of the per-tree winners. batch_selected_score is
the official score of the winner across all trees. Winners are picked by
internal validation metric, using the same rules as journal_to_fig.py.


Windows include both endpoints and slice the existing curves; selection still
uses all nodes up to each cutoff. Pearson r > 0 means better scores tend to
occur later (scores are oriented so higher is better). n counts sampled times
with a score. For reporting, constant scores are shown as zero, and fewer
than two points are shown as NA. A window past the end of the batch only uses
available samples.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from statistics import correlation

if __package__:
    from .journal_to_fig import aggregate_folder
else:
    from journal_to_fig import aggregate_folder


DEFAULT_WINDOWS = [(0, 8), (0, 16), (0, 24), (8, 16), (8, 24), (16, 24)]
SCORE_NAMES = ("avg_selected_score", "batch_selected_score")


def parse_window(text: str) -> tuple[float, float]:
    """Parse a window such as 0-8 or 8.5-16, in hours."""
    try:
        start, end = map(float, text.split("-"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected START-END in hours, e.g. 0-8") from exc
    if not 0 <= start < end < math.inf:
        raise argparse.ArgumentTypeError("window must satisfy 0 <= START < END < infinity")
    return start, end


def window_correlation(
    times: list[float],
    scores: list[float | None],
    start_hour: float,
    end_hour: float,
) -> tuple[int, float | None]:
    """Return the point count and Pearson r, using zero for constant scores."""
    start, end = start_hour * 3600, end_hour * 3600
    points = [
        (time, score)
        for time, score in zip(times, scores, strict=True)
        if start <= time <= end and score is not None
    ]
    count = len(points)
    if count < 2:
        return count, None
    window_times, window_scores = zip(*points)
    if min(window_scores) == max(window_scores):
        return count, 0.0
    return count, correlation(window_times, window_scores)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("folders", nargs="+", type=Path, help="Batch folders to scan recursively")
    parser.add_argument("--interval", type=float, default=3600, help="Sampling interval in seconds (default: 3600)")
    parser.add_argument(
        "--windows", nargs="+", type=parse_window, default=DEFAULT_WINDOWS,
        metavar="START-END", help="Windows in hours (default: 0-8 0-16 0-24 8-16 8-24 16-24)",
    )
    args = parser.parse_args()
    if not 0 < args.interval < math.inf:
        parser.error("--interval must be positive and finite")

    batches = [aggregate_folder(folder, args.interval) for folder in args.folders]
    print("# Selected score correlation with elapsed time\n")
    print("Each cell shows Pearson r and the number of samples with a score (n). "
          "Constant scores are reported as zero; n < 2 is reported as NA.\n")
    for index, (folder, (times, _)) in enumerate(zip(args.folders, batches), start=1):
        last_hour = f"{times[-1] / 3600:g} h" if times else "NA"
        print(f"- Batch {index}: `{folder}` (last sample: {last_hour})")

    headers = ["Window (h)", *(f"Batch {index}" for index in range(1, len(batches) + 1))]
    for name in SCORE_NAMES:
        print(f"\n## `{name}`\n")
        print("| " + " | ".join(headers) + " |")
        print("| --- |" + " ---: |" * len(batches))
        for start, end in args.windows:
            cells = [f"{start:g}–{end:g}"]
            for times, curves in batches:
                count, coefficient = window_correlation(times, curves[name], start, end)
                value = "NA" if coefficient is None else f"{coefficient:+.4f}"
                cells.append(f"{value} (n={count})")
            print("| " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()

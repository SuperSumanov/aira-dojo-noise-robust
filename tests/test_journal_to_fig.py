import json

import pytest

from dojo.analysis_utils.journal_to_fig import (
    aggregate_folder, find_journals, format_folder_text, plot_folders, read_journal,
)


@pytest.mark.parametrize("is_lower_better, sign", [(True, -1), (False, 1), (None, 1)])
def test_read_journal_uses_data_and_flattened_metrics(tmp_path, is_lower_better, sign):
    path = tmp_path / "JOURNAL.jsonl"
    nodes = [
        {"creation_time": 100, "metric": None},
        {
            "creation_time": 160,
            "metric": 2.0,
            "metric_info/score": 3.0,
            "metric_info/is_lower_better": is_lower_better,
        },
    ]
    path.write_text(
        "\n".join(json.dumps({"timestamp": 999, "step": index, "data": node}) for index, node in enumerate(nodes))
        + "\nunfinished JSON",
        encoding="utf-8",
    )

    assert read_journal(path) == [
        {"creation_time": 100, "metric": None, "score": None, "warmup": None},
        {"creation_time": 160, "metric": sign * 2.0, "score": sign * 3.0, "warmup": None},
    ]


def test_aggregate_includes_runs_without_checkpoint_journal(tmp_path):
    journal_paths = []
    for run_name, nodes in [
        ("failed", [{"creation_time": 100, "metric": None}, {"creation_time": 160, "metric": None}]),
        (
            "completed",
            [
                {"creation_time": 200, "metric": None},
                {"creation_time": 260, "metric": 2.0, "metric_info/score": 3.0},
            ],
        ),
    ]:
        path = tmp_path / run_name / "json" / "JOURNAL.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("\n".join(json.dumps({"data": node}) for node in nodes), encoding="utf-8")
        journal_paths.append(path)
    checkpoint = tmp_path / "completed" / "checkpoint" / "journal.jsonl"
    checkpoint.parent.mkdir()
    checkpoint.write_text("{}\n", encoding="utf-8")

    assert find_journals(tmp_path) == sorted(journal_paths)
    times, curves = aggregate_folder(tmp_path, interval=60)
    assert times == [0, 60]
    for name, values in curves.items():
        assert values == [None, 2.0 if "metric" in name else 3.0]


def test_batch_selects_by_metric_across_runs_at_each_cutoff(tmp_path):
    for run_name, nodes in [
        ("a", [(0, None, None), (60, 0.7, 0.9), (120, 0.95, None)]),
        ("b", [(0, None, None), (60, 0.8, 0.4), (180, 0.95, 0.6), (240, 0.96, 0.3)]),
    ]:
        path = tmp_path / run_name / "json" / "JOURNAL.jsonl"
        path.parent.mkdir(parents=True)
        # Each run starts on its own relative clock.
        start = 100 if run_name == "a" else 1000
        path.write_text("\n".join(json.dumps({"data": {
            "creation_time": start + elapsed, "metric": metric, "metric_info/score": score,
        }}) for elapsed, metric, score in nodes), encoding="utf-8")

    times, curves = aggregate_folder(tmp_path, interval=60)
    assert times == [0, 60, 120, 180, 240]
    # Global metric winner differs from best official score and per-run max selection.
    assert curves["max_score"][1] == 0.9
    assert curves["max_selected_score"][1] == 0.9
    assert curves["batch_selected_score"] == [None, 0.4, None, None, 0.3]
    assert "batch_selected_score" in format_folder_text(tmp_path, times, curves)

    figure = plot_folders([tmp_path], interval=60, output=tmp_path / "curves.png")
    try:
        visible_axes = [axis for axis in figure.axes if axis.get_visible()]
        assert len(visible_axes) == 10
        assert visible_axes[-1].get_title() == "Score @ Batch Max Weighted Metric"
        assert (tmp_path / "curves.png").stat().st_size > 0
    finally:
        import matplotlib.pyplot as plt
        plt.close(figure)


def test_weighted_selection_for_lower_is_better(tmp_path):
    for run, nodes in {
        "a": [
            {"metric": 1, "metric_info/warmup/score": 9, "metric_info/score": 8},
            {"metric": 3, "metric_info": {"warmup": {"score": 1}}, "metric_info/score": 4},
        ],
        "b": [
            {"metric": 2, "metric_info/warmup/score": "NaN", "metric_info/score": 3},
            {"metric": None, "metric_info/warmup/score": 0, "metric_info/score": 1},
        ],
    }.items():
        path = tmp_path / run / "JOURNAL.jsonl"
        path.parent.mkdir()
        path.write_text("\n".join(json.dumps({"data": {
            **node, "creation_time": index, "metric_info/is_lower_better": True,
        }}) for index, node in enumerate(nodes)))

    _, curves = aggregate_folder(tmp_path, interval=1)
    assert curves["batch_selected_score"] == [-8, -8]
    assert curves["batch_weighted_selected_score"] == [-3, -4]
    assert curves["avg_weighted_selected_score"] == [-5.5, -3.5]
    assert curves["max_weighted_selected_score"] == [-3, -3]
    _, curves = aggregate_folder(tmp_path, interval=1, warmup_weight=0)
    assert curves["batch_weighted_selected_score"] == curves["batch_selected_score"]
    with pytest.raises(ValueError, match="warmup_weight"):
        aggregate_folder(tmp_path, interval=1, warmup_weight=1.1)

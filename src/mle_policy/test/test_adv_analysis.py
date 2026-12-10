import math

import pytest

from src.mle_policy.src.others.adv_analysis.node_episode import path_advantages, positive_direction, top_scores


def episode(sample_id, target, metric):
    return {
        "sample_id": sample_id, "episode_id": sample_id, "parent_episode_id": None, "run_dir": "run",
        "episode_reward": target, "episode_metric_reward": metric,
    }


def test_top_scores_keep_rank_pool_and_cross_score_coverage_separate():
    episodes = [episode("b", 5, 2), episode("a", None, 2), episode("c", 1, float("nan"))]
    report = top_scores(episodes, "episode_metric_reward", [100, 25])
    full, top = report["cutoffs"]
    assert report["rankable_episodes"] == 2
    assert full["scores"]["episode_reward"] == {"episodes": 1, "weight_sum": 1.0, "mean": 5.0}
    assert top["selected_episodes"] == 1
    assert top["scores"]["episode_reward"]["mean"] is None


@pytest.mark.parametrize("norm_by_std", [True, False])
def test_positive_direction_pools_just_positive_advantages(norm_by_std):
    groups = [
        [episode("a", 10, 4), episode("b", 0, 1), episode("c", None, None)],
        [episode("d", 20, 40), episode("e", 18, 10)],
        [episode("f", 30, 0), episode("g", 31, 0)],
        [episode("h", 50, None), episode("i", 51, None)],
        [episode("j", 60, float("nan")), episode("k", 61, 0)],
        [episode("l", 70, 1)],
    ]
    trees = [{"batch": "batch", "members": group} for group in groups]
    report = positive_direction(groups, "episode_metric_reward", norm_by_std, (0, 10), None, trees)
    weight = (7 / 3) / math.sqrt(13 / 3) if norm_by_std else 7 / 3
    assert report["used_groups"] == 1
    assert report["skipped_groups"] == {
        "no_contrast": 2, "nothing_runnable": 1, "non_finite_reward": 1, "too_few_members": 1,
    }
    assert report["clipped_episodes"] == 2
    assert report["positive_weight_sum"] == pytest.approx(weight)
    assert report["weighted_training_reward"]["mean"] == 4
    assert report["scores"]["episode_reward"]["baseline"]["mean"] == 5
    assert report["scores"]["episode_reward"]["positive_weighted"]["mean"] == 10


def test_missing_target_does_not_erase_positive_weight():
    groups = [[episode("a", 2, 0), episode("b", None, 2)], [episode("c", 5, 0), episode("d", 8, 4)]]
    trees = [{"batch": "batch", "members": group} for group in groups]
    report = positive_direction(groups, "episode_metric_reward", False, None, None, trees)
    assert report["positive_episodes"] == 2
    assert report["positive_weight_sum"] == 3
    assert report["weighted_training_reward"]["mean"] == pytest.approx(10 / 3)
    assert report["scores"]["episode_reward"]["positive_weighted"] == {
        "episodes": 1, "weight_sum": 2.0, "mean": 8.0,
    }


def test_path_sum_carries_signed_weights_through_skipped_groups():
    def member(name, parent, target, metric):
        return dict(episode(name, target, metric), episode_id=name, parent_episode_id=parent, run_dir="run")

    members = [
        [member("leaf", "middle", 2, 4), member("other-leaf", "middle", 8, 0)],
        [member("middle", "root", 11, 1)],
        [member("root", None, 10, 0), member("other-root", None, 20, 2)],
    ]
    groups = [{"batch": "batch", "members": group} for group in members]
    report = positive_direction(members, "episode_metric_reward", False, None, None, tree_groups=groups)
    assert report["scores"]["episode_reward"]["positive_weighted"]["mean"] == 8
    assert report["path_sum"]["positive_episodes_by_depth"] == {1: 1, 3: 1}
    assert report["path_sum"]["scores"]["episode_reward"]["positive_weighted"]["mean"] == 11


@pytest.mark.parametrize(("parent", "message"), [("a", "Cycle"), ("missing", "Missing parent")])
def test_path_sum_rejects_broken_links(parent, message):
    groups = [{"batch": "batch", "members": [{"episode_id": "a", "parent_episode_id": parent, "run_dir": "run"}]}]
    with pytest.raises(ValueError, match=message):
        path_advantages(groups, {})


def test_path_sum_isolates_reused_episode_ids_by_tree():
    members = [dict(episode("root", 0, 0)), dict(episode("child", 0, 0), parent_episode_id="root")]
    groups = [{"batch": batch, "members": members} for batch in ("first", "second")]
    totals = path_advantages(groups, {("first", "run", "root"): 2, ("second", "run", "root"): -1})
    assert totals[("first", "run", "child")] == (2, 2)
    assert totals[("second", "run", "child")] == (-1, 2)

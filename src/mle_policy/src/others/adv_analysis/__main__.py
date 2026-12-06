"""Compare episode score ceilings, positive advantage, and proxy alignment."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from ...data.groupdata import read_groups
from ...data.selection import default_operators, eligible_members
from ...data.to_grpo import group_advantages, prepare_group_rewards

REWARD_FIELDS = ("episode_reward", "episode_metric_reward")


def summarize(entries: Iterable[tuple[float | None, float]]) -> dict[str, Any]:
    """Summarize observed scores and how much of the input weight they cover."""
    observed = [(score, weight) for score, weight in entries if score is not None and math.isfinite(score)]
    weight_sum = math.fsum(weight for _, weight in observed)
    return {
        "episodes": len(observed),
        "weight_sum": weight_sum,
        "mean": math.fsum(score * weight for score, weight in observed) / weight_sum if weight_sum else None,
    }


def top_scores(episodes: list[dict[str, Any]], rank_by: str, cuts: list[float]) -> dict[str, Any]:
    ranked = sorted(
        (episode for episode in episodes if episode[rank_by] is not None and math.isfinite(episode[rank_by])),
        key=lambda episode: (-episode[rank_by], episode["sample_id"]),
    )
    cutoffs = []
    for cut in cuts:
        selected = ranked[:math.ceil(len(ranked) * cut / 100)]
        cutoffs.append({
            "top_percent": cut,
            "selected_episodes": len(selected),
            "scores": {field: summarize((episode[field], 1.0) for episode in selected) for field in REWARD_FIELDS},
        })
    return {"rankable_episodes": len(ranked), "cutoffs": cutoffs}


def path_advantages(
    groups: list[dict[str, Any]], local: dict[tuple[str, str, str], float],
) -> dict[tuple[str, str, str], tuple[float, int]]:
    """Return (signed sum, depth), counting each episode once on its path."""
    paths = {}
    for group in groups:
        for member in group["members"]:
            tree = (group["batch"], member["run_dir"])
            key = (*tree, member["episode_id"])
            if key in paths:
                raise ValueError(f"Duplicate episode {key}")
            if "parent_episode_id" not in member:
                raise ValueError("Path analysis requires parent_episode_id; rebuild the batch groups")
            parent = member["parent_episode_id"]
            paths[key] = (*tree, parent) if parent is not None else None

    totals = {}
    for episode_id in paths:
        pending = {}
        current = episode_id
        while current is not None and current not in totals:
            if current in pending:
                raise ValueError(f"Cycle in episode ancestry: {current}")
            if current not in paths:
                raise ValueError(f"Missing parent or parent outside the same batch/run: {current} (from {episode_id})")
            pending[current] = None
            current = paths[current]
        total, depth = totals[current] if current is not None else (0.0, 0)
        for current in reversed(pending):
            total += local.get(current, 0.0)
            depth += 1
            totals[current] = (total, depth)
    return totals


def positive_direction(
    member_groups: list[list[dict[str, Any]]],
    reward_field: str,
    norm_by_std: bool,
    reward_clip: tuple[float, float] | None,
    unresolved_reward: float | None,
    tree_groups: list[dict[str, Any]],
) -> dict[str, Any]:
    skipped: Counter[str] = Counter()
    accepted = []
    clipped_episodes = 0
    for group, members in zip(tree_groups, member_groups, strict=True):
        rewards, reason, clipped = prepare_group_rewards(members, reward_field, unresolved_reward, reward_clip)
        clipped_episodes += clipped
        if reason is not None:
            skipped[reason] += 1
            continue
        advantages = group_advantages(rewards, norm_by_std)
        accepted.extend(
            ((group["batch"], member["run_dir"], member["episode_id"]), member, reward, advantage)
            for member, reward, advantage in zip(members, rewards, advantages, strict=True)
        )

    local = {key: advantage for key, _, _, advantage in accepted}
    totals = path_advantages(tree_groups, local)
    path_report = weighted_direction([
        (member, reward, totals[key][0]) for key, member, reward, _ in accepted
    ])
    path_report["positive_episodes_by_depth"] = dict(sorted(Counter(
        totals[episode_id][1] for episode_id in local if totals[episode_id][0] > 0
    ).items()))
    return {
        "used_groups": len(member_groups) - sum(skipped.values()),
        "skipped_groups": dict(skipped),
        "clipped_episodes": clipped_episodes,
        "eligible_episodes_in_used_groups": len(accepted),
        **weighted_direction([(member, reward, advantage) for _, member, reward, advantage in accepted]),
        "path_sum": path_report,
    }


def weighted_direction(rows: list[tuple[dict[str, Any], float, float]]) -> dict[str, Any]:
    positive = [(episode, reward, weight) for episode, reward, weight in rows if weight > 0]
    return {
        "positive_episodes": len(positive),
        "positive_weight_sum": math.fsum(advantage for _, _, advantage in positive),
        "weighted_training_reward": summarize((reward, advantage) for _, reward, advantage in positive),
        "scores": {
            field: {
                "baseline": summarize((episode[field], 1.0) for episode, _, _ in rows),
                "positive_weighted": summarize((episode[field], advantage) for episode, _, advantage in positive),
            }
            for field in REWARD_FIELDS
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bucket", type=Path, help="Directory containing per-batch datasets, e.g. .../batches/thinking.")
    parser.add_argument("--task", help="Analyze only this task; otherwise report each task separately.")
    parser.add_argument("--top-percent", type=float, nargs="+", default=[100, 75, 50, 20, 10])
    parser.add_argument("--operators", help="Comma-separated operators for advantage calculation, as in to_grpo.")
    parser.add_argument("--no-norm-adv-by-std", dest="norm_by_std", action="store_false")
    parser.add_argument("--reward-clip", type=float, nargs=2, metavar=("LOW", "HIGH"))
    parser.add_argument("--unresolved-reward", type=float)
    args = parser.parse_args()
    if not all(0 < cut <= 100 for cut in args.top_percent):
        parser.error("--top-percent requires percentages in (0, 100]")
    reward_clip = tuple(args.reward_clip) if args.reward_clip is not None else None
    if reward_clip is not None and not (
        all(map(math.isfinite, reward_clip)) and reward_clip[0] < reward_clip[1]
    ):
        parser.error("--reward-clip requires finite LOW < HIGH")
    if args.unresolved_reward is not None and not math.isfinite(args.unresolved_reward):
        parser.error("--unresolved-reward requires a finite value")
    operators = default_operators()
    if args.operators is not None:
        operators = {name.strip() for name in args.operators.split(",") if name.strip()}
        if not operators or operators - default_operators():
            parser.error(f"--operators must select from {', '.join(sorted(default_operators()))}")

    tasks = defaultdict(list)
    batches = sorted(args.bucket.glob("*/groups.jsonl"))
    if not batches:
        parser.error(f"expected per-batch groups.jsonl files under {args.bucket}")
    groups = [group for path in batches for group in read_groups(path.parent)]
    for group in groups:
        if args.task is None or group["task"] == args.task:
            tasks[group["task"]].append(group)
    if not tasks:
        parser.error("no groups matched the input and task filter")

    report = {}
    for task, groups in sorted(tasks.items()):
        episodes = [member for group in groups for member in group["members"]]
        member_groups = [eligible_members(group, operators) for group in groups]
        report[task] = {
            "groups": len(groups),
            "episodes": len(episodes),
            "top_scores": {field: top_scores(episodes, field, args.top_percent) for field in REWARD_FIELDS},
            "positive_directions": {
                field: positive_direction(
                    member_groups, field, args.norm_by_std, reward_clip, args.unresolved_reward,
                    tree_groups=groups,
                )
                for field in REWARD_FIELDS
            },
        }
    print(json.dumps({
        "input": str(args.bucket),
        "settings": {
            "operators": sorted(operators),
            "norm_by_std": args.norm_by_std,
            "reward_clip": reward_clip,
            "unresolved_reward": args.unresolved_reward,
        },
        "tasks": report,
    }, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

"""GRPO control: standardize endpoint validation metrics without tree credit."""

import argparse
from pathlib import Path

from ..groupdata import read_groups
from ..to_grpo import group_advantages
from .to_training import export_rows


def to_training(dataset, output):
    plan = {}
    for group in read_groups(dataset):
        paths = group['members']
        metrics = [path['metric'] for path in paths]
        if len(set(metrics)) < 2:
            continue
        advantages = group_advantages(metrics, norm_by_std=True)
        for path, advantage in zip(paths, advantages, strict=True):
            endpoint = path['episode_ids'][-1]
            plan[endpoint] = (group['group_id'], path['metric'], advantage)
    return export_rows(dataset, output, plan, prefix='grpo_')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    print(to_training(args.dataset, args.output or args.dataset / 'training_grpo.jsonl'))

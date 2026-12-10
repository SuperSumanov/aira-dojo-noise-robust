"""Export one trainer-compatible row per recorded operation on scored paths."""

import argparse
from collections import defaultdict
from math import exp, isfinite
from pathlib import Path
from statistics import fmean, pstdev

from .. import groupdata
from ..selection import default_operators, training_messages

DEFAULT_BETA = 1.0


def assign_credit(paths, beta):
    """Return endpoint rewards, episode values, and signed edge advantages."""
    if not isfinite(beta) or beta < 0:
        raise ValueError('beta must be finite and nonnegative')
    metrics = [path['metric'] for path in paths]
    peak = max(metrics)
    scale = pstdev(metrics)
    weights = [exp(-beta * ((peak - metric) / scale)) if scale and beta else 1.0 for metric in metrics]
    normalizer = fmean(weights)
    rewards = [weight / normalizer for weight in weights]

    descendants = defaultdict(list)
    parents = {}
    for path, reward in zip(paths, rewards, strict=True):
        parent = None
        for episode_id in path['episode_ids']:
            if parents.setdefault(episode_id, parent) != parent:
                raise ValueError(f'Inconsistent parent for episode {episode_id}')
            descendants[episode_id].append(reward)
            parent = episode_id
    values = {episode_id: fmean(outcomes) for episode_id, outcomes in descendants.items()}
    advantages = {episode_id: value - (1.0 if parents[episode_id] is None else values[parents[episode_id]])
                  for episode_id, value in values.items()}
    return rewards, values, advantages


def to_training(dataset, output, beta):
    plan = {}
    for group in groupdata.read_groups(dataset):
        _, values, advantages = assign_credit(group['members'], beta)
        for episode_id, advantage in advantages.items():
            if episode_id in plan:
                raise ValueError(f'Episode {episode_id} appears in multiple root groups')
            plan[episode_id] = (group['group_id'], values[episode_id], advantage)

    operators = default_operators() - {'analysis'}
    normalize_packages = groupdata.read_manifest(dataset)['normalize_packages']
    count = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('w', encoding='utf-8') as handle:
        for sample in groupdata.iter_samples(dataset):
            if sample['operator'] not in operators:
                continue
            group_id, value, advantage = plan[sample['episode_id']]
            groupdata.write_jsonl(handle, {
                'sample_id': sample['sample_id'], 'episode_id': sample['episode_id'], 'group_id': group_id,
                'batch': '', 'split': 'train', 'task': sample['task'], 'operator': sample['operator'],
                'prompt': training_messages(sample, normalize_packages), 'completion': sample['completion'],
                'reward': value, 'advantage': advantage,
            })
            count += 1
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--beta', type=float, default=DEFAULT_BETA)
    args = parser.parse_args()
    print(to_training(args.dataset, args.output or args.dataset / 'training.jsonl', args.beta))

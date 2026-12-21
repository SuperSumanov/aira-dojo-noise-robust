"""Export one trainer-compatible row per recorded operation on scored paths."""

import argparse
from collections import defaultdict
from heapq import heappush, heapreplace
from math import exp, fsum, isfinite, sqrt
from pathlib import Path
from statistics import fmean, pstdev, variance

from .. import groupdata
from ..selection import default_operators, training_messages

DEFAULT_BETA = 1.0
DEFAULT_DECAY = 0.25
DEFAULT_CLIP_TOP = 5
DEFAULT_CLIP_BOTTOM = 5


def add_credit_args(parser):
    parser.add_argument('--lambda', dest='decay', type=float, default=DEFAULT_DECAY)
    parser.add_argument('--clip-top', type=int, default=DEFAULT_CLIP_TOP)
    parser.add_argument('--clip-bottom', type=int, default=DEFAULT_CLIP_BOTTOM)


def assign_credit(paths, beta, *, decay=DEFAULT_DECAY, clip_top=DEFAULT_CLIP_TOP, clip_bottom=DEFAULT_CLIP_BOTTOM):
    """Return endpoint rewards, episode values, and signed edge advantages."""
    if not isfinite(beta) or beta < 0:
        raise ValueError('beta must be finite and nonnegative')
    metrics = [path['metric'] for path in paths]
    if not 0 <= decay <= 1:
        raise ValueError('lambda must be in [0, 1]')
    if min(clip_top, clip_bottom) < 1 or clip_top + clip_bottom > len(paths) + 1:
        raise ValueError('Invalid or overlapping reward clip ranks')
    ordered = sorted(metrics)
    low, peak = ordered[clip_bottom - 1], ordered[-clip_top]
    scale = pstdev(metrics)
    bounded = [min(peak, max(low, metric)) for metric in metrics]
    weights = [exp(-beta * ((peak - metric) / scale)) if scale and beta else 1.0 for metric in bounded]
    normalizer = fmean(weights)
    rewards = [weight / normalizer for weight in weights]

    totals = defaultdict(float)
    mass = defaultdict(float)
    parents = {}
    for path, reward in zip(paths, rewards, strict=True):
        parent = None
        for index, episode_id in enumerate(path['episode_ids']):
            if parents.setdefault(episode_id, parent) != parent:
                raise ValueError(f'Inconsistent parent for episode {episode_id}')
            weight = decay ** (len(path['episode_ids']) - index - 1)
            totals[episode_id] += weight * reward
            mass[episode_id] += weight
            parent = episode_id
    values = {key: totals[key] / mass[key] if mass[key] else 1.0 for key in parents}
    roots = [key for key, parent in parents.items() if parent is None]
    root_mass = fsum(mass[key] for key in roots)
    baseline = fsum(totals[key] for key in roots) / root_mass if root_mass else 1.0
    advantages = {episode_id: value - (baseline if parents[episode_id] is None else values[parents[episode_id]])
                  for episode_id, value in values.items()}
    return rewards, values, advantages


def to_training(dataset, output, beta, **credit):
    plan = {}
    for group in groupdata.read_groups(dataset):
        _, values, advantages = assign_credit(group['members'], beta, **credit)
        for episode_id, advantage in advantages.items():
            if episode_id in plan:
                raise ValueError(f'Episode {episode_id} appears in multiple root groups')
            plan[episode_id] = (group['group_id'], values[episode_id], advantage)

    return export_rows(dataset, output, plan)


def export_rows(dataset, output, plan, *, prefix=''):
    operators = default_operators() - {'analysis'}
    normalize_packages = groupdata.read_manifest(dataset)['normalize_packages']
    rows = []
    for sample in groupdata.iter_samples(dataset):
        if sample['operator'] not in operators or sample['episode_id'] not in plan:
            continue
        group_id, value, advantage = plan[sample['episode_id']]
        row = {
            'sample_id': sample['sample_id'], 'episode_id': sample['episode_id'], 'group_id': group_id,
            'batch': '', 'split': 'train', 'task': sample['task'], 'operator': sample['operator'],
            'prompt': training_messages(sample, normalize_packages), 'completion': sample['completion'],
            'reward': value, 'advantage': advantage,
        }
        rows.append((row, sample))

    # Sample-level whitening, matching verl's masked_whiten in compute_gae_advantage_return.
    advantages = [row['advantage'] for row, _ in rows]
    if advantages:
        mean = fmean(advantages)
        scale = sqrt(variance(advantages) + 1e-8)
        for row, _ in rows:
            row['advantage'] = (row['advantage'] - mean) / scale

    extremes = {'top': [], 'bottom': []}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('w', encoding='utf-8') as handle:
        for count, (row, sample) in enumerate(rows):
            groupdata.write_jsonl(handle, row)
            if sample['node_is_buggy'] is False:
                for name, heap in extremes.items():
                    entry = (row['advantage'] if name == 'top' else -row['advantage'], -count, row, sample)
                    if len(heap) < 20:
                        heappush(heap, entry)
                    elif entry > heap[0]:
                        heapreplace(heap, entry)
    for name, heap in extremes.items():
        with output.with_name(f'{prefix}{name}20_advantage.jsonl').open('w', encoding='utf-8') as handle:
            for _, _, row, sample in sorted(heap, reverse=True):
                groupdata.write_jsonl(handle, {**sample, **row})
    return len(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--beta', type=float, default=DEFAULT_BETA)
    add_credit_args(parser)
    args = parser.parse_args()
    print(to_training(args.dataset, args.output or args.dataset / 'training.jsonl', args.beta,
                      decay=args.decay, clip_top=args.clip_top, clip_bottom=args.clip_bottom))

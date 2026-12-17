"""Report positive path weights and weighted scores from exported training advantages."""

import argparse
import json
from math import ceil, fsum
from statistics import fmean, median
from pathlib import Path

from ...data.groupdata import read_groups


def top_scores(groups):
    paths = [path for group in groups for path in group['members']]
    result = {}
    for field in ('metric', 'score'):
        ranked = sorted((path for path in paths if path[field] is not None),
                        key=lambda path: (-path[field], path['episode_ids'][-1]))
        cuts = []
        for percent in (100, 75, 50, 20, 10):
            selected = ranked[:ceil(len(ranked) * percent / 100)]
            scores = [path['score'] for path in selected if path['score'] is not None]
            cuts.append(dict(top_percent=percent, paths=len(selected), scored_paths=len(scores),
                             metric=fmean(path['metric'] for path in selected) if selected else None,
                             score=fmean(scores) if scores else None))
        result[field] = cuts
    return result


def read_advantages(training):
    advantages = {}
    with training.open(encoding='utf-8') as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            episode_id = row['episode_id']
            if episode_id in advantages and advantages[episode_id] != row['advantage']:
                raise ValueError(f'Inconsistent advantage for episode {episode_id}')
            advantages[episode_id] = row['advantage']
    return advantages


def evaluate(groups, advantages):
    episode_ids = {episode_id for group in groups for path in group['members'] for episode_id in path['episode_ids']}
    missing = episode_ids - advantages.keys()
    if missing:
        raise ValueError(f'Missing advantages for episodes: {sorted(missing)[:3]}')
    weighted = []
    for group in groups:
        for path in group['members']:
            weight = fsum(advantages[key] for key in path['episode_ids'])
            if weight > 0:
                weighted.append((path, weight))
    return summarize(groups, weighted, [advantages[key] for key in sorted(episode_ids)])


def summarize(groups, weighted, advantages):
    mass = fsum(weight for _, weight in weighted)
    scored = [(path['score'], weight) for path, weight in weighted if path['score'] is not None]
    score_mass = fsum(weight for _, weight in scored)
    return dict(episodes=len(advantages), mean=fmean(advantages) if advantages else None,
                median=median(advantages) if advantages else None,
                paths=sum(len(group['members']) for group in groups), positive_paths=len(weighted),
                effective_paths=mass**2 / fsum(weight**2 for _, weight in weighted) if mass else 0,
                metric=fsum(path['metric'] * weight for path, weight in weighted) / mass if mass else None,
                score=fsum(score * weight for score, weight in scored) / score_mass if score_mass else None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    args = parser.parse_args()
    groups = read_groups(args.dataset)
    advantages = read_advantages(args.dataset / 'training.jsonl')
    report = dict(top_scores=top_scores(groups), training=evaluate(groups, advantages))
    print(json.dumps(report, indent=2, allow_nan=False))

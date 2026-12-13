"""Sweep beta using positive signed path sums and report weight concentration."""

import argparse
import json
from math import ceil, fsum
from statistics import fmean
from pathlib import Path

from ...data.groupdata import read_groups
from ...data.path.to_training import add_credit_args, assign_credit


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


def evaluate(groups, beta, **credit):
    weighted = []
    for group in groups:
        paths = group['members']
        _, _, advantages = assign_credit(paths, beta, **credit)
        for path in paths:
            weight = fsum(advantages[key] for key in path['episode_ids'])
            if weight > 0:
                weighted.append((path, weight))
    mass = fsum(weight for _, weight in weighted)
    scored = [(path['score'], weight) for path, weight in weighted if path['score'] is not None]
    score_mass = fsum(weight for _, weight in scored)
    return dict(beta=beta, paths=sum(len(group['members']) for group in groups), positive_paths=len(weighted),
                effective_paths=mass**2 / fsum(weight**2 for _, weight in weighted) if mass else 0,
                metric=fsum(path['metric'] * weight for path, weight in weighted) / mass if mass else None,
                score=fsum(score * weight for score, weight in scored) / score_mass if score_mass else None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--beta', type=float, nargs='+', default=[0, .125, .25, .5, 1, 2, 4])
    add_credit_args(parser)
    args = parser.parse_args()
    groups = read_groups(args.dataset)
    credit = dict(decay=args.decay, clip_top=args.clip_top, clip_bottom=args.clip_bottom)
    sweep = [evaluate(groups, beta, **credit) for beta in sorted(set(args.beta))]
    print(json.dumps(dict(top_scores=top_scores(groups), sweep=sweep, credit=credit), indent=2, allow_nan=False))

"""Sweep beta using positive signed path sums and report weight concentration."""

import argparse
import json
from math import fsum
from pathlib import Path

from ...data.groupdata import read_groups
from ...data.path.to_training import assign_credit


def evaluate(groups, beta):
    weighted = []
    for group in groups:
        paths = group['members']
        _, _, advantages = assign_credit(paths, beta)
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
    args = parser.parse_args()
    groups = read_groups(args.dataset)
    print(json.dumps([evaluate(groups, beta) for beta in args.beta], indent=2, allow_nan=False))

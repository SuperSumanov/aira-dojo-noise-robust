"""Save the last applied coefficient for each completed training stage."""

import argparse
import json
import math
from pathlib import Path
import re


def save(log, stage, expected_step):
    metric = {'grpo': 'actor/kl_coef', 'opsd': 'opsd/teacher_mix_coef'}[stage]
    pattern = re.compile(r'\bstep:(\d+) - .*?' + re.escape(metric) + r':(?:np\.float\d+\()?([^\s)]+)')
    last = None
    with (log / f'{stage}_launcher.log').open(errors='replace') as handle:
        for line in handle:
            match = pattern.search(line)
            if match:
                last = match
    if last is None or int(last[1]) != expected_step:
        raise ValueError(f'Missing {metric} at step {expected_step}')
    value = float(last[2])
    if not math.isfinite(value) or not (value > 0 if stage == 'grpo' else 0 <= value < 1):
        raise ValueError(f'Invalid {metric}: {value}')
    path = log / 'coefficients.json'
    state = json.loads(path.read_text()) if stage == 'opsd' and path.exists() else {}
    state[stage] = {'step': expected_step, metric: value}
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(state, indent=2) + '\n')
    temp.replace(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('stage', choices=['grpo', 'opsd'])
    parser.add_argument('step', type=int, nargs='?')
    args = parser.parse_args()
    if args.step is not None:
        save(args.log, args.stage, args.step)
    else:
        state = json.loads((args.log / 'coefficients.json').read_text())
        metric = 'actor/kl_coef' if args.stage == 'grpo' else 'opsd/teacher_mix_coef'
        print(state[args.stage][metric])

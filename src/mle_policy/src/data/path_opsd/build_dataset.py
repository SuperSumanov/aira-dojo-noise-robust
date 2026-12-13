"""Generate debug and layered shortcut hints on credit-weighted path draws."""

import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
from random import Random

from ..big_journal import read_nodes
from ..groupdata import write_jsonl
from ..journal import find_run_dir
from ..path.to_training import DEFAULT_BETA, add_credit_args
from .experience import candidates, collect, generate_hint


def identity(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


async def sample_rows(eligible, *, target, seed, max_path_draws, expand, batch_size):
    rng = Random(seed)
    draws = Counter()
    draw_index = 0
    rows = []
    while len(rows) < target and eligible:
        batch = []
        for _ in range(batch_size):
            if not eligible:
                break
            paths, weights = zip(*eligible.items())
            chain, = rng.choices(paths, weights=weights)
            draws[chain] += 1
            batch.append((draw_index, chain))
            draw_index += 1
            if draws[chain] == max_path_draws:
                del eligible[chain]
        results = await asyncio.gather(*(expand(index, chain) for index, chain in batch))
        for (index, chain), candidates in zip(batch, results, strict=True):
            if not candidates and len(chain) < 2:
                eligible.pop(chain, None)
            rng.shuffle(candidates)
            for candidate in candidates[:target - len(rows)]:
                rows.append(dict(candidate, path=list(chain), draw_index=index,
                                 sample_id=identity(len(rows), index, chain, candidate['hint_id'])))
            if len(rows) == target:
                break
    if len(rows) != target:
        raise ValueError(f'Only generated {len(rows)} of {target} rows; check the path cap and eligible paths')
    return rows, draws


async def generate_path_hints(jobs, nodes, clients):
    """Submit in dependency order; only overlapping shortcuts wait for each other."""
    tasks, shortcuts = [], {}
    async with asyncio.TaskGroup() as group:
        for job in jobs:
            dependencies = [shortcuts[span] for span in job.dependencies]
            task = group.create_task(generate_hint(job, nodes, clients[job.kind], dependencies))
            tasks.append(task)
            if job.kind == 'improve':
                shortcuts[job.span] = task
    return [task.result() for task in tasks]


def training_row(seed, draw_index, chain, job, model, hint):
    sample = job.sample
    key = identity(seed, draw_index, chain, sample['sample_id'], job.kind, job.span, model)
    return dict(hint_id=key, hint_model=model, hindsight_context=hint,
                source_sample_id=sample['sample_id'], source_journal=str(sample['source_journal']),
                node_step=sample['node_step'], operator=sample['operator'],
                experience_kind=job.kind, span=list(job.span), prompt=sample['prompt'])


async def build(args):
    from ..hindsight.client import ModelClient

    credit = dict(decay=args.decay, clip_top=args.clip_top, clip_bottom=args.clip_bottom)
    episodes, pool = collect(args.path_dataset, args.beta, **credit)
    requests = asyncio.Semaphore(args.concurrency)
    configs, clients, journals = {}, {}, {}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    generated = 0

    def client_for(journal, operator):
        key = journal, operator
        if key not in clients:
            if journal not in configs:
                configs[journal] = json.loads((find_run_dir(journal) / 'dojo_config.json').read_text())
            config = dict(configs[journal]['solver']['operators'][operator]['llm']['client'])
            if args.base_url is not None:
                config['base_url'] = args.base_url
            if args.model_id is not None:
                config['model_id'] = args.model_id
            clients[key] = ModelClient(config, requests)
        return clients[key]

    async def expand(draw_index, chain):
        nonlocal generated
        journal = Path(episodes[chain[0]][0]['source_journal'])
        if journal not in journals:
            journals[journal] = {node['step']: node for node in read_nodes(journal)}
        nodes = journals[journal]
        jobs = candidates(chain, episodes, nodes)
        models = {kind: client_for(journal, kind) for kind in {job.kind for job in jobs}}
        hints = await generate_path_hints(jobs, nodes, models)
        generated += len(jobs)
        if generated // 32 > (generated - len(jobs)) // 32:
            print(f'Generated {generated} hints', flush=True)
        return [training_row(args.seed, draw_index, chain, job, models[job.kind].model, hint)
                for job, hint in zip(jobs, hints, strict=True) if hint]

    rows, draws = await sample_rows(dict(pool), target=args.target_rows, seed=args.seed,
                                    max_path_draws=args.max_path_draws, expand=expand, batch_size=32)
    with args.output.open('w', encoding='utf-8') as handle:
        for row in rows:
            write_jsonl(handle, row)
    counts = Counter(tuple(row['path']) for row in rows)
    report = dict(rows=len(rows), seed=args.seed, beta=args.beta, **credit, max_path_draws=args.max_path_draws,
                  positive_paths=len(pool), distinct_hints=len({row['hint_id'] for row in rows}),
                  experience_kinds=dict(Counter(row['experience_kind'] for row in rows)),
                  paths=[dict(episodes=list(chain), draws=count, rows=counts[chain])
                         for chain, count in draws.most_common()])
    args.output.with_suffix('.sampling.json').write_text(json.dumps(report, indent=2) + '\n')
    print(f'Generated {generated} hints; wrote {len(rows)} rows', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path-dataset', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--target-rows', type=int, required=True)
    parser.add_argument('--beta', type=float, default=DEFAULT_BETA)
    add_credit_args(parser)
    parser.add_argument('--base-url')
    parser.add_argument('--model-id')
    parser.add_argument('--concurrency', type=int, default=32)
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--max-path-draws', type=int)
    args = parser.parse_args()
    if min(args.concurrency, args.target_rows) < 1 or (args.max_path_draws is not None and args.max_path_draws < 1):
        parser.error('Expected positive concurrency, target rows and optional path cap')
    asyncio.run(build(args))


if __name__ == '__main__':
    main()

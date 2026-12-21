"""Generate one hindsight context per planned, endpoint-budgeted row."""

import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path

from ..big_journal import read_nodes
from ..groupdata import write_jsonl
from ..journal import find_run_dir
from ..path.to_training import DEFAULT_BETA, add_credit_args
from .experience import collect, generate_hint, sample_rows


def identity(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


async def build(args):
    from ..hindsight.client import ModelClient

    credit = dict(decay=args.decay, clip_top=args.clip_top, clip_bottom=args.clip_bottom)
    episodes, pool, weights = collect(args.path_dataset, args.beta, **credit)
    plan, quotas, draws = sample_rows(pool, weights, args.target_rows, args.seed, args.max_path_draws)
    requests = asyncio.Semaphore(args.concurrency)
    clients, journals = {}, {}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    generated = 0

    async def generate(draw_index, chain, span):
        nonlocal generated
        journal = Path(episodes[chain[0]][0]['source_journal'])
        if journal not in clients:
            run = json.loads((find_run_dir(journal) / 'dojo_config.json').read_text())
            config = dict(run['solver']['operators']['improve']['llm']['client'])
            if args.base_url is not None:
                config['base_url'] = args.base_url
            if args.model_id is not None:
                config['model_id'] = args.model_id
            clients[journal] = ModelClient(config, requests)
            journals[journal] = {node['step']: node for node in read_nodes(journal)}
        client = clients[journal]
        sample, hint = await generate_hint(span, episodes, journals[journal], client)
        generated += 1
        if generated % 32 == 0:
            print(f'Generated {generated} hints', flush=True)
        key = identity(args.seed, draw_index, chain, span, client.model)
        return dict(hint_id=key, hint_model=client.model, hindsight_context=hint,
                    sample_id=identity(key, sample['sample_id']), source_sample_id=sample['sample_id'],
                    source_journal=str(journal), node_step=sample['node_step'], operator=sample['operator'],
                    experience_kind='single' if len(span) == 1 else 'cross', span=list(span),
                    path=list(chain), draw_index=draw_index, prompt=sample['prompt'])

    rows = await asyncio.gather(*(generate(*job) for job in plan))
    with args.output.open('w', encoding='utf-8') as handle:
        for row in rows:
            write_jsonl(handle, row)
    counts = Counter(tuple(row['path']) for row in rows)
    report = dict(rows=len(rows), seed=args.seed, beta=args.beta, **credit, max_path_draws=args.max_path_draws,
                  eligible_endpoints=len(weights), endpoint_quotas=quotas,
                  endpoint_rows=dict(Counter(row['span'][-1] for row in rows)),
                  start_rows=dict(Counter(row['span'][0] for row in rows)),
                  root_rows=dict(Counter(row['path'][0] for row in rows)),
                  distinct_spans=len({tuple(row['span']) for row in rows}),
                  distinct_hints=len({row['hint_id'] for row in rows}),
                  experience_kinds=dict(Counter(row['experience_kind'] for row in rows)),
                  paths=[dict(episodes=list(chain), draws=count, rows=counts[chain])
                         for chain, count in draws.items()])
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

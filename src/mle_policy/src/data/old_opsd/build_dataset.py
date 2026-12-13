"""Historical OPSD control only. Do not use this builder in the training pipeline.

The archived experiment generated hints for overlapping suffixes rather than
one hint per complete target episode. Keep this behavior for comparison.

Run with the repository's src on PYTHONPATH in the aira-dojo environment.
The append-only JSONL is also the resume cache. Each row retains source nodes
and the hint-extraction trace, so the contextual teacher input is reproducible.
"""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path


def candidates(nodes):
    """Include resolved debug suffixes and strictly better child improvements."""
    from ..hindsight.tree import Episode, better, episodes, operator

    by_step = {node["step"]: node for node in nodes}
    proposals = episodes(nodes)
    result = []
    for episode in proposals:
        if episode.terminal is None:
            continue
        # Archived deviation: each failed step starts a separate debug example.
        for offset in range(len(episode.steps) - 1):
            target = Episode(episode.steps[offset], episode.steps[offset:], episode.terminal)
            result.append(("debug", target, target))
    terminal_episode = {episode.terminal: episode for episode in proposals if episode.terminal is not None}
    for donor in proposals:
        root = by_step[donor.root]
        parents = root.get("parents", [])
        if operator(root) != "improve" or donor.terminal is None or not parents:
            continue
        if parents[0] not in terminal_episode:
            continue
        target = terminal_episode[parents[0]]
        if better(by_step[donor.terminal], by_step[target.terminal]):
            # Archived deviation: reuse the same donor for every target suffix, including the terminal step.
            for offset in range(len(target.steps)):
                suffix = Episode(target.steps[offset], target.steps[offset:], target.terminal)
                result.append(("improve", suffix, donor))
    return result


async def build(args):
    from ..journal import read_nodes
    from ..hindsight.client import ModelClient
    from ..hindsight.regenerate import extract_hint
    from ..hindsight.tree import operator

    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    completed = {}
    if output.exists():
        for line in output.read_text().splitlines():
            row = json.loads(line)
            completed[row["sample_id"]] = row
    requests = asyncio.Semaphore(args.concurrency)
    work = asyncio.Semaphore(args.concurrency)
    jobs = []

    async def extract(journal, config, by_step, stage, target, donor, sample_id):
        async with work:
            client_config = dict(config["solver"]["operators"][operator(by_step[target.root])]["llm"]["client"])
            if args.base_url is not None:
                client_config["base_url"] = args.base_url
            if args.model_id is not None:
                client_config["model_id"] = args.model_id
            trace = []
            hint = await extract_hint(
                stage, target, donor, by_step, ModelClient(client_config, requests), trace=trace
            )
            row = {
                "sample_id": sample_id,
                "prompt": by_step[target.root]["operators_metrics"][0]["prompt_messages"],
                "hindsight_context": hint,
                "source_journal": str(journal),
                "stage": stage,
                "operator": operator(by_step[target.root]),
                "target_steps": list(target.steps),
                "donor_steps": list(donor.steps),
                "hint_model": client_config["model_id"],
                "hint_trace": trace,
            }
            with output.open("a") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"DONE {sample_id} {stage} {journal} step={target.root}", flush=True)

    journals = set()
    for source in args.input:
        journals.update([source] if source.is_file() else source.rglob("JOURNAL.jsonl"))
    for journal in sorted(journals):
        journal = journal.resolve()
        run_dir = next(parent for parent in journal.parents if (parent / "dojo_config.json").is_file())
        config = json.loads((run_dir / "dojo_config.json").read_text())
        nodes = read_nodes(journal)
        by_step = {node["step"]: node for node in nodes}
        for stage, target, donor in candidates(nodes):
            identity = json.dumps([str(journal), stage, target.steps, donor.steps])
            sample_id = hashlib.sha256(identity.encode()).hexdigest()
            if sample_id not in completed:
                jobs.append((journal, config, by_step, stage, target, donor, sample_id))
    if args.limit is not None:
        jobs = jobs[:args.limit]
    print(f"Cached {len(completed)} pairs; extracting {len(jobs)} hints", flush=True)
    results = await asyncio.gather(*(extract(*job) for job in jobs), return_exceptions=True)
    failures = 0
    for (journal, _, _, stage, target, _, sample_id), result in zip(jobs, results, strict=True):
        if isinstance(result, BaseException):
            failures += 1
            print(f"FAILED {sample_id} {stage} {journal} step={target.root}: {result}", flush=True)
    if failures:
        raise RuntimeError(f"Failed to extract {failures} of {len(jobs)} hints")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--base-url")
    parser.add_argument("--model-id")
    parser.add_argument("--concurrency", type=int, default=32)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    asyncio.run(build(args))


if __name__ == "__main__":
    main()

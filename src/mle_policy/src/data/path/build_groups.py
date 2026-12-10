"""Build root-prompt groups directly from legacy dojo journals."""

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path

from .. import big_journal, groupdata
from ..journal import find_run_dir, read_run_meta, stable_id


@dataclass(frozen=True)
class SolutionPath:
    episode_ids: tuple[str, ...]
    metric: float
    score: float | None


def enumerate_paths(episodes):
    """Yield one root-to-endpoint prefix per solution with a finite metric."""
    by_id = {episode['episode_id']: episode for episode in episodes}
    for endpoint in episodes:
        metric = endpoint['episode_metric_reward']
        if metric is None or not isfinite(metric):
            continue
        chain = {}
        current = endpoint
        while current is not None:
            key = current['episode_id']
            if key in chain:
                raise ValueError(f'Cycle at episode {key}')
            chain[key] = None
            parent = current['parent_episode_id']
            current = by_id[parent] if parent is not None else None
        score = endpoint['episode_reward']
        yield SolutionPath(tuple(reversed(chain)), metric, score if score is not None and isfinite(score) else None)


def build(raw_dirs, output):
    output.mkdir(parents=True, exist_ok=True)
    groups = defaultdict(list)
    tasks = {}
    repairs = []
    journals = sorted({path.resolve() for root in raw_dirs for path in big_journal.iter_journal_paths(root, big_journal.DEFAULT_JOURNAL_GLOB)})
    if not journals:
        raise ValueError('No JOURNAL.jsonl files found')
    with (output / 'samples.jsonl').open('w', encoding='utf-8') as handle:
        for journal in journals:
            meta = read_run_meta(find_run_dir(journal))
            nodes = big_journal.read_nodes(journal)
            if len(nodes) > 1:
                tail = nodes[-1]
                if (tail['step'] == 0 and nodes[0]['step'] == 0
                        and not tail.get('parents') and not tail.get('operators_metrics')):
                    nodes.pop()
                    repairs.append(str(journal))
            episodes = list(big_journal.iter_episodes(journal, meta, batch_key='', nodes=nodes))
            paths = list(enumerate_paths(episodes))
            namespace = str(journal)
            by_id = {episode['episode_id']: episode for episode in episodes}
            ids = {key: stable_id(namespace, key) for path in paths for key in path.episode_ids}
            episode_groups = {}
            for path in paths:
                root = by_id[path.episode_ids[0]]
                group_id = root['group_id']
                tasks[group_id] = meta['task']
                episode_groups.update(dict.fromkeys(path.episode_ids, group_id))
                groups[group_id].append(dict(asdict(path), episode_ids=[ids[key] for key in path.episode_ids]))
            for key, episode_id in ids.items():
                parent = by_id[key]['parent_episode_id']
                for sample in by_id[key]['samples']:
                    groupdata.write_jsonl(handle, dict(
                        sample, group_id=episode_groups[key], episode_id=episode_id,
                        source_journal=namespace,
                        parent_episode_id=ids[parent] if parent is not None else None,
                        sample_id=stable_id(namespace, sample['sample_id']),
                    ))
    if not groups:
        raise ValueError('No paths with a finite validation metric')
    with (output / 'groups.jsonl').open('w', encoding='utf-8') as handle:
        for group_id, members in sorted(groups.items()):
            groupdata.write_jsonl(handle, dict(group_id=group_id, task=tasks[group_id], members=members))
    manifest = dict(journals=len(journals), groups=len(groups), paths=sum(map(len, groups.values())),
                    repaired_journals=repairs, normalize_packages=True)
    groupdata.write_manifest(output, manifest)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('raw_dirs', nargs='+', type=Path)
    args = parser.parse_args()
    print(build(args.raw_dirs, args.output))

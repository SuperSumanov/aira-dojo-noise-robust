import json

import pytest

from src.mle_policy.src.data.groupdata import read_groups
from src.mle_policy.src.data.opsd.build_dataset import weighted_candidates
from src.mle_policy.src.data.path.build_groups import build
from src.mle_policy.src.data.path.to_training import assign_credit, to_training
from src.mle_policy.src.others.adv_analysis.root_paths import evaluate


def test_tree_values_count_internal_solutions_once():
    paths = [
        dict(episode_ids=['root'], metric=0, score=2),
        dict(episode_ids=['root', 'leaf'], metric=2, score=3),
        dict(episode_ids=['other'], metric=1, score=1),
    ]
    rewards, values, advantages = assign_credit(paths, beta=1)
    assert sum(rewards) == pytest.approx(3)
    assert values['leaf'] == rewards[1]
    assert values['root'] == pytest.approx((rewards[0] + rewards[1]) / 2)
    for path in paths:
        assert sum(advantages[key] for key in path['episode_ids']) == pytest.approx(values[path['episode_ids'][-1]] - 1)
    assert evaluate([dict(members=paths)], beta=0)['positive_paths'] == 0


def test_build_groups_across_directories_and_export_once(tmp_path, run_writer, node_builder):
    for index, score in enumerate((0.6, 0.7)):
        nodes = [
            node_builder(0, calls=[], buggy=False),
            node_builder(1, calls=[('draft', 'same root', 'code'), ('analysis', 'analysis', 'reasoning')],
                         buggy=False, score=score, parents=(0,)),
            node_builder(2, calls=[('improve', 'child', 'new code')], buggy=False, score=0.8, parents=(1,)),
        ]
        for node in nodes[1:]:
            node['metric'] = node['metric_info']['score']
            node.update({f'metric_info/{key}': value for key, value in node['metric_info'].items()})
        run = run_writer(tmp_path / 'raw' / str(index), 'same-run-id', nodes)
        journal = run / 'json' / 'JOURNAL.jsonl'
        journal.parent.mkdir()
        journal.write_text(''.join(json.dumps({'data': node}) + '\n' for node in nodes))
    out = tmp_path / 'out'
    manifest = build([tmp_path / 'raw'], out)
    assert manifest['groups'] == 1
    paths = read_groups(out)[0]['members']
    assert sorted(len(path['episode_ids']) for path in paths) == [1, 1, 2, 2]
    assert to_training(out, out / 'training.jsonl', beta=1) == 4
    rows = [json.loads(line) for line in (out / 'training.jsonl').read_text().splitlines()]
    assert {row['operator'] for row in rows} == {'draft', 'improve'}
    assert len({row['sample_id'] for row in rows}) == 4
    candidates = weighted_candidates(out, beta=1, max_hints=3)
    assert len(candidates) == 2
    for entries in candidates.values():
        assert entries
        assert all(stage == 'path' and donor.terminal == 2 for stage, _, donor in entries)
        assert len({target.root for _, target, _ in entries}) == len(entries)
    assert weighted_candidates(out, beta=0, max_hints=3) == {}

import json
import statistics

import pytest

from src.mle_policy.src.data import big_journal, journal

from src.mle_policy.src.data.groupdata import read_groups
from src.mle_policy.src.data.path_opsd.experience import collect
from src.mle_policy.src.data.path.build_groups import build
from src.mle_policy.src.data.path import to_training_grpo
from src.mle_policy.src.data.path.to_training import assign_credit, to_training
from src.mle_policy.src.others.adv_analysis.root_paths import evaluate, read_advantages, top_scores


def test_evaluate_reads_exported_episode_advantages(tmp_path):
    paths = [dict(episode_ids=list('abc'[:depth]), metric=depth, score=None) for depth in range(1, 4)]
    training = tmp_path / 'training.jsonl'
    rows = [
        dict(episode_id='a', advantage=0.5), dict(episode_id='b', advantage=-1.0),
        dict(episode_id='c', advantage=0.75), dict(episode_id='a', advantage=0.5),
    ]
    training.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    report = evaluate([dict(members=paths)], read_advantages(training))
    assert report['episodes'] == 3
    assert report['mean'] == pytest.approx(statistics.fmean([0.5, -1.0, 0.75]))
    assert report['median'] == pytest.approx(0.5)
    assert report['positive_paths'] == 2
    assert report['effective_paths'] == pytest.approx(1.8)
    assert report['metric'] == pytest.approx(5 / 3)
    assert report['score'] is None


def test_read_advantages_rejects_conflicting_duplicates(tmp_path):
    training = tmp_path / 'training.jsonl'
    training.write_text('{"episode_id":"a","advantage":1}\n{"episode_id":"a","advantage":2}\n')
    with pytest.raises(ValueError, match='Inconsistent advantage'):
        read_advantages(training)


def test_evaluate_requires_all_path_episodes(tmp_path):
    training = tmp_path / 'training.jsonl'
    training.write_text('{"episode_id":"a","advantage":1}\n')
    groups = [dict(members=[dict(episode_ids=['a', 'b'], metric=1, score=None)])]
    with pytest.raises(ValueError, match='Missing advantages'):
        evaluate(groups, read_advantages(training))


def test_reference_levels_use_unweighted_paths_and_available_scores():
    paths = [dict(metric=index, score=None if index == 4 else -index, episode_ids=[str(index)])
             for index in range(5)]
    levels = top_scores([dict(members=paths)])
    assert [cut['paths'] for cut in levels['metric']] == [5, 4, 3, 1, 1]
    assert levels['metric'][2]['score'] == -2.5
    assert levels['metric'][3]['score'] is None
    assert levels['score'][3]['metric'] == 0


@pytest.mark.parametrize('reader', [journal, big_journal])
def test_first_record_per_step_in_file_order(tmp_path, reader):
    path = tmp_path / 'journal.jsonl'
    records = [dict(step=0), dict(step=28, plan='first'), dict(step=28, operators_used=['debug']),
               dict(step=31), dict(step=0)]
    path.write_text(''.join(json.dumps({'data': node} if reader is big_journal else node) + '\n'
                            for node in records))
    assert reader.read_nodes(path) == [records[0], records[1], records[3]]


@pytest.mark.parametrize('reader', [journal, big_journal])
def test_episode_warmup_mix(reader):
    node = {'metric': .8}
    assert reader._self_metric(node, True, .5) == .8
    if reader is big_journal:
        node['metric_info/warmup/score'] = 0.0
    else:
        node['metric_info'] = {'warmup': {'score': 0.0}}
    assert reader._self_metric(node, True) == .8
    assert reader._self_metric(node, True, .25) == pytest.approx(.6)
    assert reader._self_metric(node, True, 1) == 0
    assert reader._self_metric(node, False, .5) is None


def test_default_credit_settings():
    paths = [dict(episode_ids=list(range(depth)), metric=depth) for depth in range(1, 13)]
    assert assign_credit(paths, 2) == assign_credit(paths, 2, decay=0.25, clip_top=5, clip_bottom=5)


def test_distance_decay_and_rank_clipping():
    paths = [dict(episode_ids=list('abcd'[:depth]), metric=depth) for depth in range(1, 5)]
    rewards, values, _ = assign_credit(paths, 2, decay=0.5, clip_top=2, clip_bottom=2)
    assert rewards[0] == rewards[1] < rewards[2] == rewards[3]
    assert sum(rewards) == pytest.approx(4)
    assert values['a'] == pytest.approx((1.5 * rewards[0] + .375 * rewards[3]) / 1.875)
    rewards, values, _ = assign_credit(paths, 2, decay=0, clip_top=1, clip_bottom=1)
    assert values['a'] == rewards[0]
    with pytest.raises(ValueError):
        assign_credit(paths, 2, clip_top=3, clip_bottom=3)


@pytest.mark.parametrize('decay', [0, .25, 1])
def test_virtual_root_uses_discounted_endpoints_without_self_reward(decay):
    paths = [dict(episode_ids=list(chain), metric=metric) for metric, chain in enumerate(['a', 'b', 'bc'])]
    rewards, values, advantages = assign_credit(paths, 1, decay=decay, clip_top=1, clip_bottom=1)
    baseline = (rewards[0] + rewards[1] + decay * rewards[2]) / (2 + decay)
    for key in ('a', 'b'):
        assert advantages[key] == pytest.approx(values[key] - baseline)
    assert advantages['c'] == pytest.approx(values['c'] - values['b'])


def test_tree_values_count_internal_solutions_once():
    paths = [
        dict(episode_ids=['root'], metric=0, score=2),
        dict(episode_ids=['root', 'leaf'], metric=2, score=3),
        dict(episode_ids=['other'], metric=1, score=1),
    ]
    credit = dict(decay=1, clip_top=1, clip_bottom=1)
    rewards, values, advantages = assign_credit(paths, beta=1, **credit)
    assert sum(rewards) == pytest.approx(3)
    assert values['leaf'] == rewards[1]
    assert values['root'] == pytest.approx((rewards[0] + rewards[1]) / 2)
    for path in paths:
        assert sum(advantages[key] for key in path['episode_ids']) == pytest.approx(values[path['episode_ids'][-1]] - 1)
    assert evaluate([dict(members=paths)], {key: 0.0 for key in advantages})['positive_paths'] == 0


def test_build_groups_across_directories_and_export_once(tmp_path, run_writer, node_builder):
    for index, score in enumerate((0.6, 0.7)):
        nodes = [
            node_builder(0, calls=[], buggy=False),
            node_builder(1, calls=[('draft', f'root {index}', 'code'), ('analysis', 'analysis', 'reasoning')],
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
    credit = dict(decay=1, clip_top=1, clip_bottom=1)
    assert to_training(out, out / 'training.jsonl', beta=1, **credit) == 4
    rows = [json.loads(line) for line in (out / 'training.jsonl').read_text().splitlines()]
    assert {row['operator'] for row in rows} == {'draft', 'improve'}
    assert len({row['sample_id'] for row in rows}) == 4
    advantages = [row['advantage'] for row in rows]
    assert statistics.fmean(advantages) == pytest.approx(0)
    assert statistics.stdev(advantages) == pytest.approx(1, abs=1e-6)
    top = [json.loads(line) for line in (out / 'top20_advantage.jsonl').read_text().splitlines()]
    assert [row['sample_id'] for row in top] == [row['sample_id'] for row in sorted(
        rows, key=lambda row: row['advantage'], reverse=True)]
    episodes, pool, weights = collect(out, beta=1, **credit)
    assert weights and all(weight > 0 for weight in weights.values())
    assert all(episode in episodes for chain in pool for episode in chain)
    assert {span[-1] for _, spans in pool.values() for span in spans} == set(weights)
    bottom = [json.loads(line) for line in (out / 'bottom20_advantage.jsonl').read_text().splitlines()]
    assert [row['advantage'] for row in bottom] == sorted(row['advantage'] for row in rows)
    assert to_training_grpo.to_training(out, out / 'training_grpo.jsonl') == 4
    control = [json.loads(line) for line in (out / 'training_grpo.jsonl').read_text().splitlines()]
    assert sum(row['advantage'] for row in control) == pytest.approx(0)
    scores = {path['episode_ids'][-1]: path['metric'] for path in paths}
    assert {row['episode_id']: row['reward'] for row in control} == scores

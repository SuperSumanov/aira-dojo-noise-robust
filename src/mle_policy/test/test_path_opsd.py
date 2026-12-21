import asyncio
import json
from collections import Counter
from unittest.mock import AsyncMock, call

import pytest

from src.mle_policy.src.data.path_opsd.experience import candidates, extract_shortcut, generate_hint, sample_rows


def test_first_better_destination_must_also_beat_parent():
    chain = tuple('abcde')
    values = dict(zip(chain, [1.2, .7, 1., 1.5, 1.8]))
    advantages = dict(zip(chain, [.4, -.5, .3, .5, .3]))
    assert [''.join(span) for span in candidates(chain, values, advantages)] == [
        'e', 'd', 'de', 'c', 'cd', 'bcd', 'a', 'abcd',
    ]


def test_later_start_gets_last_destination_slot():
    chain = ('root', 'later')
    spans = list(candidates(chain, {'root': 1, 'later': 3}, {'root': -1, 'later': 2}))
    plan, _, _ = sample_rows({chain: (1, spans)}, {'later': 1}, target=1, seed=0)
    assert plan == [(0, chain, ('later',))]


def test_quota_is_shared_across_paths_and_distinct_spans_go_first():
    pool = {('a',): (1, [('a',)]), ('a', 'b'): (3, [('a',), ('a', 'b'), ('b',)])}
    weights = {'a': 1, 'b': 3}
    plan, quotas, draws = sample_rows(pool, weights, 7, seed=42)
    assert quotas == {'a': 2, 'b': 5}
    assert Counter(span[-1] for _, _, span in plan) == quotas
    assert len({span for _, _, span in plan[:3]}) == 3
    assert sample_rows(pool, weights, 7, seed=42) == (plan, quotas, draws)
    with pytest.raises(ValueError, match='Only planned'):
        sample_rows(pool, weights, 7, seed=42, max_path_draws=1)


@pytest.mark.parametrize('length', [1, 3, 21])
def test_full_trajectory_uses_start_prompt_and_last_code(length):
    nodes = {step: dict(plan=str(step), analysis='analysis', term_out='log', code=f'code{step}')
             for step in range(length)}
    episodes = {step: [dict(node_step=step, episode_root_step=step, episode_terminal_step=step,
                            prompt=[step], operator='improve')] for step in nodes}
    if length == 3:
        episodes[0][0]['episode_terminal_step'] = 1
        episodes[0].append(dict(node_step=1, episode_root_step=0, operator='debug'))
        del episodes[1]
    client = AsyncMock()
    client.improve_hint.return_value = {'hint': 'notes'}
    sample, hint = asyncio.run(generate_hint(tuple(episodes), episodes, nodes, client))
    payload = json.loads(client.improve_hint.await_args.args[0][1]['content'])
    assert payload['start_prompt'] == sample['prompt'] == [0]
    assert payload['destination_code'] == f'code{length - 1}'
    assert hint == 'notes'
    if length > 20:
        assert client.improve_hint.await_count == 5
        assert payload['trajectory'] == 'notes'
    else:
        assert [entry['step'] for entry in payload['trajectory']] == list(nodes)
        assert payload['trajectory'][0]['execution_output'] == 'log'


@pytest.mark.parametrize('error', [
    'JSON mode returned empty message content',
    "Invalid structured output after 1 attempt(s): 'hint' is a required property",
])
def test_shortcut_retries_invalid_answer_without_thinking(error):
    client = AsyncMock()
    client.improve_hint.side_effect = [ValueError(error), {'hint': 'direct'}]
    request = [{'role': 'user', 'content': 'episode evidence'}]
    assert asyncio.run(extract_shortcut(request, client)) == 'direct'
    assert client.improve_hint.await_args_list == [
        call(request, structured_output_retries=0),
        call(request, extra_body={'chat_template_kwargs': {'enable_thinking': False}}),
    ]

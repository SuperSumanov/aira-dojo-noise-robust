import asyncio
import json
from collections import Counter
from unittest.mock import AsyncMock, call

import pytest

from src.mle_policy.src.data.path_opsd.build_dataset import generate_path_hints, sample_rows, training_row
from src.mle_policy.src.data.path_opsd.experience import candidates, extract_shortcut, intervals, shortcut_messages


def test_intervals_use_overlapping_subintervals_and_destination_code():
    chain = (1, 2, 3, 4)
    assert list(intervals(chain)) == [[(1, 2), (2, 3), (3, 4)], [(1, 2, 3), (2, 3, 4)], [chain]]
    start_prompt = [{'role': 'system', 'content': 'Task constraints'},
                    {'role': 'user', 'content': 'Starting code'}]
    request = shortcut_messages(start_prompt, 'left', 'right', 'code4')
    assert json.loads(request[1]['content']) == {
        'start_prompt': start_prompt, 'left_shortcut': 'left', 'right_shortcut': 'right', 'destination_code': 'code4',
    }


@pytest.mark.parametrize('operator', ['draft', 'improve'])
def test_debug_uses_root_for_extraction_and_training(operator):
    nodes = {step: dict(is_buggy=step != 3, parents=[step - 1], plan='plan', code='code',
                        operators_metrics=[{'prompt_messages': [step]}]) for step in (1, 2, 3)}
    samples = [dict(node_step=step, episode_root_step=1, episode_terminal_step=3, prompt=[step],
                    sample_id=str(step), source_journal='journal', operator=operator if step == 1 else 'debug')
               for step in nodes]
    jobs = candidates(('one',), {'one': samples}, nodes)
    job, = jobs
    client = AsyncMock()
    client.debug_hint.return_value = {'hint': 'fix'}
    hint, = asyncio.run(generate_path_hints(jobs, nodes, {'debug': client}))
    payload = json.loads(client.debug_hint.await_args.args[0][1]['content'])
    assert payload['original_prompt'] == [1]
    assert [entry['step'] for entry in payload['target_trajectory']] == [1, 2, 3]
    row = training_row(0, 0, ('one',), job, 'model', hint)
    assert (row['prompt'], row['node_step'], row['operator'], row['source_sample_id']) == ([1], 1, operator, '1')
    assert row['experience_kind'] == 'debug' and row['span'] == [1, 2, 3]
    nodes[3]['parents'] = [4]
    assert not candidates(('one',), {'one': samples}, nodes)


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


async def expand(draw_index, chain):
    return [dict(hint_id=chain[0]), dict(hint_id=chain[-1])]


def test_improve_runs_alongside_debug_and_does_not_wait_for_unrelated_intervals(monkeypatch):
    chain = (1, 2, 3, 4)
    episodes = {key: [dict(node_step=key, episode_root_step=key, episode_terminal_step=key,
                           operator='improve')] for key in chain}
    episodes[1][0]['episode_terminal_step'] = 5
    episodes[1].append(dict(node_step=5, operator='debug'))
    jobs = candidates(chain, episodes, {1: dict(is_buggy=True), 5: dict(is_buggy=False, parents=[1])})

    async def check():
        release = asyncio.Event()
        started = asyncio.Event()

        async def generate(job, nodes, client, dependencies):
            if job.kind == 'debug':
                started.set()
                await release.wait()
                return 'debug'
            summaries = [await task for task in dependencies]
            if job.span == (3, 4):
                await release.wait()
            if job.span == (1, 2, 3):
                assert started.is_set()
                assert summaries == [(1, 2), (2, 3)]
                release.set()
            return job.span

        monkeypatch.setattr('src.mle_policy.src.data.path_opsd.build_dataset.generate_hint', generate)
        clients = {'debug': None, 'improve': None}
        hints = await asyncio.wait_for(generate_path_hints(jobs, {}, clients), timeout=2)
        assert hints == ['debug', (1, 2), (2, 3), (3, 4), (1, 2, 3), (2, 3, 4), chain]

    asyncio.run(check())


def test_weighted_draws_repeat_with_unique_ids_and_stable_prefix():
    def draw(target):
        return asyncio.run(sample_rows({('one',): 1, ('two',): 3}, target=target,
                                       seed=42, max_path_draws=None, expand=expand, batch_size=8))[0]

    rows = draw(1501)
    counts = Counter(row['hint_id'] for row in rows)
    assert 0.70 < counts['two'] / len(rows) < 0.80
    assert len({row['sample_id'] for row in rows}) == len(rows)
    assert draw(45) == rows[:45]


def test_same_path_drawn_twice_starts_two_independent_expansions():
    async def check():
        started = set()
        both_started = asyncio.Event()

        async def expand_draw(draw_index, chain):
            assert chain == ('same',)
            started.add(draw_index)
            if len(started) == 2:
                both_started.set()
            await both_started.wait()
            return [dict(hint_id=f'hint-{draw_index}')]

        rows, _ = await asyncio.wait_for(
            sample_rows({('same',): 1}, target=2, seed=0, max_path_draws=None,
                        expand=expand_draw, batch_size=2), timeout=2,
        )
        assert [(row['draw_index'], row['hint_id']) for row in rows] == [(0, 'hint-0'), (1, 'hint-1')]

    asyncio.run(check())


def test_path_cap_fails_when_pool_cannot_fill_target():
    with pytest.raises(ValueError, match='Only generated 4 of 5 rows'):
        asyncio.run(sample_rows({('one',): 1, ('two',): 3}, target=5,
                                seed=42, max_path_draws=1, expand=expand, batch_size=8))

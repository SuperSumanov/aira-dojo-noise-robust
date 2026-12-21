"""Select improving destinations and extract guidance from the actual search steps."""

from collections import defaultdict
import logging
from math import fsum
from random import Random

from ..groupdata import iter_samples, read_groups
from ..hindsight.regenerate import messages, summarize_trajectory, trajectory
from ..hindsight.tree import Episode
from ..path.to_training import assign_credit


def candidates(chain, values, advantages):
    """Prioritize later starts while keeping each trajectory in chronological order."""
    for index in reversed(range(len(chain))):
        key = chain[index]
        if advantages[key] > 0:
            yield (key,)
        parent = values[chain[index - 1]] if index else values[key] - advantages[key]
        threshold = max(values[key], parent)
        for end in range(index + 1, len(chain)):
            if values[chain[end]] > threshold:
                yield chain[index:end + 1]
                break


def collect(dataset, beta, **credit):
    episodes = defaultdict(list)
    for sample in iter_samples(dataset):
        episodes[sample['episode_id']].append(sample)

    pool, weights = {}, {}
    for group in read_groups(dataset):
        paths = group['members']
        rewards, values, advantages = assign_credit(paths, beta, **credit)
        for path, reward in zip(paths, rewards, strict=True):
            chain = tuple(path['episode_ids'])
            if advantages[chain[-1]] > 0:
                weights[chain[-1]] = reward
            spans = list(candidates(chain, values, advantages))
            if spans and reward > 0:
                pool[chain] = reward, spans
    if not weights:
        raise ValueError('No improving endpoints; check beta and the endpoint scores')
    return episodes, pool, weights


def sample_rows(pool, weights, target, seed, max_path_draws=None):
    """Allocate by largest remainder, then exhaust distinct spans before reusing them."""
    rng = Random(seed)
    total = fsum(weights.values())
    expected = {key: target * weight / total for key, weight in weights.items()}
    quotas = {key: int(count) for key, count in expected.items()}
    order = list(weights)
    rng.shuffle(order)
    order.sort(key=lambda key: expected[key] - quotas[key], reverse=True)
    for key in order[:target - sum(quotas.values())]:
        quotas[key] += 1

    remaining = quotas.copy()
    draws = defaultdict(int)
    plan = []
    draw_index = 0
    while len(plan) < target:
        seen = set()
        active = {chain: weight for chain, (weight, spans) in pool.items()
                  if draws[chain] != max_path_draws and any(remaining.get(span[-1]) for span in spans)}
        if not active:
            raise ValueError(f'Only planned {len(plan)} of {target} rows; check the path cap')
        while active:
            chain, = rng.choices(list(active), weights=list(active.values()))
            del active[chain]
            choices = [span for span in pool[chain][1] if remaining.get(span[-1]) and span not in seen]
            if not choices:
                continue
            draws[chain] += 1
            for span in choices:
                if remaining[span[-1]]:
                    plan.append((draw_index, chain, span))
                    remaining[span[-1]] -= 1
                    seen.add(span)
            draw_index += 1
    return plan, quotas, dict(draws)


async def generate_hint(span, episodes, nodes, client):
    steps = []
    for key in span:
        samples = episodes[key]
        root = next(row for row in samples if row['node_step'] == row['episode_root_step']
                    and row['operator'] in {'draft', 'improve', 'crossover'})
        if key == span[0]:
            sample = root
        episode = Episode(root['node_step'], tuple(sorted({row['node_step'] for row in samples})),
                          root['episode_terminal_step'])
        steps.extend(trajectory(episode, nodes))

    prompt = sample['prompt']
    if len(steps) > 20:
        steps = await summarize_trajectory('path', steps, prompt, client.improve_hint)
    request = messages(
        """Help an agent who can see only start_prompt implement destination_code directly.
Use the trajectory as private evidence. The agent has not made any later choices or seen later errors.
Only bring up history needed to explain the implementation or avoid mistakes. Write four sections:
1. Decision: recommend a concrete approach consistent with the starting task and constraints.
2. Evidence and failed attempts: cite observed results and relevant alternatives that failed.
If evidence is missing, label the recommendation as hindsight. Never invent outcomes or causal claims.
3. Detailed implementation guidance: give actionable steps, APIs, shapes, settings, data processing,
training, validation and inference details as applicable, sufficient without access to destination_code.
4. Potential bugs and prevention: state conditional triggers, symptoms, preventive fixes and checks
for this approach. Do not imply the agent has already encountered a bug.
Return {"hint": "guidance"}.""",
        dict(start_prompt=prompt, trajectory=steps, destination_code=nodes[episode.terminal]['code']),
    )
    return sample, await extract_shortcut(request, client)


async def extract_shortcut(request, client):
    """Retry malformed structured output as a direct answer."""
    try:
        result = await client.improve_hint(request, structured_output_retries=0)
    except ValueError as error:
        if not str(error).startswith('Invalid structured output') and 'JSON mode returned empty message content' not in str(error):
            raise
        logging.warning('Shortcut extraction returned invalid structured output; retrying without thinking')
        result = await client.improve_hint(
            request, extra_body={'chat_template_kwargs': {'enable_thinking': False}},
        )
    hint = result['hint'].strip()
    if not hint or hint == 'INSUFFICIENT_EVIDENCE':
        raise ValueError('Expected a nonempty shortcut hint')
    return hint

"""Small shared node handoff contract, independent of controller and quality vault."""
import hashlib
import json
import math


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


FIELDS = {'key', 'source', 'source_SHA', 'parents', 'cv', 'subscores', 'order'}


def validate_pool(pool):
    if set(pool) != {'schema', 'origin', 'selection_identity', 'nodes', 'selected_key'}:
        raise ValueError('unexpected_pool_field')
    if pool['schema'] != 1 or not pool['nodes']:
        raise ValueError('pool_schema')
    known = set()
    for i, n in enumerate(pool['nodes']):
        if set(n) != FIELDS or n['order'] != i or n['key'] in known:
            raise ValueError('node_schema_or_order')
        if hashlib.sha256(n['source'].encode()).hexdigest() != n['source_SHA']:
            raise ValueError('source_identity')
        if not all(p in known for p in n['parents']):
            raise ValueError('nonancestral_or_unknown_parent')
        vals = n['subscores']
        if len(vals) != 32 or not all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in vals):
            raise ValueError('invalid_original_selection')
        if not math.isfinite(n['cv']) or abs(sum(vals) / len(vals) - n['cv']) > 1e-12:
            raise ValueError('cv_mismatch')
        known.add(n['key'])
    if max(pool['nodes'], key=lambda n: n['cv'])['key'] != pool['selected_key']:
        raise ValueError('original_choice_mismatch')
    return pool


def make_journal(pool):
    """Use one Node object per identity: links and journal contain the same objects."""
    from dojo.core.solvers.utils.journal import Journal, Node
    from dojo.core.solvers.utils.metric import MetricValue
    validate_pool(pool)
    j = Journal()
    lookup = {}
    for n in pool['nodes']:
        node = Node(code=n['source'], id=n['key'], plan='Inherited admitted program',
                    parents=[lookup[k] for k in n['parents']],
                    metric=MetricValue(n['cv'], maximize=True), is_buggy=False,
                    _term_out=[f"Original selection32 mean: {n['cv']}; labels withheld."],
                    analysis='Inherited online evaluation, not a new measurement.')
        j.append(node)
        node.inherited_subscores = list(n['subscores'])
        lookup[n['key']] = node
    assert j.get_best_node().id == pool['selected_key']
    return j


def summary(journal):
    return [{'id': n.id, 'parents': [p.id for p in n.parents],
             'cv': n.metric.value, 'buggy': bool(n.is_buggy),
             'debug_depth': n.debug_depth, 'leaf': n.is_leaf,
             'source_chars': len(n.code),
             'evaluation_scope':'fixed selection32; labels withheld',
             'inherited_selection_subscores':getattr(n,'inherited_subscores',None)} for n in journal.nodes]


def parse_action(text, journal, inspected):
    """Reject malformed/unknown commands; do not repair or choose for the agent."""
    value = json.loads(text)
    if not isinstance(value, dict) or set(value) != {'action', 'node_id'}:
        raise ValueError('action_schema')
    action = value['action']
    if action == 'stop' and value['node_id'] is None:
        return action, None
    nodes = {n.id: n for n in journal.nodes}
    if value['node_id'] not in nodes or action not in ('inspect', 'improve', 'debug'):
        raise ValueError('unknown_action_or_node')
    node = nodes[value['node_id']]
    if action == 'inspect' and node.id in inspected:
        raise ValueError('duplicate_inspect')
    if action == 'improve' and node.is_buggy:
        raise ValueError('cannot_improve_buggy')
    if action == 'debug' and (not node.is_buggy or not node.is_leaf or node.debug_depth > 3):
        raise ValueError('invalid_debug_target')
    return action, node


def final_choice(journal, inherited):
    best = journal.get_best_node()
    new = [n for n in journal.good_nodes if n.id not in inherited]
    best_new = max(new, key=lambda n: n.metric) if new else None
    # No hindsight alternative may replace this actual original rule.
    return best, best_new


def terminal_receipt(existing, selected_key, original_deadline):
    """One worker receipt is authoritative; controller must not rewrite it."""
    if not existing or not existing.get('complete'):
        raise ValueError('worker_completion_missing')
    if existing.get('selected_key') != selected_key or existing.get('deadline') != original_deadline:
        raise ValueError('worker_completion_identity')
    return digest(existing)

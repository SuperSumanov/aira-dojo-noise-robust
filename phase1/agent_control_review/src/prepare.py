"""Export the admitted journal only. No submission, model, data or credential handling."""
from pathlib import Path
import common as c
from foundation import validate_pool

def load_pool(previous_root, plan_sha):
    """Load a trusted search snapshot and bind each candidate to its registration."""
    OLD = Path(previous_root)
    assert c.sha(OLD/'plan.safe.json') == plan_sha
    assert c.rd(OLD/'run0/closed.safe.json')['protocol_complete']
    chosen = c.rd(OLD/'run0/search/selection.private.json')
    g = chosen['result']; assert len(g['candidates']) == 21
    # Membership is the entire original admitted pool, not external quality.
    nodes = []
    for i, candidate in enumerate(g['candidates']):
        src = candidate['program']; key = c.canonical(src)
        reg = c.rd(OLD/f'run0/search/programs/{key}/registration.private.json')
        assert c.canonical(reg['source']) == key and c.digest(reg['source']) == reg['source_SHA']
        src = reg['source']
        subs = g['val_subscores'][i]
        if isinstance(subs, dict): subs = [subs[k] for k in sorted(subs, key=int)]
        nodes.append(dict(key=key, source=src, source_SHA=c.digest(src),
                          parents=[nodes[p]['key'] for p in g['parents'][i] if p is not None],
                          cv=g['val_aggregate_scores'][i], subscores=subs, order=i))
    pool = dict(schema=1, origin='37613/full-admitted-pool',
                selection_identity=c.sha(OLD/'inputs/selection.private.json'), nodes=nodes,
                selected_key=chosen['selected_key'])
    return validate_pool(pool)

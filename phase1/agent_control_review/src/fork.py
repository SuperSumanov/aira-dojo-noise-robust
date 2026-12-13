"""Shared paid prefix in the original tree vs. autonomous comparison."""
from worker import ROOT, c


def seal_shared(start,deadline,now,arm_budget=1500):
    d=ROOT/'arms/shared'
    close=c.rd(d/'controller-closed.safe.json')
    if close['reason']!='worker_complete' or close['deadline']!=deadline:raise c.Fatal('shared_incomplete')
    if not (d/'complete.safe.json').is_file():raise c.Fatal('shared_receipt_missing')
    done=c.rd(d/'complete.safe.json')
    snaps=sorted(d.glob('progress-*.private.json'));snapshot=snaps[-1]
    assert c.sha(snapshot)==close['progress_SHA'] and c.sha(d/'complete.safe.json')==close['worker_receipt_SHA']
    v=c.rd(snapshot);events=v['events']
    if done['reason']!='fork' or not events or events[-1]['status']!='valid':raise c.Fatal('no_valid_common_candidate')
    assert len(events)==done['actor_calls']<=12 and sum(e['status']=='valid' for e in events)==1
    assert events[-1]['key']==v['best_new_key']
    # The same immutable shared transcript is presented to both branch agents as data.
    transcript=[]
    for i,e in enumerate(events,1):
        tx=d/f'calls/actor-{i:06d}'
        content=c.rd(tx/'result.private.json')['payload']['content']
        message=c.rd(d/f'observation-{i:03d}.private.json')['message']
        if c.digest(message)!=e['observation_SHA']:raise c.Fatal('shared_observation_identity')
        transcript.append(dict(call=i,reply=content,observation=message))
    w=c.rd(ROOT/'node-pool.private.json')
    idx=next(n['order'] for n in w['nodes'] if n['key']==w['selected_key'])
    view=dict(history=c.rd(ROOT/'history.private.json')[idx],transcript=transcript,last_result=v['last_result'],
              common_node=events[-1]['node'],common_source=v['best_new_source'])
    assert view['last_result']==transcript[-1]['observation']
    c.put(ROOT/'fork.private.json',view)
    ended=now()
    charged=ended-start
    if charged<=0 or charged>deadline-start:raise c.Fatal('common_phase_over_budget')
    c.put(ROOT/'fork.safe.json',dict(snapshot=snapshot.name,snapshot_SHA=close['progress_SHA'],
        view_SHA=c.digest(view),calls=len(events),asset=v['inherited_pool_SHA'],start=start,deadline=deadline,
        end=ended,charged=charged,remaining=arm_budget-charged))
    return arm_budget-charged

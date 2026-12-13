"""Structural admission only: no outcome-based release or partial scientific output."""
from flow import *
def cap(k):
    return {'pair':(0,6),'X':(1,35),'A':(1,32),'B':(1,32),'C':(40,1400),'continue':(80,2800),'restore':(0,0)}.get(k)
def inspect_step(path,deadline):
    from collections import Counter
    count=Counter()
    # Each unique physical attempt has a pre-send record. A crash cannot reserve another.
    for intent in path.glob('calls/**/attempt-*.safe.json'):
        d=intent.parent;v=rd(intent)
        require(v['attempt']==0 and v['absolute_deadline']==deadline and v['monotonic']<deadline,'attempt_cap')
        role='actor' if d.name.startswith('actor-')else 'task'
        count[role+'_reserved']+=1
        identity=rd(d/'identity.private.json')['signature']
        req=list(d.glob('transport-0/*.request.private.json'))
        rec=list(d.glob('transport-0/*.receipt.safe.json'))
        require(len(rec)<=len(req)<=1,'wire_count')
        if req:
            count[role]+=1
            m=rd(req[0]);payload=m['payload']
            require(m['role']==role and m['request_SHA']==digest(payload),'payload_hash')
            common=dict(model_identity=rd(ROOT/'inference-identity.safe.json'),payload=payload,role=role,
                   cohort=None,program=None,row=None)
            agent=role=='actor'
            if agent:
                view=getobj(path/'view.private.json')
                require(view['messages']==payload['messages']and payload['seed']==view['rng']+1,'view_parity')
            else:
                require(m['row_index']==int(d.name) and d.parent.parent.name in ('panel','selection','feedback'),'no_other_cohort')
                common.update(cohort=d.parent.parent.name,program=d.parent.name,row=int(d.name))
            require(m['prompt_tokens']+payload['max_tokens']<=65536 and payload['model']=='qwen3.8-27b'and
                payload['max_tokens']==(8192 if agent else 192)and payload['temperature']==(.7 if agent else 0)
                and payload['chat_template_kwargs']==dict(enable_thinking=False) and (agent or payload['seed']==49),'contract')
            require(digest(common)==identity,'ledger_identity')
            if rec:
                w=rd(rec[0])
                require(w['request_SHA']==m['request_SHA'] and w['response_SHA']==sha(d/'transport-0/00001.response.private.json')
                     and w['validated_monotonic']<deadline,'wire_receipt')
                count[role+'_completed']+=1
            else:count[role+'_unconfirmed']+=1
        if frame(d).exists():
            du.committed(frame(d),identity,deadline);count[role+'_ledger']+=1
    require(count['actor_reserved']<=1,'step_actor_cap')
    return count
def phase_check(i,k,src,qual=False):
    from collections import Counter
    d=phasefile(key_of(i,k))
    health_fault(d)
    spec=getobj(d/'spec.private.json')
    v=records(d);limit=spec['deadline']
    require(spec['phase']==k and spec['slot']==i and spec['source']==src and spec['state']==digest(state(src)),'parent_view')
    require(v['commits']==[sha(x) for x in event_paths(d)] and v['spec']==sha(d/'spec.private.json')and
            v['n']==len(v['commits'])<=spec['cap'],'phase_checkpoint')
    if k!='tail':
        require(abs(limit-spec['start']-{'pair':720 if qual else 510,'X':720,'A':780,'B':780,'C':1500,'restore':160,'continue':2520}[k])<.001,'budget_length')
    if k in ('C','continue','tail','restore'):
        require(digest(state(key_of(i,k)))==v['trunk'],'trunk_hash')
    if k=='B':
        reveal=getobj(d/'reveal.private.json')
        require(spec['disclosure'] is None and v['closed']<=reveal['exposed'] and
                reveal['after_close']==sha(d/'out.private.json'),'delay')
    counts=Counter()
    for j,ev in enumerate(read_events(d)):
        require(ev['step']==j,'step_index')
        a=d/f's-{j:03}';b=getobj(a/'begin.private.json')
        require(b['deadline']==limit and b['seed']==rng(i,k,j),'clock_seed')
        if ev.get('node'):
            y=ev['node']
            frozen=getobj(a/'inputs.lock')
            require(len(y['wire'])==32 and len(y['scores'])==32 and len(y['pred'])==32 and
                    frozen['code']==y['key']==canon(y['code']) and
                    frozen['rows']==digest(rd(stamp(a,'selection',y['key'],cvset()))) and
                    ev['selected_at']<limit and abs(sum(y['scores'])/32-y['cv'])<1e-12,'freeze_before_scoring')
        counts.update(inspect_step(a,limit))
    require(len(list(d.glob('s-*/begin.private.json')))==v['n'],'unclosed_attempt')
    ac,tc=cap(k) or (spec['cap'],spec['cap']*35)
    require(counts['actor_reserved']<=ac and counts['task_reserved']<=tc,'physical_limit')
    return counts
def acceptance(qual):
    from collections import Counter
    total=Counter();src=None
    book=rd(ROOT/'window.safe.json');last=book['t0'];nc=0
    for i in range(1 if qual else 12):
        z=getobj(ROOT/f'slot-{i:02}.private.json')
        require(z['bank']==digest(state(src)) and z['order']==ordering(i)and z['panel']==digest(pick(i)),'slot_order')
        for k in 'pair',*ordering(i):
            d=phasefile(key_of(i,k))
            spec=getobj(d/'spec.private.json')
            require(spec['start']>=last and spec['deadline']<=book['end'],'serial_bound')
            last=records(d)['closed']
            total.update(phase_check(i,k,src,qual))
        x=stage_out(i,'X')
        prefix=proposal(phasefile(key_of(i,'X')))
        a,b,c0=[getobj(phasefile(key_of(i,k))/'spec.private.json') for k in 'ABC']
        require(a['state']==b['state']==c0['state'] and a['proposal']==b['proposal']==prefix and
            c0['proposal']is None and c0['disclosure']is None and a['disclosure']==evidence(x)
            and a['panel']==b['panel']==c0['panel'],'branch_binding')
        for k in 'AB':
            p=phasefile(key_of(i,k))/'s-000/view.private.json'
            if not p.exists():continue
            v=getobj(p);msg=json.loads(v['messages'][-1]['content'])
            require(set(msg)=={'P','H','observations','X','plan','context','X_new_observation'} and
                    msg['X']==prefix.get('code') and msg['plan']==prefix.get('plan') and
                    msg['X_new_observation']==(evidence(x) if k=='A' else None)and v['rng']==paired(i),'view_content')
        src=key_of(i,'C')
        if qual:
            require(evidence(x) is not None and all(stage_out(i,k).get('node')for k in 'XAB'),'qualification_no_valid_path')
            require(len(read_events(phasefile(src)))==1 and total['actor']==4 and total['actor_completed']==4,'qualification_actors')
            require(getobj(phasefile(src)/'s-000/view.private.json')['messages'],'ordinary_call')
            require(state('00-restore')==state(src),'actual_resume')
            total.update(phase_check(i,'restore',src,True))
            require(total['actor_reserved']<=12 and total['task_reserved']<=160,'qual_cap')
        else:
            require(getobj(ROOT/f'slot-{i:02}.closed.safe.json')['elapsed']<=7200,'period_cap')
            total.update(phase_check(i,'continue',src))
            src=key_of(i,'continue');nc+=records(phasefile(src))['n']
            last=records(phasefile(src))['closed']
    if not qual:
        if phasefile('12-tail').exists():
            total.update(phase_check(12,'tail',src))
            require(getobj(phasefile('12-tail')/'spec.private.json')['cap']==960-nc,'tail_allowance')
            src='12-tail'
        research=rd(ROOT/'research.safe.json')
        require(research['source']==src and research['stages']==12 and research['elapsed']>=86400-13 and
               total['actor_reserved']<=1476 and total['task_reserved']<=51660,'formal_limits')
    return dict(ok=True,counts=dict(total),end_trunk=sha(phasefile(src)/'trunk.private.json'))

"""Append-only phase controller. C and its continuation alone modify the next trunk."""
from engine import *
import contextlib, socket
def rootnodes():
    ns=copy.deepcopy(initial())
    wires=rd(D/'inherited.private.json')
    for n in ns:
        n['wire']=wires[n['key']]
    return ns
def default_panel(ns):
    h=best(ns)
    return dict(trigger=False,reason='panel_unavailable',p=h,h=h,H=[],P=[],roles=[])
def compact(ev):
    z={k:ev[k]for k in ['op','target','status','parent','candidate','cv','observation','diagnostic_error']if k in ev}
    return z
def phasefile(name):return ROOT/'work'/name
def event_paths(d):return sorted(d.glob('s-*/commit.private.json'))
def read_events(d):return [getobj(k) for k in event_paths(d)]
def proposal(d):
    f=d/'s-000/proposal.private.json'
    return getobj(f) if f.exists()else {}
def records(d):
    cp=d/'out.private.json'
    if cp.exists():return getobj(cp)
    raise c.Fatal('no_phase_output')
def bundle(ns,recent):
    return dict(nodes=ns,recent=recent[-3:])
def state(name):
    return getobj(phasefile(name)/'trunk.private.json') if name else bundle(rootnodes(),[])
def latest(spec):
    z=state(spec['source'])
    require(digest(z)==spec['state'],'fork_identity')
    return z
def checkpoint(ns,history,events,phase):
    for ev in events:
        outcome(ns,ev);history.append(compact(ev))
    return bundle(ns,history)
def assess_draft(d):
    path=d/'accepted.private.json'
    if path.exists():return getobj(path)
    return {}
def capture(d,i,reason):
    path=d/f's-{i:03}'
    partial=assess_draft(path)
    ev=partial or dict(status=reason,op='incomplete',step=i)
    ev['cutoff']=True
    return ev
def publish_event(d,ev):
    path=d/f"s-{ev['step']:03}";path.mkdir(exist_ok=True)
    receipt=path/'commit.private.json'
    if not receipt.exists():lock(receipt,ev)
    else:require(getobj(receipt)==ev,'event_double_commit')
def process(d,epoch):
    spec=getobj(d/'spec.private.json')
    ns=latest(spec)['nodes'];kind=spec['phase'];i=spec['slot']
    panel=spec['panel'];qs=pick(i)
    events=read_events(d)
    recent=copy.deepcopy(spec['recent'])
    for pos,ev in enumerate(events):
        require(ev['step']==pos,'step_order')
        outcome(ns,ev);recent.append(compact(ev))
    end=spec['deadline'];cap=spec['cap']
    if events and (events[-1].get('cutoff')or events[-1]['status']=='stop'):return 'prior_exit'
    for j in range(len(events),cap):
        if end-clock()<12:return 'deadline'
        sd=d/f's-{j:03}';sd.mkdir(exist_ok=True)
        # Result-delivery gate. Neither arm gets mutable X journal fields.
        x=spec.get('proposal',{})
        hint=spec.get('disclosure') if kind=='A' else None
        c.guard(0)
        cl=DCClient(sd/'calls',end,rng(i,kind,j),epoch,{'pair':6,'X':35,'A':32,'B':32}.get(kind,35),kind!='pair')
        if not (sd/'begin.private.json').exists():
            lock(sd/'begin.private.json',dict(epoch=epoch,start=clock(),seed=cl.seed,step=j,phase=kind,slot=i,deadline=end))
        try:
            if (sd/'accepted.private.json').exists():
                ev=assess_draft(sd)
                if kind=='X':
                    z=score(ev['node']['code'],qs,cl,'feedback')
                    ev.update(probe=z,novel=novel(ns,ev['node'],panel,z));ev['node']['hist']=z
            else:
                ev=take_step(ns,panel,kind,qs,cl,recent,x,hint,j,cap,KIND=='qual')
        except c.Exhausted:
            ev=capture(d,j,'censored')
        except c.CandidateError as ex:
            ev=assess_draft(sd) or dict(status='rejected',op=kind,step=j)
            ev['diagnostic_error']=str(ex)[:300]
        c.guard(0)
        lock(sd/f'usage-{epoch}.safe.json',dict(logical=cl.ledger.counts,actor=cl.actor_calls,tasks=cl.task_calls))
        if clock()>=end:
            ev=capture(d,j,'censored')
        if kind=='X'and not panel['trigger']:ev['declared']=False
        ev['finished']=clock()
        publish_event(d,ev)
        outcome(ns,ev);recent.append(compact(ev));events.append(ev)
        if ev['status']=='stop':return 'stop'
        if ev.get('cutoff'):return 'deadline'
    return 'cap'
def child(name,epoch):
    d=phasefile(name)
    try:
        c.setup()
        reason=process(d,epoch)
        lock(d/'worker.private.json',dict(reason=reason,deadline=getobj(d/'spec.private.json')['deadline'],n=len(event_paths(d))))
        return 0
    except BaseException as exc:
        save(d/f'error-{epoch}.safe.json',c.error(exc));return 2
def health_fault(d):
    files=list(d.glob('error-*.safe.json'))+list(d.glob('s-*/fatal-signals/*.safe.json'))
    if files:raise c.Fatal('worker_integrity_fault')
def finish_phase(d,reason):
    # Only the controller owns out/trunk. Never replace a worker completion.
    spec=getobj(d/'spec.private.json');health_fault(d)
    if (d/'out.private.json').exists():
        r=records(d)
        require(r['spec']==sha(d/'spec.private.json')and r['commits']==[sha(p)for p in event_paths(d)],'close_identity')
        return r
    events=read_events(d)
    if len(events)<spec['cap'] and (d/f's-{len(events):03}/begin.private.json').exists():
        publish_event(d,capture(d,len(events),'deadline_censored_inflight'))
        events=read_events(d)
    require(len(events)<=spec['cap'],'phase_overflow')
    out=dict(spec=sha(d/'spec.private.json'),commits=[sha(p)for p in event_paths(d)],n=len(events),
         reason=reason,closed=clock(),deadline=spec['deadline'])
    if spec['phase'] in ('C','continue','tail','restore'):
        z=latest(spec)
        if spec['phase']=='C':
            panel=spec['panel']
            for f in ['H','P']:
                if f=='P' and panel['p']==panel['h']:continue
                z['nodes'][panel[f.lower()]]['hist']+=panel[f]
        data=checkpoint(z['nodes'],z['recent'],events,spec['phase'])
        confirm(data['nodes'])
        lock(d/'trunk.private.json',data);out['trunk']=digest(data)
    lock(d/'out.private.json',out)
    return out
def spec_for(name,k,slot,src,duration,cap,panel,prior,extra,hard):
    d=phasefile(name);d.mkdir(parents=True,exist_ok=True)
    z=state(src);start=clock()
    end=min(start+duration,hard)
    params=dict(phase=k,slot=slot,source=src,state=digest(z),cap=cap,panel=panel,
                proposal=prior,disclosure=extra if k=='A' else None,
                recent=z['recent'] if k in ('C','continue','tail','restore')else [])
    f=d/'spec.private.json'
    if f.exists():
        spec=getobj(f)
        require(all(spec[q]==v for q,v in params.items()) and spec['deadline']<=hard,'recovery_spec')
        return spec
    require(k=='tail' or end>=start+duration-.001,'insufficient_full_segment')
    return lock(f,dict(**params,start=start,deadline=end))
def key_of(i,k):return f'{i:02}-{k}'
def stage_out(i,k):
    d=phasefile(key_of(i,k))
    events=read_events(d)
    return events[0] if events else {}
def lifecycle(name,spec,invoke):
    d=phasefile(name)
    if (d/'out.private.json').exists():return finish_phase(d,'already')
    if not(d/'worker.private.json').exists() and spec['deadline']>clock():
        invoke(name,spec)
    if (d/'worker.private.json').exists():
        end=getobj(d/'worker.private.json')
        require(end['deadline']==spec['deadline'] and end['n']==len(event_paths(d)),'worker_binding')
        reason=end['reason']
    else:
        require(clock()>=spec['deadline'],'no_receipt_before_deadline')
        reason='deadline'
    return finish_phase(d,reason)
def execute_window(budget,invoke,observe=lambda:None,simulate=False):
    t0=budget['t0'];limit=budget['end'];qual=KIND=='qual'
    require(qual or abs(limit-t0-86400)<.001,'window')
    src=None;reserve_calls=0;completed=[]
    def do(i,k,ref,duration,cap,panel=None,x=None,extra=None):
        observe()
        name=key_of(i,k)
        spec=spec_for(name,k,i,ref,duration,cap,panel,x,extra,limit)
        if k=='B':require(spec['disclosure']is None,'B_leak')
        v=lifecycle(name,spec,invoke)
        observe()
        return v
    for i in range(1 if qual else 12):
        start=ROOT/f'slot-{i:02}.private.json'
        if not start.exists():lock(start,dict(opened=clock(),source=src,order=ordering(i),bank=digest(state(src)),panel=digest(pick(i))))
        slot=getobj(start)
        require(slot['source']==src and slot['order']==ordering(i)and slot['bank']==digest(state(src))and slot['panel']==digest(pick(i)),'slot_anchor')
        do(i,'pair',src,720 if qual else 510,1)
        panel=stage_out(i,'pair').get('panel') or default_panel(state(src)['nodes'])
        prefix=None;observe_x=None
        for phase in slot['order']:
            if phase=='C':
                do(i,'C',src,1500,1 if qual else 40,panel)
            elif phase=='X':
                do(i,'X',src,720,1,panel)
                prefix=proposal(phasefile(key_of(i,'X')))
                observe_x=evidence(stage_out(i,'X'))
            else:
                require(prefix is not None,'branch_before_prefix')
                do(i,phase,src,780,1,panel,prefix,observe_x if phase=='A' else None)
                if phase=='B':
                    bp=phasefile(key_of(i,'B'))
                    receipt=bp/'reveal.private.json'
                    if not receipt.exists():lock(receipt,dict(after_close=sha(bp/'out.private.json'),exposed=clock(),feedback=observe_x))
                    require(getobj(receipt)['after_close']==sha(bp/'out.private.json') and getobj(receipt)['feedback']==observe_x,'reveal_binding')
        # Only C reaches continuation.
        local=key_of(i,'C')
        # The full result stays in a private file, even if this controller is restarted.
        end_receipt=ROOT/f'local-{i:02}.private.json'
        put(end_receipt,dict(original=slot['bank'],C=records(phasefile(local))['trunk'],
            closures={k:sha(phasefile(key_of(i,k))/'out.private.json') for k in 'XABC'}))
        if qual:
            do(i,'restore',local,160,0,panel)
            require(state(key_of(i,'restore'))==state(local),'qual_resume_mismatch')
            break
        used=do(i,'continue',local,2520,80,panel)
        reserve_calls+=80-used['n'];src=key_of(i,'continue')
        completed.append(i)
        endpath=ROOT/f'slot-{i:02}.closed.safe.json'
        if not endpath.exists():
            dt=clock()-slot['opened']
            require(dt<=7200,'segment_wall_exceeded')
            lock(endpath,dict(slot=i,elapsed=dt,done=True,utc=time.time()))
    if qual:return dict(stages=1,source=local,passed_control=True)
    if clock()<limit and reserve_calls:
        panel=stage_out(11,'pair').get('panel') or default_panel(state(src)['nodes'])
        # Tail uses only the unused continuation calls. It is never a local result.
        d=phasefile(key_of(12,'tail'))
        if not (d/'out.private.json').exists() or clock()<limit:
            do(12,'tail',src,max(0.,limit-clock()),reserve_calls,panel)
            src=key_of(12,'tail')
    elif (phasefile(key_of(12,'tail'))/'out.private.json').exists():src=key_of(12,'tail')
    require(len(completed)==12,'missing_segments')
    ended=clock()
    if ended<limit-13:raise c.Fatal('early_end_not_full_window')
    return dict(stages=12,source=src,remaining_at_exit=max(0,limit-ended),tail_allowance=reserve_calls)

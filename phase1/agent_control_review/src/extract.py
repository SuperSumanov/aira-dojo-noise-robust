"""Single, post-cohort readout. No model, candidate execution, query text or raw log export."""
from flow import *
import statistics as stat
def differences(left,right):
    if not left or not right:return None
    return dict(code=left['key']!=right['key'],input=left['wire']!=right['wire'],
        prediction=left['pred']!=right['pred'],gap=left['cv']-right['cv'])
def new_behavior(y,others):
    if not y:return False
    return all(y['key']!=p['key']and y['wire']!=p['wire']and
        (y['pred']!=p['pred'] if p.get('pred') else y['scores']!=p['scores'])for p in others)
def late(step):
    path=step/'inputs.lock'
    return path.exists()
def role(n):
    return {'id':n['key'],'cv':n['cv']}
def check_candidate(d,ev):
    n=ev.get('node')
    if not n:return
    step=d/f"s-{ev['step']:03}"
    qs=cvset()
    for q,w,pr,sc in zip(qs,n['wire'],n['pred'],n['scores'],strict=True):
        path=step/'calls'/'task/selection'/n['key']/str(q['row_index'])
        result=du.committed(path/'result.private.json')
        require(result['request_SHA']==w and result['finish_reason']=='stop','quality_identity')
        y=c.setup().load().sp.extract_answer(result['content'],q['context']) if result['content'] else ''
        require(pr==digest(y) and abs(c.score(y,labels()[str(q['row_index'])])-sc)<1e-12,'quality_parity')
    require(abs(n['cv']-sum(n['scores'])/32)<1e-12,'mean_identity')
def row(run,i):
    loc=lambda k:run/'work'/key_of(i,k)
    val=lambda k:(read_events(loc(k))or[dict(status='empty')])[0]
    origin=getobj(run/f'slot-{i:02}.private.json')
    ns=getobj(run/'work'/origin['source']/'trunk.private.json')['nodes'] if origin['source'] else rootnodes()
    incumbent=ns[best(ns)]
    panel=getobj(loc('C')/'spec.private.json')['panel']
    x,a,b=map(val,'XAB')
    for k in 'XABC':
        for ev in read_events(loc(k)):check_candidate(loc(k),ev)
    node_x=x.get('node');ya=a.get('node');yb=b.get('node')
    pool=ns+([node_x]if node_x else [])
    K=pool[best(pool)]
    win=lambda h,n:n if n and n['cv']>h['cv'] else h
    A=win(K,ya);B1=win(K,yb)
    cpool=getobj(loc('C')/'trunk.private.json')['nodes']
    C=cpool[best(cpool)]
    def eventtime(k,name):
        p=loc(k)/'s-000'/name
        return p.stat().st_mtime_ns if p.exists()else None
    diff=differences(ya,yb)
    x_observed=evidence(x) is not None
    def timeline(k):
        p=loc(k)/'s-000'
        rec=p/'calls/actor-000001/transport-0/00001.receipt.safe.json'
        return dict(sent=(rec.with_name('00001.request.private.json')).exists(),
          reply=rd(rec)['validated_monotonic'] if rec.exists()else None,
          proposal=eventtime(k,'proposal.private.json'),inputs=eventtime(k,'inputs.lock'),
          completion=records(loc(k))['closed'],evaluated=val(k).get('selected_at'))
    t={k:timeline(k)for k in 'XAB'}
    t['B_reveal']=getobj(loc('B')/'reveal.private.json')['exposed']
    codes=[y['key']for y in ns]
    yfresh=[new_behavior(y,pool)for y in [ya,yb]]
    valid_pair=diff is not None
    novel_response=bool(valid_pair and diff['input'] and diff['prediction'] and diff['code'])
    langs={}
    for lang in sorted({q['language']for q in cvset()}):
        def score_lang(n):return stat.mean(v for q,v in zip(cvset(),n['scores'],strict=True)if q['language']==lang)
        langs[lang]=dict(ab=score_lang(A)-score_lang(B1),ac=score_lang(A)-score_lang(C))
    return dict(slot=i,order=origin['order'],state=origin['bank'],panel=origin['panel'],
          P=role(ns[panel['p']]),I=role(incumbent),K=role(K),A=role(A),B=role(B1),C=role(C),
          X=role(node_x)if node_x else None,YA=role(ya)if ya else None,YB=role(yb)if yb else None,
          has_edge=ns[panel['p']]['cv']<incumbent['cv'],trigger=panel['trigger'],panel_roles=panel.get('roles',[]),
          plan=bool(x.get('declared')),isolated=bool(x.get('isolated')),new_receipts=x.get('novel'),
          delivered=bool(x_observed and t['A']['sent']and t['A']['reply']),valid_pair=valid_pair,
          YA_novel=yfresh[0],YB_novel=yfresh[1],changed=diff,changed_behavior=novel_response,
          diagnostic_state=bool(x_observed and novel_response),timeline=t,
          status={k:[z['status'] for z in read_events(loc(k))]for k in ('pair','X','A','B','C','continue')},
          direct=K['cv']-incumbent['cv'],afterA=A['cv']-K['cv'],afterB=B1['cv']-K['cv'],
          ab=A['cv']-B1['cv'],ac=A['cv']-C['cv'],languages=langs)
def summary(rows):
    assert len(rows)==12
    def series(field):
        v=[r[field] for r in rows if r[field]is not None]
        n=len(v);s=sum(v);e=max(0,max(v,default=0))
        return dict(n=n,lower=(s-(12-n))/12,upper=(s+(12-n))/12,
            wins=sum(t>0 for t in v),losses=sum(t<0 for t in v),ties=v.count(0),
            mean=stat.mean(v)if n else None,median=stat.median(v)if n else None,
            drop_max_lower=(s-(12-n)-e)/11,
            complete_pair_only=sum(r[field]for r in rows if r['valid_pair'] and r[field]is not None))
    ab,ac=series('ab'),series('ac')
    y=[r['changed']['gap']for r in rows if r['valid_pair']]
    x={r['X']['id']for r in rows if r['diagnostic_state']and r['delivered']}
    hit=[r['slot']for r in rows if r['afterA']>0 and r['valid_pair']and r['diagnostic_state']and r['delivered']and r['YA_novel']]
    ok=len(x)>=2 and len(hit)>0 and sum(y)>0 and all(m['lower']>0 and m['drop_max_lower']>0 and m['complete_pair_only']>0 for m in (ab,ac))
    return dict(ab=ab,ac=ac,distinct_informative=len(x),hit=hit,paired_y_mean=stat.mean(y)if y else None,
          y_pairs=len(y),unique_p_h=len({(r['P']['id'],r['I']['id'])for r in rows}),
          eligible=ok,counts={k:sum(bool(v[k])for v in rows)for k in ('has_edge','trigger','plan','isolated','X','delivered','YA','YB','valid_pair','changed_behavior','diagnostic_state','YA_novel')})

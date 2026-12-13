"""Qualified transport and pure decision primitives. No terminal endpoints."""
from assets import *
import ast,math,re,copy,random,itertools,signal
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
KIND=os.environ.get('DC_KIND','qual')
ROOT=D/KIND
import worker as old, durable as du, common as c
from foundation import make_journal,final_choice,validate_pool
from candidate_runner import validate
c.R=ROOT;c.PORTS=[PORT[KIND]]*2
seed=SEED[KIND]
clock=time.monotonic
def require(check,msg):
    if not check:raise c.Fatal(msg)
def canon(code):return old.canonical(code)
def put(p,v):return du.once(p,v)
def digest(obj):return c.digest(obj)
def flow(*args):return int(digest([seed,*args])[:7],16)
def pick(i):
    return random.Random(flow('panel',i)).sample(feedback(),3)
def ordering(i):
    # 6 orders twice, reversed order of blocks for run2. X before both Y, C never inherits a trial.
    orders=['ABC','BCA','CAB','BAC','ACB','CBA']
    val=orders[(i+(3 if KIND=='run2' else 0))%6]
    return ('CX'+val[1:] if val.startswith('C')else 'X'+val)
@lru_cache(None)
def feedback():return rd(ROOT/'inputs/feedback.private.json')
@lru_cache(None)
def cvset():return rd(ROOT/'inputs/selection.private.json')
@lru_cache(None)
def labels():return rd(ROOT/'trusted/search-labels.private.json')
@lru_cache(None)
def base():return rd(ROOT/'inputs/P-token-ledger.private.json')['search']
@lru_cache(None)
def initial():
    pool=validate_pool(rd(ROOT/'node-pool.private.json'))
    history=rd(ROOT/'history.private.json')
    rows=[]
    for n,f in zip(pool['nodes'],history,strict=True):
        require(f['node']==n['order'] and n['key']==canon(n['source']),'pool_bind')
        parents=[next(i for i,x in enumerate(rows) if x['key']==k) for k in n['parents']]
        rows.append(dict(key=n['key'],code=n['source'],cv=n['cv'],scores=n['subscores'],
            parent=parents[0] if parents else None,hist=f['records'],wire=None,pred=None))
    require(len(rows)==21 and best(rows)==16 and rows[16]['parent']==10 and
      abs(rows[10]['cv']-.75703125)<1e-9 and abs(rows[16]['cv']-.7947916666666667)<1e-12,'anchor')
    require(len(feedback())==len(cvset())==32 and len({q['row_index']for q in feedback()+cvset()})==64,'panels')
    return rows
def best(ns):return max(range(len(ns)),key=lambda i:ns[i]['cv'])
def confirm(ns):
    from dojo.core.solvers.utils.journal import Node
    from dojo.core.solvers.utils.metric import MetricValue
    pool=rd(ROOT/'node-pool.private.json');j=make_journal(pool)
    for n in ns[21:]:
        require(n['key']==canon(n['code']) and len(n['scores'])==32 and abs(sum(n['scores'])/32-n['cv'])<1e-12,'node_integrity')
        j.append(Node(code=n['code'],id=n['key'],parents=[j.nodes[n['parent']]],metric=MetricValue(n['cv'],maximize=True),is_buggy=False,plan='Improve'))
    require(final_choice(j,{x['key']for x in ns[:21]})[0].id==ns[best(ns)]['key'],'journal_choice')
def frame(path):return path/'result.private.json'
def reserve(p,v):
    try:save(p,v)
    except FileExistsError:require(rd(p)==v,'immutable_conflict')
def getobj(p):
    v=rd(p);require(v['sha']==digest(v['body']),'receipt_corrupt')
    return v['body']
def lock(p,obj):
    out=json.loads(json.dumps(obj,allow_nan=False))
    reserve(p,dict(sha=digest(out),body=out));return out
class DCClient(du.Client):
    # Distinct namespace for every action. No unmetered retry if the previous process died.
    def __init__(self,path,deadline,rng,epoch,max_tasks,actor):
        super().__init__(path,deadline,rng,epoch,model_identity=rd(ROOT/"inference-identity.safe.json"))
        self.max_tasks=max_tasks;self.actor_allowed=actor
        self.local=__import__('threading').Lock()
        self.sent=set()
    def _wire(self,d,messages,role,row,ordinal):
        with self.local:
            tag=str(d.parent)
            require(tag not in self.sent and d.name=='transport-0','second_attempt')
            if role=='actor':require(self.actor_allowed and ordinal==1,'actor_overflow')
            else:require(role=='task' and self.task_calls<=self.max_tasks,'task_overflow')
            self.sent.add(tag)
        return super()._wire(d,messages,role,row,ordinal)
    def _task(self,messages,cohort,key,row):
        ident=f'task/{cohort}/{key}/{row}'
        sig=self.signature(messages,'task',cohort=cohort,key=key,row=row)
        with self._count_lock:
            self.task_calls+=1
            require(self.task_calls<=self.max_tasks,'logical_task_cap')
        def adopt(d):
            out=self.saved_wire(d,messages,'task',row,0)
            if out is du.MISSING:return dict(content='',usage={},finish_reason='lost',request_failed=True,candidate_error='lost_inflight_task')
            return out
        return self.ledger.run(ident,sig,lambda d:self._wire(d,messages,'task',row,0),adopt)
    def ask(self,ms):
        require(self.actor_allowed and self.actor_calls==0,'one_shot')
        require(self.tokenize(ms)+8192<=65536,'prompt_budget')
        return self.reflection(ms)
def stamp(d,kind,key,qs):
    return d/'rendered'/kind/key/digest(qs)/'render.private.json'
def score(code,qs,cli,name):
    key=canon(code)
    values=du.batch(code,qs,cli,name,str(cli.root.parent.relative_to(ROOT))+'/'+name,base())
    inputs=rd(stamp(cli.root.parent,name,key,qs))
    rec=[]
    for q,t,v in zip(qs,inputs,values,strict=True):
        r=q['row_index'];sig=digest(cli.payload(t['messages'],'task'))
        require(r==t['row_index']==v['row_index'] and v['receipt']['request_SHA']==sig,'row_wire')
        if v['receipt']['finish_reason']!='stop':raise c.CandidateError('task_incomplete')
        text=v['prediction'];answer=labels()[str(r)]
        rec.append(dict(row=r,request=sig,pred=digest(text),value=c.score(text,answer)))
        if name!='selection':rec[-1].update(question=q['question'],language=q['language'],prediction=text,answer=answer)
    return rec
def node(code,par,obs):
    require(len(obs)==32,'selection_denominator')
    vals=[z['value']for z in obs]
    return dict(key=canon(code),parent=par,code=code,cv=sum(vals)/32,scores=vals,hist=[],
                wire=[z['request']for z in obs],pred=[z['pred']for z in obs])
def render(code,qs,d,name,end):
    f=d/(name+'.private.json')
    if not f.exists():
        left=end-clock()
        if left<=12:raise c.Exhausted('render_deadline')
        m=c.render(code,qs,str(d.relative_to(ROOT))+'/'+name,cpu_seconds=min(120,int(left-11)),wall_deadline=end)
        put(f,m)
    return rd(f)
def bypart(m):
    if len(m)<2 or m[0]['role']!='system' or m[-1]['role']!='user':raise c.CandidateError('no_system_layout')
    return {'system':m[0],'demos':m[1:-1],'target':m[-1]}
def valid_edit(oldmsg,newmsg,axis,q):
    a,b=bypart(oldmsg),bypart(newmsg)
    if any(a[x]!=b[x] for x in a if x!=axis):return None
    if axis=='target' and q['context'] in a[axis]['content'] and q['context'] not in b[axis]['content']:return None
    return a[axis]!=b[axis]
def compile_edit(origin,edit):
    # Agent owns the transformation; the adapter only supplies a uniform function ABI.
    try:
        tree=ast.parse(edit)
        if len(tree.body)!=1 or not isinstance(tree.body[0],ast.FunctionDef):raise ValueError
        fn=tree.body[0]
        if fn.name!='edit' or fn.decorator_list or len(fn.args.args)!=2:raise ValueError
        if any(isinstance(n,ast.Name) and n.id in ('build_messages','dc_original','pool')for n in ast.walk(tree)):raise ValueError
        if 'dc_original' in origin:raise ValueError
        source=origin.rstrip()+'\n\ndc_original=build_messages\n'+edit.strip()+'\n\ndef build_messages(query, pool):\n    return edit(dc_original(query, pool), query)\n'
        validate(source);return source
    except (ValueError,TypeError,AssertionError,SyntaxError,RecursionError,OverflowError)as ex:raise c.CandidateError('edit_contract')from ex
def code_only(text):
    blocks=re.findall(r'(?ms)^\s*' + chr(96)*3+r'(?:python|py)?[ \t]*\n(.*?)^\s*'+chr(96)*3+r'[ \t]*$',text)
    if len(blocks)>1:raise c.CandidateError('multiple_source')
    return (blocks[0] if blocks else text).strip()
def plan_x(text,origin):
    code=code_only(text)
    plan={}
    for k in ('axis','test','yes','no','default'):
        found=re.findall(r'(?im)^\s*#\s*'+k+r'\s*:\s*([^\n]+)',text)
        if len(found)==1:plan[k]=found[0].strip()[:700]
    axis=plan.get('axis','').lower().split()
    plan['axis']=axis[0].strip('.,') if axis else ''
    plan['structured']=plan['axis'] in ('system','target','demos') and all(len(plan.get(k,''))>=8 for k in ('yes','no','test','default')) and plan.get('yes')!=plan.get('no')
    return plan,compile_edit(origin,code),code
def full(text):
    code=code_only(text)
    try:validate(code)
    except (ValueError,SyntaxError,RecursionError,OverflowError,AssertionError,TypeError) as e:raise c.CandidateError('source_contract')from e
    return code
def paired(i):return flow('paired',i)
def rng(i,k,j):return paired(i) if k in ('A','B') else flow('generation',i,k,j)

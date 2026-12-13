"""Shared transport, contracts and evaluation for the two genuine operators."""
import ast,concurrent.futures,hashlib,importlib.util,json,os,random,re,signal,subprocess,sys,threading,time,traceback,uuid
from pathlib import Path
from assets import D
R = D / "shared"
P = D / "runtime"
TASK_IMAGE = P / 'builder.sif'
SEED = 26120701
PORTS = [0, 0]
CONTRACT='''Improve the supplied Chaii question-answering input-builder program. Return a complete Python module defining build_messages(query, pool). query contains only row_index, context, question, language. pool is a list of allowed labelled demonstration records (id, context, question, language, answer_text, answer_start); the target article and all selection/terminal articles are excluded by the host. Do not mutate either argument. Return an OpenAI-style list of role/content messages, ending with a user message and containing the target question. You may improve demonstration retrieval, context organization or task instructions. The host performs exactly ONE fixed bare27B no-thinking call per question, temperature0, max192 output tokens, then frozen answer-wrapper extraction and pristine word-Jaccard grading. Request an answer span, not explanations. Do not train models, call APIs, read files, write submission.csv, compute your own score, or implement cross-validation; the host owns these. Allowed imports: re, math, random, statistics, collections, itertools, heapq, unicodedata, typing. No classes, global mutation, dunder access or dynamic imports. The complete program is executed fresh per question, with fixed RNG. Each evaluation batch may use at most 1.15 times the incumbent input-token sum, each input plus output must fit65536 tokens. Proposer and task model weights are fixed. Endpoints, keys, selection labels and terminal labels are unavailable to your program. Prefer a substantive correct improvement; do not hardcode example IDs or answers. Output one complete Python code block; no partial files. Training feedback and the shared selection metric are separate. Preserve format and the common budget.'''
class Fatal(BaseException):pass
class Exhausted(BaseException):pass
class CandidateError(Exception):pass
CONTRACT=CONTRACT.replace('incumbent input-token sum','frozen starting-parent input-token sum')+' CPU input construction is limited to120seconds per batch; this is not a model HTTP timeout. The host model calls use the remaining common search budget. Articles are identified by UnicodeNFKC and collapsed whitespace, with common global reserved-article and per-query exclusions.'
def phase_http_timeouts(left):
    if left<=0:raise Exhausted('phase_deadline_before_HTTP')
    # The worker/controller enforce the absolute wall deadline; do not subtract
    # another fixed reserve from the read allowance when connect returns early.
    return (min(5.,left),left)
_GUARDS={}
def guard(pool=None):
    from engine_guard import Monitor,EngineFault
    for i in ((0,1) if pool is None else (pool,)):
        path=R/f'pool{i}/service.private.log'
        monitor=_GUARDS.setdefault(str(path),Monitor(path))
        try:monitor.check()
        except EngineFault as e:raise Fatal('GPU_ENGINE_'+str(e))
def rd(p):return json.loads(Path(p).read_bytes())
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def digest(x):return hashlib.sha256((x if isinstance(x,str) else json.dumps(x,sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
def put(p,x):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name('.'+p.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with tmp.open('x')as f:json.dump(x,f,sort_keys=True,ensure_ascii=False,allow_nan=False,default=str);f.write('\n')
        os.link(tmp,p)  # Atomic publication; FileExistsError preserves frozen receipts.
    finally:
        if tmp.exists():tmp.unlink()
def error(e):
    out={'type':type(e).__name__,'frames':[{'file':Path(x.filename).name,'fn':x.name,'line':x.lineno} for x in traceback.extract_tb(e.__traceback__)[-7:]]}
    if isinstance(e,OSError):out['errno']=e.errno
    if isinstance(e,(Fatal,Exhausted))and e.args and isinstance(e.args[0],str)and re.fullmatch('[A-Za-z0-9_]{1,100}',e.args[0]):out['code']=e.args[0]
    return out
_SETUP=None
def setup():
    global _SETUP
    if _SETUP is not None:return _SETUP
    if not (P/'study.py').is_file():
        raise RuntimeError("An external study adapter is required; see the review README.")
    s=importlib.util.spec_from_file_location('qualified_sim6',P/'study.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m);m.load().setup()
    sys.path[:0]=[str(Path(__file__).resolve().parent),str(R),str(R/'vendor/gepa/src')];_SETUP=m;return m
def canonical(source):
    t=ast.parse(source)
    for n in ast.walk(t):
        body=getattr(n,'body',None)
        if isinstance(body,list) and body and isinstance(body[0],ast.Expr) and isinstance(body[0].value,ast.Constant) and isinstance(body[0].value.value,str):del body[0]
    return digest(ast.dump(t,include_attributes=False))
def clean_code(text):
    from dojo.core.solvers.utils.response import extract_code
    code=extract_code(text)
    if not code.strip():
        match=re.search(r'```(?:python)?\s*\n(.*?)```',text,re.S)
        raw=match.group(1)if match else text
        if 'def build_messages'in raw:
            try:ast.parse(raw)
            except SyntaxError as e:raise CandidateError(f'candidate_source_syntax: {e.msg} line {e.lineno} column {e.offset}')
        raise CandidateError('no_complete_Python')
    from candidate_runner import validate
    try:validate(code)
    except (SyntaxError,AssertionError,ValueError) as e:raise CandidateError('candidate_code_contract: '+str(e))
    return code
def score(a,b):
    x=set(a.lower().split());y=set(b.lower().split());return len(x&y)/len(x|y) if x or y else 0.
def render(source,queries,name,seed=SEED,cpu_seconds=120,wall_deadline=None):
    if any(set(q)!={'row_index','context','question','language'} for q in queries):raise Fatal('query_label_schema')
    work=R/'sandboxes'/name/uuid.uuid4().hex;work.mkdir(parents=True)
    (work/'candidate.private.py').write_text(source);put(work/'input.private.json',{'queries':queries,'pool':rd(R/'inputs/pool.private.json'),'seed':seed,'reserved_article_keys':rd(R/'inputs/article-policy.safe.json')['reserved_keys']})
    import resource
    started=time.monotonic()
    prev=resource.getrusage(resource.RUSAGE_CHILDREN)
    singularity='/usr/bin/singularity' if os.environ.get('SLURM_JOB_ID') else '/usr/local/bin/singularity'
    cmd=[singularity,'exec','--containall','--net','--network','none','--cleanenv','--no-home','--no-mount','bind-paths,cwd','--bind',str(R/'candidate_runner.py')+':/runner.py:ro','--bind',str(R/'article_identity.py')+':/article_identity.py:ro','--bind',str(work)+':/work:rw','--pwd','/work',str(TASK_IMAGE),'env',f'BUILDER_CPU_SECONDS={cpu_seconds}',f'PYTHONHASHSEED={seed}','python','-B','/runner.py']
    try:
        with (work/'runner.private.log').open('x') as f:
            p=subprocess.Popen(cmd,stdout=f,stderr=f,start_new_session=True)
            allowed=cpu_seconds+25 if wall_deadline is None else min(cpu_seconds+25,max(.01,wall_deadline-time.monotonic()-10))
            try:p.wait(timeout=allowed)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGTERM)
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=5)
                if wall_deadline is not None and time.monotonic()>=wall_deadline-11:raise Exhausted('input_builder_phase_deadline')
                raise CandidateError('input_builder_CPU_timeout')
    except OSError as e:raise Fatal('container_launch_'+type(e).__name__)
    usage=resource.getrusage(resource.RUSAGE_CHILDREN)
    put(work/'renderer.safe.json',dict(exit_code=p.returncode, elapsed=time.monotonic()-started,
        child_CPU_seconds=(usage.ru_stime+usage.ru_utime)-(prev.ru_stime+prev.ru_utime),
        cpu_limit=cpu_seconds, query_count=len(queries),source_SHA=digest(source)))
    if p.returncode or not (work/'output.private.json').exists():
        if not (work/'started.safe.json').exists():raise Fatal('container_failed_before_candidate')
        raise CandidateError('input_builder_exit_or_CPU_limit')
    out=rd(work/'output.private.json')
    if not out['valid']:raise CandidateError(json.dumps(out['error'],ensure_ascii=False))
    if [x['row_index'] for x in out['rows']]!=[x['row_index'] for x in queries]:raise Fatal('renderer_identity')
    # New candidates are allowed. Identity is bound to exact source/input/payload
    # artifacts, not the old two-source fixed_contract whitelist.
    if any(not x['messages'] for x in out['rows']):raise CandidateError('empty_messages')
    return out['rows']
class Client:
    client_content_key='content'
    def __init__(self,pool,root,deadline,seed=SEED):self.pool=pool;self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.deadline=deadline;self.seed=seed;self.actor_calls=0;self.task_calls=0;self.serial=0;self.lock=threading.Lock();self.token_cache={}
    def session(self):
        raise RuntimeError('Offline source snapshot: provide your own isolated service adapter.')
    def healthy(self):
        guard(self.pool)
        with self.session() as s:
            h=s.get(f'http://127.0.0.1:{PORTS[self.pool]}/health',timeout=5)
            guard(self.pool)
            if h.status_code!=200:return False
            v=s.get(f'http://127.0.0.1:{PORTS[self.pool]}/v1/models',timeout=5)
            if v.status_code!=200:return False
            if {x['id'] for x in v.json()['data']}!={'qwen3.8-27b'}:raise Fatal('service_identity')
            return True
    def tokenize(self,messages):
        import requests
        guard(self.pool)
        key=digest(messages)
        if key in self.token_cache:return self.token_cache[key]
        try:
            with self.session() as s:
                v=s.post(f'http://127.0.0.1:{PORTS[self.pool]}/tokenize',json={'model':'qwen3.8-27b','messages':messages,'add_generation_prompt':True,'chat_template_kwargs':{'enable_thinking':False}},timeout=phase_http_timeouts(self.deadline-time.monotonic()))
        except requests.ConnectTimeout:
            guard(self.pool);raise Fatal('tokenizer_early_connection_timeout')
        except requests.Timeout:
            guard(self.pool);raise Exhausted('tokenizer_phase_deadline')
        except requests.RequestException:
            guard(self.pool);raise Fatal('tokenizer_transport')
        guard(self.pool)
        if v.status_code!=200:raise Fatal('tokenizer_endpoint')
        obj=v.json();n=obj.get('count')
        if type(n) is not int or n<=0:raise Fatal('tokenizer_schema')
        if time.monotonic()>=self.deadline:raise Exhausted('tokenizer_after_phase_deadline')
        self.token_cache[key]=n;return n
    def call(self,messages,role,row=None):
        import requests
        guard(self.pool)
        left=self.deadline-time.monotonic()
        if left<=0:raise Exhausted('phase_budget_exhausted')
        with self.lock:
            if role=='actor':
                if self.actor_calls>=getattr(self,'actor_limit',3):raise Exhausted('actor_cap')
                self.actor_calls+=1;ordinal=self.actor_calls
            else:self.task_calls+=1;ordinal=self.task_calls
            self.serial+=1;serial=self.serial
        n=self.tokenize(messages);limit=8192 if role=='actor' else 192
        if n+limit>65536:raise CandidateError('context_budget')
        if self.deadline-time.monotonic()<=0:raise Exhausted('budget_after_tokenization')
        body={'model':'qwen3.8-27b','messages':messages,'temperature':.7 if role=='actor' else 0,'max_tokens':limit,'seed':self.seed+ordinal if role=='actor' else 49,'chat_template_kwargs':{'enable_thinking':False}}
        base=self.root/f'{serial:05d}';put(str(base)+'.request.private.json',{'role':role,'row_index':row,'payload':body,'prompt_tokens':n,'request_SHA':digest(body)})
        start=time.monotonic()
        try:
            with self.session() as s:
                resp=s.post(f'http://127.0.0.1:{PORTS[self.pool]}/v1/chat/completions',json=body,timeout=phase_http_timeouts(self.deadline-time.monotonic()))
            guard(self.pool)
            if resp.status_code!=200:
                if resp.status_code in (429,503) and self.healthy():raise CandidateError('healthy_request_HTTP_'+str(resp.status_code))
                raise Fatal('service_HTTP_'+str(resp.status_code))
            value=resp.json();put(str(base)+'.response.private.json',value)
            if value.get('model','').split('/')[-1]!='qwen3.8-27b':raise Fatal('response_identity')
            ch=value['choices'][0];message=ch['message'];usage=value['usage']
            if usage['prompt_tokens']!=n:raise Fatal('token_parity')
            if message.get('content') is None and (message.get('reasoning') or message.get('reasoning_content')):raise Fatal('thinking_transport')
            content=message.get('content') or ''
            if not isinstance(content,str):raise Fatal('content_type')
            if usage['completion_tokens']>limit:raise Fatal('output_limit')
            out={'content':content if ch['finish_reason']=='stop' else '', 'finish_reason':ch['finish_reason'],'usage':usage,'elapsed':time.monotonic()-start,'request_SHA':digest(body),'response_SHA':sha(str(base)+'.response.private.json'),'serial':serial,'validated_monotonic':time.monotonic()}
            if time.monotonic()>=self.deadline:
                put(str(base)+'.late.safe.json',{'late':True,'request_SHA':out['request_SHA'],'response_SHA':out['response_SHA']})
                raise Exhausted('response_after_phase_deadline')
            if role=='actor':self.last_actor_text=out['content']
            put(str(base)+'.receipt.safe.json',{k:v for k,v in out.items() if k!='content'});return out
        except requests.ConnectTimeout:
            guard(self.pool)
            raise Fatal('early_connection_timeout')
        except requests.Timeout:
            guard(self.pool)
            # Read timeout is now allocated from the remaining phase, never a fresh allowance.
            raise Exhausted('request_reached_phase_HTTP_deadline')
        except requests.RequestException:raise Fatal('early_transport_failure')
    def query(self,messages,**kwargs):
        if any(v is not None for v in kwargs.values()):raise Fatal('unexpected_native_generation_override')
        out=self.call(messages,'actor');return out['content'],out['usage']
    def reflection(self,prompt):
        messages=[{'role':'user','content':prompt}] if isinstance(prompt,str) else prompt
        return self.call(messages,'actor')['content']
def task_batch(source,queries,client,name,base_tokens=None):
    rendered=render(source,queries,name);tokens=[client.tokenize(x['messages']) for x in rendered]
    if any(n+192>65536 for n in tokens):raise CandidateError('task_context_budget')
    if base_tokens is not None and sum(tokens)>1.15*sum(base_tokens[q['row_index']] for q in queries):raise CandidateError('task_input_token_budget')
    sp=setup().load().sp
    def one(pair):
        row,q=pair;out=client.call(row['messages'],'task',q['row_index']);answer=sp.extract_answer(out['content'],q['context']) if out['content'] else ''
        return {'row_index':q['row_index'],'prediction':answer,'tokens':out['usage']['prompt_tokens'],'receipt':out}
    pool=concurrent.futures.ThreadPoolExecutor(max_workers=4)
    try:values=list(pool.map(one,zip(rendered,queries)))
    finally:pool.shutdown(wait=False,cancel_futures=True)
    return values

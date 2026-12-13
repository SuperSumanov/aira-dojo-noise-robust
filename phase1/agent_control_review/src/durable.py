"""Write-once call/evaluation replay. Wall deadlines are never checkpointed as durations."""
import copy, json, os, time, threading
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path
import common as c

class ReplayMismatch(c.Fatal): pass

# One coordination domain per OS process, including multiple Ledger instances
# pointing at the same store. A recovery epoch is NOT a GEPA sampling epoch.
_FLIGHTS={}
_FLIGHT_LOCK=threading.Lock()
MISSING=object()

def committed(path,signature=None,deadline=MISSING):
    value=c.rd(path)
    if not isinstance(value,dict)or value.get('ledger_format')!=2:raise ReplayMismatch('ledger_format')
    if signature is not None and value['identity']!=signature:raise ReplayMismatch('committed_identity_mismatch')
    if value['payload_SHA']!=c.digest(value['payload']):raise ReplayMismatch('committed_result_hash')
    if deadline is not MISSING:
        original=value.get('absolute_deadline')
        if original is not None and(deadline is None or deadline>original):raise ReplayMismatch('recovery_deadline_extended')
        if deadline is not None and value['completed_monotonic']>=deadline:raise c.Exhausted('committed_result_after_original_deadline')
    return value['payload']

def commit(path,signature,value,deadline=None):
    payload=json.loads(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False))
    now=time.monotonic();completed=payload.get('validated_monotonic',now)if isinstance(payload,dict)else now
    if not isinstance(completed,(int,float))or not 0<=completed<=now:raise ReplayMismatch('completion_clock_identity')
    c.put(path,{'ledger_format':2,'identity':signature,'payload_SHA':c.digest(payload),'payload':payload,'published_monotonic':now,'completed_monotonic':completed,'absolute_deadline':deadline})
    return committed(path,signature)

def once(path, value):
    path=Path(path)
    value=json.loads(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,default=str))
    if path.exists():
        if c.rd(path)!=value: raise ReplayMismatch('durable_receipt_mismatch')
    else: c.put(path,value)
    return value

class Ledger:
    def __init__(self,root,epoch,deadline=None):
        self.root=Path(root);self.epoch=epoch;self.deadline=deadline
        self._count_lock=threading.Lock()
        self.counts={'logical_calls':0,'inflight_shared':0,'completed_reused':0,'physical_attempts':0,'adopted_after_crash':0}
    def count(self,name):
        with self._count_lock:self.counts[name]+=1
    def _before_new_attempt(self):
        if self.deadline is not None and time.monotonic()>=self.deadline:raise c.Exhausted('ledger_absolute_deadline')
    def _transaction(self,key,signature,fn,pending):
        d=self.root/key;d.mkdir(parents=True,exist_ok=True)
        once(d/'identity.private.json',{'signature':signature})
        if (d/'result.private.json').exists():
            self.count('completed_reused')
            return committed(d/'result.private.json',signature,self.deadline)
        intents=sorted(d.glob('attempt-*.safe.json'))
        if intents:
            bound=c.rd(intents[0]).get('absolute_deadline')
            if bound is not None and(self.deadline is None or self.deadline>bound):raise ReplayMismatch('recovery_deadline_extended')
        if intents and c.rd(intents[-1])['epoch']==self.epoch:
            # A live owner is joined in run(). Reaching here means an orphaned
            # disk intent without a live owner, not a legitimate duplicate row.
            raise ReplayMismatch('orphaned_intent_same_recovery_epoch')
        if intents and pending is not None:
            result=pending(d)
            if result is not MISSING:
                self.count('adopted_after_crash')
                result=commit(d/'result.private.json',signature,result,self.deadline)
                return committed(d/'result.private.json',signature,self.deadline)
        if len(intents)>=3: raise c.Fatal('request_recovery_limit')
        self._before_new_attempt()
        attempt=len(intents)
        c.put(d/f'attempt-{attempt}.safe.json',{'epoch':self.epoch,'utc':time.time(),'monotonic':time.monotonic(),'attempt':attempt,'absolute_deadline':self.deadline})
        self.count('physical_attempts')
        result=fn(d/f'transport-{attempt}')
        result=commit(d/'result.private.json',signature,result,self.deadline)
        if self.deadline is not None and time.monotonic()>=self.deadline:
            raise c.Exhausted('ledger_result_after_absolute_deadline')
        return result
    def run(self,key,signature,fn,pending=None):
        root=self.root.resolve();path=(root/key).resolve()
        if not path.is_relative_to(root)or path==root:raise ReplayMismatch('ledger_key_path')
        ident=str(path);thread=threading.get_ident()
        with _FLIGHT_LOCK:
            self.count('logical_calls')
            flight=_FLIGHTS.get(ident)
            if flight is not None:
                if flight['signature']!=signature:raise ReplayMismatch('inflight_identity_mismatch')
                if flight['deadline']is not None and(self.deadline is None or self.deadline>flight['deadline']):raise ReplayMismatch('recovery_deadline_extended')
                if flight['epoch']!=self.epoch:
                    if not flight['future'].done():raise ReplayMismatch('concurrent_recovery_epoch')
                    flight=None
            owner=flight is None
            if owner:
                flight={'signature':signature,'epoch':self.epoch,'thread':thread,'future':Future(),'deadline':self.deadline};_FLIGHTS[ident]=flight
            elif not flight['future'].done():
                if flight['thread']==thread:raise ReplayMismatch('reentrant_same_key')
                self.count('inflight_shared')
        future=flight['future']
        if owner:
            try:result=self._transaction(key,signature,fn,pending)
            except BaseException as exc:
                future.set_exception(exc);raise
            else:future.set_result(result)
        left=None if self.deadline is None else max(0.,self.deadline-time.monotonic())
        try:result=future.result(timeout=left)
        except FutureTimeout:
            # Distinguish an operation that itself raised TimeoutError from a
            # waiter reaching the original wall deadline.
            if future.done():result=future.result(timeout=0)
            else:raise c.Exhausted('same_key_wait_absolute_deadline')from None
        # Cache corruption/identity changes cannot hide behind an in-memory hit.
        if c.rd(path/'identity.private.json')!={'signature':signature}:raise ReplayMismatch('hot_disk_identity_mismatch')
        saved=committed(path/'result.private.json',signature,self.deadline)
        if saved!=result:raise ReplayMismatch('memory_disk_result_mismatch')
        return copy.deepcopy(saved)

class Client:
    def __init__(self,root,deadline,seed,epoch,model_identity=None):
        self.root=Path(root);self.deadline=deadline;self.seed=seed;self.epoch=epoch
        self.ledger=Ledger(self.root,epoch,deadline);self.actor_calls=0;self.task_calls=0;self._count_lock=threading.Lock()
        self.model_identity=model_identity if model_identity is not None else c.rd(Path(os.environ['G1_COHORT_ROOT'])/'inference-identity.safe.json')
        self.tokens=c.Client(0,self.root/'tokenizer',deadline,seed)
    def payload(self,messages,role,ordinal=0):
        return {'model':'qwen3.8-27b','messages':messages,'temperature':.7 if role=='actor'else 0,'max_tokens':8192 if role=='actor'else 192,'seed':self.seed+ordinal if role=='actor'else 49,'chat_template_kwargs':{'enable_thinking':False}}
    def signature(self,messages,role,ordinal=0,cohort=None,key=None,row=None):
        return c.digest({'payload':self.payload(messages,role,ordinal),'model_identity':self.model_identity,'role':role,'cohort':cohort,'program':key,'row':row})
    def saved_wire(self,d,messages,role,row,ordinal):
        expected=self.payload(messages,role,ordinal)
        for p in sorted(d.glob('transport-*/*.receipt.safe.json')):
            stem=str(p).removesuffix('.receipt.safe.json');rec=c.rd(p);res=c.rd(stem+'.response.private.json');req=c.rd(stem+'.request.private.json')
            if req['payload']!=expected or req['role']!=role or req['row_index']!=row:raise ReplayMismatch('wire_request_identity')
            if c.sha(stem+'.response.private.json')!=rec['response_SHA']or c.digest(expected)!=rec['request_SHA']:raise ReplayMismatch('wire_response_hash')
            if res.get('model','').split('/')[-1]!=expected['model']or res['usage']['prompt_tokens']!=req['prompt_tokens']:raise ReplayMismatch('wire_response_identity')
            if res['usage']!=rec['usage']or res['usage']['completion_tokens']>expected['max_tokens']:raise ReplayMismatch('wire_usage_identity')
            ch=res['choices'][0]
            if ch['finish_reason']!=rec['finish_reason']:raise ReplayMismatch('wire_finish_identity')
            return dict(rec,content=(ch['message'].get('content')or'')if ch['finish_reason']=='stop'else'')
        return MISSING
    def tokenize(self,messages):
        try:return self.tokens.tokenize(messages)
        except Exception as exc:raise c.Fatal('tokenizer_contract_'+type(exc).__name__)from exc
    def _wire(self,d,messages,role,row,ordinal):
        cl=c.Client(0,d,self.deadline,self.seed);cl.actor_limit=10**9
        if role=='actor':cl.actor_calls=ordinal-1
        try:return cl.call(messages,role,row)
        except c.CandidateError as e:
            # A healthy service request rejection is a failed attempt, not a reroll.
            return {'content':'','finish_reason':'request_failed','usage':{},'candidate_error':str(e),'request_failed':True}
        except Exception as exc:raise c.Fatal('transport_contract_'+type(exc).__name__)from exc
    def reflection(self,prompt):
        try:return self._reflection(prompt)
        except Exception as exc:raise c.Fatal('actor_contract_'+type(exc).__name__)from exc
    def _reflection(self,prompt):
        self.actor_calls+=1;ordinal=self.actor_calls
        messages=[{'role':'user','content':prompt}] if isinstance(prompt,str) else prompt
        signature=self.signature(messages,'actor',ordinal)
        def pending(d):
            saved=self.saved_wire(d,messages,'actor',None,ordinal)
            if saved is not MISSING:return saved
            return {'content':'','finish_reason':'lost_inflight_actor','usage':{},'no_resampling':True}
        out=self.ledger.run(f'actor-{ordinal:06d}',signature,lambda d:self._wire(d,messages,'actor',None,ordinal),pending)
        return out['content']
    def task(self,messages,cohort,key,row):
        try:return self._task(messages,cohort,key,row)
        except Exception as exc:raise c.Fatal('task_contract_'+type(exc).__name__)from exc
    def _task(self,messages,cohort,key,row):
        ident=f'task/{cohort}/{key}/{row}'
        signature=self.signature(messages,'task',cohort=cohort,key=key,row=row)
        with self._count_lock:self.task_calls+=1
        return self.ledger.run(ident,signature,lambda d:self._wire(d,messages,'task',row,0),lambda d:self.saved_wire(d,messages,'task',row,0))

def batch(source,queries,client,cohort,name,baseline):
    """Persisted CPU rendering plus every independently identified task request."""
    import concurrent.futures
    import uuid
    key=c.canonical(source);root=client.root.parent/'rendered'/cohort/key/c.digest(queries)
    c.put(client.root.parent/'logical-batches'/f'{client.epoch}-{uuid.uuid4().hex}.safe.json',{'cohort':cohort,'program':key,'rows':[q['row_index']for q in queries],'logical_rows':len(queries),'recovery_epoch':client.epoch,'absolute_deadline':client.deadline})
    root.mkdir(parents=True,exist_ok=True)
    if (root/'render.private.json').exists(): rows=c.rd(root/'render.private.json')
    else:
        left=client.deadline-time.monotonic()
        if left<=12:raise c.Exhausted('before_builder_phase_deadline')
        rows=c.render(source,queries,name,cpu_seconds=min(120,int(left-11)),wall_deadline=client.deadline);once(root/'render.private.json',rows)
    tok=[client.tokenize(r['messages']) for r in rows]
    if any(n+192>65536 for n in tok):raise c.CandidateError('task_context_budget')
    if baseline is not None and sum(tok)>1.15*sum(baseline[str(q['row_index'])]['tokens'] for q in queries):
        raise c.CandidateError('task_input_token_budget')
    sp=c.setup().load().sp
    def one(pair):
        q,r=pair
        try:
            out=client.task(r['messages'],cohort,key,q['row_index'])
            if out.get('request_failed'):raise c.CandidateError(out['candidate_error'])
            return {'row_index':q['row_index'],'prediction':sp.extract_answer(out['content'],q['context'])if out['content']else'', 'receipt':out}
        except BaseException as exc:
            if isinstance(exc,(c.CandidateError,c.Exhausted)):raise
            # Visible to the controller even if Python is waiting for another
            # worker thread to exit. Duplicate logical positions remain distinct
            # signals; physical-cost accounting is still based on request files.
            import uuid
            fatal=exc if isinstance(exc,c.Fatal)else c.Fatal('task_batch_internal_'+type(exc).__name__)
            c.put(client.root.parent/'fatal-signals'/f'{client.epoch}-{uuid.uuid4().hex}.safe.json',c.error(fatal))
            if fatal is exc:raise
            raise fatal from exc
    # Preserve original logical order/multiplicity. A candidate rejection in an
    # earlier logical position must not mask a fatal fault from another Future.
    ex=concurrent.futures.ThreadPoolExecutor(max_workers=2)
    futures=[ex.submit(one,pair)for pair in zip(queries,rows)];pending=set(futures)
    try:
        while pending:
            concurrent.futures.wait(pending,timeout=.1,return_when=concurrent.futures.FIRST_COMPLETED)
            expired=time.monotonic()>=client.deadline
            # Re-scan after reading the clock: pending snapshots may already be
            # stale. Collect every settled error before choosing its precedence.
            failures=[f.exception()for f in futures if f.done()and not f.cancelled()and f.exception()is not None]
            pending={f for f in futures if not f.done()}
            from fault_policy import strongest,rank,signal_infos
            failures += [c.Fatal(info.get('code')or'unknown_fatal_signal')for info in signal_infos(client.root.parent,client.epoch)]
            if expired:
                try:c.guard(0)
                except c.Fatal as exc:failures.append(exc)
            chosen=strongest(failures)
            if chosen is not None and(rank(chosen)>=2 or not pending):raise chosen
            if expired and pending:raise c.Exhausted('task_batch_absolute_deadline')
        return [f.result()for f in futures]
    finally:
        for f in futures:f.cancel()
        ex.shutdown(wait=False,cancel_futures=True)

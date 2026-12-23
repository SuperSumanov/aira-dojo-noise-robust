"""Stream the host tape once. No joined cross-compact completion or 128MiB whole-file read."""
import math
import action27
import json
import budget34 as budget
from source import check, sha, atomic
from ledger import rd
from durable import WINDOW, CHECKPOINTS
from search import CONTEXT, LIMITS, EDIT, TRIGGER, SUMMARY, COMPACT, seed_for, user, workspace_qualification


CALLS={"generate","compact","draft","debug","improve","analyze"}


class _Qualification:
    """Additional read-only checks for the two-window Workspace rehearsal only."""
    def __init__(self,tape):
        self.tape=tape
        self.contract=tape.origin["contract"]
        self.synthetic=self.contract.get("synthetic") is True
        self.pause=rd(tape.root/"pause.json")
        check(self.pause["origin"]==sha(tape.origin) and
              rd(tape.root/"qualification.prefix.json")==dict(operations=tape.cursor,tip=tape.tip)
              and not (tape.root/"final.json").exists(),"not a sealed rehearsal")
        self.windows=self.turns=self.calls=0
        self.programs=[]
        self.accepted=[]
        self.best=self.pending=self.successor=self.feedback_successor=None
        self.front=self.submit=self.snapshot=None
        self.expiry=None
        self.counts=[]
        self.natural=False
        self.retry=None

    def observe(self,req,intent,end,body,segment):
        role,i=req["role"],req["index"]
        if role=="state":
            tag=body["tag"]
            check(not end["late"] and body["status"]=="ok" and
                  req["key"]==sha([tag,body["state"]]),"unbound qualification mark")
            if tag in ("edit-window","workspace-turn"):
                check(body["state"]==[self.calls,len(self.programs),segment,self.version],
                      "wrong rehearsal counters")
            if tag=="edit-window":
                self.windows+=1
                check(self.windows==len(self.programs)<=2 and i==self.fit+1,"missing preceding fit")
                self.turns=0
                self.expiry=min(body["at"]+EDIT,WINDOW)
            if tag=="workspace-turn":
                self.turns+=1
                check(self.turns>1 or i==self.fit+2,"not first turn following feedback")
                self.counts=[]
                self.now=body["at"]
            if tag=="compact-rejected":
                check(self.retry is not None and body["state"]==[self.retry,1],
                      "unearned compact retry")
            if tag=="compact-accepted":
                self.accept(i,end,body["state"],segment)
        elif role in CALLS:
            check(role in ("compact","generate") and body["status"]=="ok","missing Workspace response")
            self.calls+=1
        elif role=="tokenize":
            check(req["until"]==self.expiry and not end["late"] and body["status"]=="ok"
                  and type(body["n"]) is int and body["n"]>0,"invalid token receipt")
            self.counts.append((i,req["key"],body["n"]))
        elif role in ("init","tool") and "workspace" in body:
            if role=="init":self.preview=body["preview"]
            self.version,self.git=body["workspace"],body["git"]
        elif role=="snapshot" and body["status"]=="ok" and not end["late"]:
            check(self.submit==i-1 and req["key"]==sha([self.version,self.git]),"unbound snapshot")
            self.snapshot=(i,sha(body["code"].encode()))
        elif role in ("parent","train"):
            n=len(self.programs)
            seed=seed_for(self.contract["fit_seed"],0)
            program=body["program"]
            context=None if n==0 else dict(request=self.submit,segment=segment)
            key=dict(ordinal=n,program=program,seed=seed,context=context,workspace=self.version,git=self.git)
            check(n==self.windows<=2 and role==("train" if n else "parent") and
                  req["cap"]==(budget.CHILD_S if n else budget.PARENT_S) and req["key"]==sha(key) and
                  body["ordinal"]==n and body["seed"]==seed and body["trained"] is True and
                  body["status"] in ("ok","candidate_error","timeout") and
                  program not in self.programs and (self.snapshot==(i-1,program) if n else
                  program==self.contract["parent"] and not end["late"] and body["status"]=="ok"),
                  "missing or duplicate qualification task")
            self.programs.append(program)
            self.fit=i
            self.receipt=sha(end)
            status="timeout" if end["late"] else body["status"]
            self.last=dict(ordinal=n,program=program,seed=seed,status=status,
                           score=body["units"]/2000 if status=="ok" else None,
                           output="execution timeout" if end["late"] else body.get("feedback","")[:8192])
            if not n:self.base=self.last
            else:
                import delivery57
                delivery57.prove(self.tape,i,n,self.last,read_only=True)
            if status=="ok" and (self.best is None or self.best["score"]<self.last["score"]):
                self.best=self.last

    def measured(self,pos,i,messages):
        # Session.count hashes the messages, then Tape hashes that key.
        event,key,n=self.counts[pos]
        check(event==i and key==sha(sha(messages)),"tokenizer input drift")
        return n

    def model(self,req,intent,end,body,name,args,state):
        i,role=req["index"],req["role"]
        wire=body["wire"]
        msgs=wire["messages"]
        compact=role=="compact"
        if self.front is None:
            from search import CONTRACT,WORK
            from delivery57 import intro,HEAD
            self.front=msgs[:2]
            check(msgs[0]["role"]=="system" and msgs[0]["content"].startswith(WORK+"\n"+HEAD)
                  and msgs[1]==user(self.preview),"wrong WQ header or preview")
            if not self.synthetic:
                from ledger import regular
                parent=regular(self.tape.root/"fits/0/solution.py",2<<20)
                check(sha(parent)==self.contract["parent"] and msgs[0]["content"]==
                      WORK+"\n"+intro(CONTRACT,parent.decode(),self.base),"wrong WQ contract")
        prompt=msgs[:-1] if compact else msgs
        expected=dict(window=self.windows,edit_left=max(0,int(self.expiry-self.now)),
                      version=self.version,last=self.last,best=self.best)
        check(not end["late"] and body["sent"] is True and req["until"]==self.expiry and
              self.pending is None and msgs[:2]==self.front and prompt[-1]==user(expected) and
              wire["workspace"]==self.version and len(self.counts)==1+compact,
              "late or stale qualification request")
        n=self.measured(0,i-1-compact,prompt)
        size=self.measured(1,i-1,msgs) if compact else n
        echoed=len(body["echo"]["ids"]) if not self.synthetic else None
        check(self.synthetic or echoed==size,"tokenizer/echo mismatch")
        first=self.windows==2 and self.turns==1
        if first:
            check(prompt[-2]==user(self.last) and self.last["ordinal"]==1,"missing candidate feedback")
        forced=first and not self.accepted and n<TRIGGER
        check(compact==(n>=TRIGGER or forced),"unauthorized or omitted compact")
        if compact:
            suffix=" Previous output was not a valid short compact action." if self.retry is not None else ""
            check(self.successor is None and wire["settings"]["max_tokens"]==SUMMARY and
                  size+SUMMARY<=CONTEXT and msgs[-1]==user(COMPACT+suffix),
                  "compact bounds, instruction or missing successor")
            trigger=dict(version=29,reason="first_candidate_feedback" if forced else "natural",
                         before=n,feedback_event=self.fit)
            check(sha(wire.get("compact29"))==sha(trigger),"wrong compact reason or source")
            self.natural |= n>=TRIGGER
            if name!="compact":
                check(not forced and self.retry is None,"failed one-shot rehearsal or exhausted retry")
                self.retry=i
                return
            self.retry=None
            # Only _Qualification enters this method. The next state below still binds
            # the exact last and best independently reconstructed from the committed fits.
            hand=dict(summary=args["summary"],current=self.version,git=self.git,source=i)
            proof=dict(**trigger,source=i,workspace=self.version,git=self.git,
                       program=self.last["program"],feedback_receipt=self.receipt,
                       request_tokens=echoed,seconds=end["end"]-intent["begin"])
            self.pending=(hand,state,proof)
            return
        check("compact29" not in wire,"trigger on ordinary generation")
        self.submit=i if name=="train_eval" else None
        if self.successor is not None:
            check(msgs==self.front+[user(self.hand),user(state)] and
                  n<min(TRIGGER,self.successor["before"]) and wire["previous"]==self.successor["source"],
                  "wrong or unshortened restored prompt")
            self.successor.update(successor=i,successor_tokens=echoed)
            self.successor=None
        if self.windows==2 and self.feedback_successor is None:
            self.feedback_successor=i

    def accept(self,i,end,mark,segment):
        check(self.pending is not None and len(self.counts)==3,"unearned compact")
        hand,state,proof=self.pending
        after=self.measured(2,i-1,self.front+[user(hand),user(state)])
        check(proof["source"]==i-2 and sha(mark)==sha([segment,hand,proof["before"],after]) and
              after<min(TRIGGER,proof["before"]),"compact did not strictly shorten the same state")
        if not self.accepted:
            check(self.pause["cursor"]==i+1 and self.pause["tip"]==sha(end),"wrong recovery checkpoint")
        proof.update(event=i,after=after)
        self.accepted.append(proof)
        self.hand,self.successor=hand,proof
        self.pending=None

    def finish(self):
        check(self.accepted and not self.pending and not self.successor and len(self.programs)==3
              and self.feedback_successor is not None,"incomplete rehearsal or missing successor")
        return dict(accepted=self.accepted,feedback_successor=self.feedback_successor,
                    natural_threshold_observed=self.natural,synthetic=self.synthetic)


def turns(tape,*,evidence=None,prefetch=False):
    segment=turn=0
    previous=None
    last_compact=None
    pending_handoff=None
    last_fit=None
    last_receipt=None
    import action27
    rejected={}
    synthetic=tape.origin["contract"].get("synthetic") is True
    rehearsal=_Qualification(tape) if workspace_qualification(tape.origin["contract"]) else None
    for req,intent,end,body in (tape.events(prefetch=True) if prefetch else tape.events()):
        i=req["index"]
        if rehearsal:
            rehearsal.observe(req,intent,end,body,segment)
        if req["role"] in ("train","parent") and end["end"]<WINDOW:
            last_fit=i
            last_receipt=body.get("program")
        if req["role"]=="state" and body.get("tag")=="compact-accepted" and not end["late"]:
            source_segment,pending_handoff,before,after=body["state"]
            check(source_segment==segment and (rehearsal is not None or after<TRIGGER<=before),
                  "compact receipt")
            last_compact=i
            segment+=1
            rejected={}
        if req["role"] not in CALLS:
            continue
        wire=body.get("wire")
        if wire is None:
            check(body["status"]=="cutoff" and not body.get("sent"),"lost model intent")
            # An expired-before-dispatch slot still consumes its logical seed.
            previous=i
            turn+=1
            continue
        settings=wire["settings"]
        check(rehearsal or "compact29" not in wire,"qualification trigger outside Workspace rehearsal")
        check(req["key"]==sha(wire) and wire["turn"]==turn and wire["segment"]==segment and
              wire["previous"]==previous and settings["seed"]==seed_for(tape.origin["contract"]["seed"],turn),
              "turn, seed or context mismatch")
        previous=i
        turn+=1
        ws=req["role"] in ("generate","compact")
        if ws:
            rec=wire["ws27"]
            check(rec==action27.contract(segment,rec["errors"]),"projection flags")
            seen={}
            last=-1
            for group in rec["errors"]:
                pos=group["index"]
                bound=len(wire["messages"])-(2 if req["role"]=="compact" else 1)
                check(last<pos<bound and group["stage"]=="edit" and group["turns"],"projection position")
                last=pos
                kinds={}
                for t in group["turns"]:
                    check(t in rejected and t not in seen,"unearned rejection")
                    reason=rejected[t]
                    seen[t]=reason
                    kinds[reason]=kinds.get(reason,0)+1
                msg=wire["messages"][pos]
                check(kinds==group["kinds"] and msg["role"]=="user" and
                      json.loads(msg["content"])=={"error":{"code":"invalid_action","stage":"edit","kinds":kinds,
                           "failed":len(group["turns"]),"required":"one_json_object"}},"error message")
            check(list(seen.items())==list(rejected.items()),"missing or reordered evidence")
        if body["status"]!="ok":
            continue
        if ws:
            name,args,cause,_=action27.dispatch(body,req["role"],synthetic=synthetic)
            if action27.PROJECT and req["role"]=="generate" and cause!="ok" and not end["late"]:
                rejected[wire["turn"]]=cause
        immediate=None
        if pending_handoff is not None:
            check(req["role"]=="generate" and json.loads(wire["messages"][2]["content"])==pending_handoff,
                  "handoff not delivered intact")
            pending_handoff=None
        if req["role"] in ("generate","compact"):
            pos=-2 if req["role"]=="compact" else -1
            state=json.loads(wire["messages"][pos]["content"])
            check(state["version"]==wire["workspace"] and state["last"]["program"]==last_receipt,
                  "stale state in request")
            if rehearsal:
                rehearsal.model(req,intent,end,body,name,args,state)
            immediate=last_fit
        elif req["role"]=="analyze":
            check(last_fit is not None and "Independent harness warmup feedback" in wire["messages"][1]["content"],
                  "missing warmup analyze channel")
            immediate=last_fit
        p,r=body["prompt_ids"],body["response_ids"]
        check(len(p)>0 and 0<len(r)<=settings["max_tokens"] and len(p)+len(r)<=CONTEXT,"token bounds")
        check(body.get("logprobs") is None or len(body["logprobs"])==len(r),"probability support")
        # The generation mask is provenance, not permission to train. Keep original stream private.
        yield dict(trajectory_id=sha(tape.origin),turn_id=wire["turn"],segment_id=segment,
                   operator=req["role"],ref=i,direct_feedback_event=immediate,
                   compact_event=last_compact,prompt_ids=p,response_ids=r,generation_mask=[1]*len(r),
                   **({"ws27":wire["ws27"],"echo":body.get("echo"),"format27":body.get("format27")} if ws else {}),
                   loss_mask=None,behavior_logprobs=body.get("logprobs"),policy=settings,stop=body.get("stop"),
                   event_sha=end["body"],message_sha=sha(wire["messages"]),
                   workspace=wire["workspace"],late=end["late"],
                   reward=None,advantage=None,teacher_context=None)
    if rehearsal:
        result=rehearsal.finish()
        if evidence is not None:evidence["compact29"]=result


def export(tape,out,*,qualification=False):
    if qualification:
        check(tape.origin["contract"].get("purpose")=="qualification" and
              not (tape.root/"final.json").exists() and
              rd(tape.root/"qualification.prefix.json")==dict(operations=tape.cursor,tip=tape.tip),
              "not a rehearsal")
    else:
        check(rd(tape.root/"final.json")["tip"]==tape.tip,"need final seal")
    out.mkdir(parents=True,exist_ok=False)
    count=0
    chain="0"*64
    evidence={}
    from concurrent.futures import ThreadPoolExecutor
    from collections import deque
    pending=deque()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for row in turns(tape,evidence=evidence,prefetch=True):
            p=out/f"{count//256:05d}"/f"{count:08d}.private.json"
            pending.append(pool.submit(atomic,p,row))
            chain=sha([chain,sha(row)])
            count+=1
            if len(pending)>=4:pending.popleft().result()
        while pending:pending.popleft().result()
    check(count>0,"no successful calls")
    summary=dict(rows=count,chain=chain,tip=tape.tip,training_ready=False,**evidence)
    atomic(out/"index.safe.json",summary)
    return verify(tape,out)


def verify(tape,out):
    meta=rd(out/"index.safe.json")
    n=0
    chain="0"*64
    evidence={}
    for original in turns(tape,evidence=evidence,prefetch=True):
        entry=rd(out/f"{n//256:05d}"/f"{n:08d}.private.json")
        check(sha(original)==sha(entry),"export drift")
        chain=sha([chain,sha(entry)])
        n+=1
    check(n==meta["rows"]==sum(1 for _ in out.glob("*/*.private.json")) and
          chain==meta["chain"] and meta["tip"]==tape.tip,"export truncation")
    if evidence or "compact29" in meta:
        check(sha(meta.get("compact29"))==sha(evidence.get("compact29")),"compact evidence drift")
    return meta


def progress(tape):
    # Visible, pre-cutoff information only. Do not infer causal memory use from tool counts.
    cost={}
    totals=dict(attempts=0,started=0,completed=0,scored=0,distinct_new=0,
                failures=0,duplicate=0,repeated_failure=0,immediate_recovery=0,
                calls=0,unmetered_calls=0,prompt_tokens=0,generated_tokens=0,
                compact=0,edit_timeouts=0,debug=0)
    versions=set()
    good=set()
    bad=set()
    previous_error=False
    last_action=last_error=None
    champion=None
    stages={}
    by_fit=[]
    def close(elapsed):
        for hour in CHECKPOINTS:
            if hour not in stages and hour*3600<=elapsed:
                stages[hour]=dict(**totals,selected=champion)
    for req,intent,receipt,b in tape.events():
        when=receipt["end"]
        close(when)
        role=req["role"]
        cost[role]=cost.get(role,0)+when-intent["begin"]
        if when>=WINDOW:
            continue
        if role=="state" and b.get("tag")=="window-expired":
            totals["edit_timeouts"]+=1
        if role=="state" and b.get("tag")=="compact-accepted":
            totals["compact"]+=1
        if role in ("generate","compact") and b.get("status")=="ok" and not receipt["late"]:
            name,args,why,_=action27.dispatch(b,role,synthetic=tape.origin["contract"].get("synthetic") is True)
            totals["malformed"]=totals.get("malformed",0)+int(why!="ok")
            totals["with_error_history"]=totals.get("with_error_history",0)+int(bool(b["wire"]["ws27"]["errors"]))
            if role=="generate" and why=="ok":
                last_action=sha([name,args])
                if last_error and last_error[0]==b["wire"]["workspace"]:
                    totals["after_error"]=totals.get("after_error",0)+1
                    totals["changed_action"]=totals.get("changed_action",0)+int(last_action!=last_error[1])
                    last_error=None
        if role=="tool":
            if b["status"]!="ok":last_error=(b.get("workspace"),last_action)
        if role in CALLS and b.get("sent"):
            totals["calls"]+=1
            totals["debug"]+=int(role=="debug")
            totals["unmetered_calls"]+=int(not b.get("response_ids"))
            totals["prompt_tokens"]+=len(b.get("prompt_ids",[]))
            totals["generated_tokens"]+=len(b.get("response_ids",[]))
        if role not in ("parent","train"):
            continue
        totals["attempts"]+=1
        totals["started"]+=int(b.get("trained",False))
        totals["completed"]+=int(b.get("train_completed",b["status"]=="ok"))
        code=b["program"]
        totals["duplicate"]+=int(code in versions)
        versions.add(code)
        ok=b["status"]=="ok" and not receipt["late"]
        if ok:
            good.add(code)
            totals["scored"]+=1
            if champion is None or b["units"]>champion["units"]:
                champion=dict(event=req["index"],units=b["units"])
            totals["immediate_recovery"]+=int(previous_error)
        else:
            key=(code,b.get("failure_kind",b["status"]))
            totals["repeated_failure"]+=int(key in bad)
            bad.add(key)
            totals["failures"]+=1
        previous_error=not ok
        totals["distinct_new"]=max(0,len(good)-1)
        if b.get("train_completed",ok):
            by_fit.append(dict(completed=totals["completed"],at=when,selected=champion))
    close(WINDOW)
    return dict(asof=stages,by_completed_fit=by_fit,seconds_by_role=cost)

"""CPU-only regressions for already paid decisions and event completeness."""
import os
import sys
import json
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
from session_trial import Session, Stop, scenario, run, replay, suite, check
from opportunity import example, assess, layers
from verify_session import verify, cache_check, as_of


def denied(fn,*args,**kwargs):
    try:fn(*args,**kwargs)
    except ValueError:return
    raise AssertionError("accepted contradictory evidence")


def cache_controls():
    k=dict(run="trial",tree="v1",dependencies="set1",parameters="p",seed=3,
           environment="synthetic",entry="stub",artifact="index",epoch=2)
    old=dict(k,observed=5,complete=True,drained=True)
    now=dict(k,at=8,expires=12,permitted=True,present=True,checked=True,check_cost=1)
    check(cache_check(old,now,11)=="verified",501)
    for key in k:
        val=now[key]+1 if type(now[key]) is int else "changed"
        check(cache_check(old,dict(now,**{key:val}),11)=="denied",502)
    for key in ("permitted","present","checked"):
        check(cache_check(old,dict(now,**{key:False}),11)=="denied",503)
    check(cache_check(old,now,12)=="denied",504)
    check(cache_check(dict(old,drained=False),now,11)=="denied",505)
    check(cache_check(None,now,11)=="unknown",506)
    check(cache_check(old,dict(now,check_cost=0),11)=="unknown",507)
    denied(cache_check,dict(old,observed=8),now,11)
    denied(cache_check,old,dict(now,score=0),11)


def inputs():
    x=example()
    check(assess(**x)["ready_by"]==85,510)
    check(assess(**dict(x,deadline=85))["status"]=="not_guaranteed",511)
    for k in ("paid_s","deadline","bounds","retained","attempts_left"):
        check(assess(**dict(x,**{k:None}))["status"]=="unknown",512)
    check(assess(**dict(x,in_flight=True))["status"]=="unknown",513)
    for k in ("submission_id","feedback","passed","actual_cost","winner","future"):
        denied(assess,**dict(x,**{k:1}))
    denied(assess,**dict(x,calls_left=True))
    denied(assess,**dict(x,bounds=dict(x["bounds"],execute=float("nan"))))
    plan=[dict(active=[.5,2],wall=[.5,2],submit=False,compact=False),
          dict(active=[1,1],wall=[1,1],submit=True,compact=False)]
    y=dict(x,calls_left=2,calls_needed=2,edit_s=29,edit_wall_s=44,paid_s=50,session_s=46)
    check(layers(y,plan,turns_done=0,turn_limit=8)["host_default"] is None,514)
    for key in ("active","wall","submit","compact"):
        test=deepcopy(plan)
        test[0][key]=None
        check(layers(y,test,turns_done=0,turn_limit=8)["explicit_reachable"] is None,515)
    z=dict(y,calls_left=0,edit_s=30)
    check(layers(z,plan,turns_done=0,turn_limit=8)["host_default"] is True,516)


def receipt_mutations(base):
    limits=dict(deadline=100,call_limit=4,attempt_limit=3)
    check(verify(base,**limits)["outside_native"]==7,520)
    for key in ("paid_s","session_s","remaining","fresh","ordinary","calls"):
        denied(verify,dict(base,**{key:base[key]+1}),**limits)
    for key,value in (("previous_submission",99),("first_delivery",0),("ordinary_delivery",1),
                      ("trigger","explicit"),("edit_wall_s",1),("closed_at",100),("drained",False)):
        copy=deepcopy(base)
        copy["attempts"][1][key]=value
        denied(verify,copy,**limits)
    for kind,key,value in (("feedback_appended","submission",9),("queue","start",88),
                            ("checkpoint","cost",2),("resume","event","v1"),
                            ("request","observed",[[1,"direct"]])):
        copy=deepcopy(base)
        next(e for e in copy["events"] if e["kind"]==kind)[key]=value
        denied(verify,copy,**limits)
    denied(verify,dict(base,events=base["events"][:-1]),**limits)
    denied(verify,base,**dict(limits,call_limit=3))
    for k,v in (("paid_s",9),("session_s",8),("calls_left",8),("attempt",2),
                ("submission_id",1),("actual_expense",1)):
        copy=deepcopy(base)
        copy["decisions"][0]["point"][k]=v
        denied(verify,copy,**limits)
    copy=deepcopy(base)
    copy["decisions"][0]["projected"]=copy["decisions"][1]["projected"]
    denied(verify,copy,**limits)
    denied(verify,dict(base,decisions=base["decisions"][1:]),**limits)
    for field,value in (("run","other"),("event",base["events"][-1]["event"])):
        copy=deepcopy(base)
        copy["decisions"][0]["point"][field]=value
        denied(verify,copy,**limits)
    for change in (dict(submit_index=-1),dict(trigger="wall",submit_index=None)):
        copy=deepcopy(base)
        first=next(e for e in copy["events"] if e["kind"]=="handoff")
        first.update(change)
        copy["attempts"][0].update(change)
        denied(verify,copy,**limits)
    copy=deepcopy(base)
    next(e for e in copy["events"] if e["kind"]=="trace")["call"]=True
    denied(verify,copy,**limits)
    copy=deepcopy(base)
    copy["attempts"][0]["attempt"]=True
    denied(verify,copy,**limits)
    copy=deepcopy(base)
    copy["attempts"][1]["derived_from"]="initial"
    denied(verify,copy,**limits)
    copy=deepcopy(base)
    last=[e for e in copy["events"] if e["kind"]=="handoff"][-1]
    last["tree"]=copy["attempts"][-1]["tree"]=copy["attempts"][-2]["tree"]
    denied(verify,copy,**limits)
    copy=deepcopy(base)
    item=next(e for e in copy["events"] if e.get("observed"))
    item["observed"].append([item["observed"][0][0],"summary"])
    denied(verify,copy,**limits)
    denied(as_of,copy["events"],item["order"])
    need_before=item["order"]-1
    check(as_of(copy["events"],need_before)==as_of(base["events"],need_before),523)
    es=base["events"]
    for position in range(1,len(es)+1):
        prefix=es[:position]
        check(as_of(prefix,position)==as_of(es,position)==
              as_of(prefix+[None,{}],position),524)
    i=next(e["order"] for e in es if e["kind"]=="request" and e["call"]==4)
    earlier,after=as_of(es,i-1),as_of(es,i)
    check(earlier["paid_s"]==after["paid_s"] and len(earlier["first_delivery"])==1 and
         len(after["first_delivery"])==2,521)
    check(as_of(es[:i-1],i-1)==earlier==as_of(es[:i-1]+[{}],i-1),522)
    denied(as_of,es[:i-1],i)


class BoundaryOnly(Session):
    """Stop at the retry request, before consuming another response."""
    def record_boundary(self):
        super().record_boundary()
        if self.attempts:
            self.stop_reason="boundary_seen"
            raise Stop


def clock_probe(loaded):
    table=[]
    for receipt in (.75,2.75):
        cfg=dict(scenario(),compact=False,restore_after_first=False,deadline=14.75,
                 session_limit=14.75,first_sync=receipt)
        results=[BoundaryOnly(cfg,flag,*loaded).collect() for flag in (False,True)]
        check(results[0]==results[1],530)
        r=results[0]
        totals=verify(r,deadline=14.75,call_limit=4,attempt_limit=3)
        table.append(dict(totals,receipt=receipt,windows=r["reached_windows"],stop=r["end"]))
    check(table[0]["windows"]==table[1]["windows"]==2 and
          table[0]["native_s"]==table[1]["native_s"]==12 and
          table[0]["paid_s"]==13.75 and table[1]["paid_s"]==15.75 and
          table[0]["stop"]=="boundary_seen" and table[1]["stop"]=="full_deadline_before_work",531)
    return table


def main(repo):
    inputs()
    cache_controls()
    base=run(repo)
    receipt_mutations(base)
    loaded=suite(repo,session_loop=True)
    rows=[]
    for name,settings in (("no_summary",dict(keep=False)),("queue_plus",dict(queue=3.)),
                          ("timeout",dict(timeout=True)),("unresolved",dict(timeout=True,drained=None)),
                          ("no_compact_budget",dict(call_limit=1))):
        cfg=dict(scenario(),**settings)
        res=replay(cfg,loaded)
        summary=verify(res,deadline=cfg["deadline"],call_limit=cfg["call_limit"],attempt_limit=3)
        if name=="unresolved":
            check(not res["attempts"] and res["end"]=="unknown_drain" and summary["open_effect"],532)
        elif name=="timeout":
            check(res["attempts"][0]["timed_out"] and res["paid_s"]==base["paid_s"]+1,533)
        elif name=="queue_plus":
            check(res["paid_s"]==base["paid_s"]+3 and
                  [x["edit_s"] for x in res["attempts"]]==[x["edit_s"] for x in base["attempts"]],534)
        elif name=="no_summary":
            check(res["attempts"][0]["ordinary_delivery"] is None and
                  res["attempts"][0]["delivery_via"]=="compact",535)
        else:check(res["calls"]==1 and res["end"]=="call_limit",536)
        rows.append(dict(summary,case=name,stop=res["end"]))
    return dict(normal=verify(base,deadline=100,call_limit=4,attempt_limit=3),
                receipt_delay=clock_probe(loaded),extras=rows)

if __name__=="__main__":
    os.environ["GIT_NO_LAZY_FETCH"]="1"
    check(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and __debug__,2)
    try:
        check(len(sys.argv)==2,2)
        output=main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(json.dumps(dict(code=exc.args[0] if exc.args and type(exc.args[0]) is int else 99)))
        raise SystemExit(1)
    print(json.dumps(output,sort_keys=True))

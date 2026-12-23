"""Shared 24 h event clock. Single writer under ledger.owner; isolated backends only."""
import json
import math
from pathlib import Path
import time
from source import check, atomic, sha
from ledger import rd, encoded, regular, Integrity

WINDOW=86400
CHECKPOINTS=(1,3,6,12,18,24)
TERM="0"*64


class Exhausted(BaseException):
    """Must not be swallowed by native MCTS.parse_eval_result's except Exception."""


class StopInfrastructure(BaseException):
    pass


NS=1_000_000_000
def elapsed_ns(a,b):
    check(a["boot"]==b["boot"],"host restart")
    if "wall_ns" in a or "wall_ns" in b:
        return max(b[k]-a[k] for k in ("wall_ns","mono_ns"))
    # Legacy offline fixture; production always supplies both integer counters.
    return round(max(b["wall"]-a["wall"],b["mono"]-a["mono"])*NS)

def late_at(t,deadline):
    return round(t*NS)>=round(deadline*NS)


class RealClock:
    def read(self):
        wall,mono=time.time_ns(),time.monotonic_ns()
        return dict(wall=wall/NS,mono=mono/NS,wall_ns=wall,mono_ns=mono,
                    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip())


class Tape:
    """Deterministic replay from immutable calls, not a second execution of the prefix."""
    def __init__(self,root,contract,clock):
        self.root=Path(root)
        self.clock=clock
        origin=self.root/"origin.json"
        if not origin.exists():
            check(not (self.root/"tape").exists(),"orphaned evidence")
            atomic(origin,dict(start=clock.read(),contract=contract))
        self.origin=rd(origin)
        check(self.origin["contract"]==contract,"contract drift")
        self.cursor=0
        self.tip=sha(self.origin)
        self.path=self.root/"tape"
        self.path.mkdir(exist_ok=True)
        self.elapsed=0.
        self.elapsed_now()

    def elapsed_now(self):
        a,b=self.origin["start"],self.clock.read()
        check(a["boot"]==b["boot"],"changed boot")
        dt=elapsed_ns(a,b)/NS
        check(math.isfinite(dt) and dt>=0,"bad clock")
        return dt

    def file(self,index,kind):
        return self.path/f"{index//256:05d}"/f"{index:08d}.{kind}.json"

    def effect(self,kind,key,perform,*,until=WINDOW,cap=WINDOW):
        """Callbacks get the smaller absolute remaining budget, not a fresh window.
        The only replayable completed state has both a sealed body and a time receipt.
        """
        i=self.cursor
        start=self.file(i,"intent")
        data=self.file(i,"body")
        end=self.file(i,"commit")
        request=dict(index=i,prev=self.tip,role=kind,key=sha(key),until=until,cap=cap)
        if end.exists():
            rec=rd(end)
            intent=rd(start)
            check(intent["request"]==request and rec["intent"]==sha(intent),"request/RNG drift")
            result=rd(data)
            check(rec["body"]==sha(result),"corrupt operation")
        else:
            check(not start.exists() and not data.exists(),"unknown effect: no retry")
            if self.file(self.cursor+1,"intent").exists():
                raise StopInfrastructure("noncontiguous operation log")
            check(not (self.root/"final.json").exists(),"cannot reopen closed run")
            now=self.elapsed_now()
            if now>=WINDOW:
                raise Exhausted()
            deadline=min(WINDOW,until,now+cap)
            intent=dict(request=request,begin=now,deadline=deadline)
            atomic(start,intent)
            remaining=deadline-self.elapsed_now()
            result=perform(remaining) if remaining>0 else {"status":"cutoff","drained":True}
            check(isinstance(result,dict) and result.get("drained") is True,"unconfirmed cleanup")
            check(result.get("status") in {"ok","candidate_error","timeout","cutoff","invalid"},
                  "backend failure is not a candidate outcome")
            atomic(data,result)
            completed=self.elapsed_now()  # durable body first; cutoff is strict
            rec=dict(intent=sha(intent),body=sha(result),end=completed,
                     late=late_at(completed,deadline))
            atomic(end,rec)
        check(intent["deadline"]==min(WINDOW,until,intent["begin"]+cap) and
              self.elapsed<=intent["begin"]<=rec["end"] and
              rec["late"]==late_at(rec["end"],intent["deadline"]),"timing drift")
        self.elapsed=rec["end"]
        self.cursor+=1
        self.tip=sha(rec)
        if rec["late"]:
            timeout=intent["deadline"]<WINDOW
            return {"status":"timeout" if timeout else "cutoff","drained":True,
                    "feedback":"execution timeout" if timeout else "budget exhausted"}
        return result

    def mark(self,name,key):
        return self.effect("state",[name,key],
                           lambda _: dict(status="ok",drained=True,at=self.elapsed_now(),tag=name,state=key))

    def events(self, *, prefetch=False):
        """One bounded record at a time, including failures/truncation, no whole-trace JSONL."""
        prev=sha(self.origin)
        last=0.
        def read_one(index):
            return tuple(rd(self.file(index,key)) for key in ("intent","commit","body"))
        def records():
            if not prefetch:
                yield from map(read_one,range(self.cursor))
                return
            # Restricted to immutable exports. Hash-chain and deadline checks stay serial.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=8) as pool:
                for start in range(0,self.cursor,12):
                    yield from pool.map(read_one,range(start,min(self.cursor,start+12)))
        for i,(intent,end,body) in enumerate(records()):
            req=intent["request"]
            check(req["index"]==i and req["prev"]==prev and sha(intent)==end["intent"]
                  and sha(body)==end["body"],"stream chain")
            check(last<=intent["begin"]<WINDOW and intent["begin"]<=end["end"] and
                  intent["deadline"]==min(WINDOW,req["until"],intent["begin"]+req["cap"]) and
                  end["late"]==late_at(end["end"],intent["deadline"]) and body.get("drained") is True,
                  "stored deadline or cleanup mismatch")
            last=end["end"]
            prev=sha(end)
            yield req,intent,end,body
        check(prev==self.tip,"tail mismatch")

    def freeze(self):
        stamp=self.clock.read()
        check(elapsed_ns(self.origin["start"],stamp)>=WINDOW*NS,"short window is not 24h")
        if "wall_ns" in stamp:atomic(self.root/"terminal-clock.json",stamp)
        check(not self.file(self.cursor,"intent").exists(),"unconsumed intent")
        for kind in ("body","commit","intent"):
            check(sum(1 for _ in self.path.glob("*/*."+kind+".json"))==self.cursor,
                  "extra or missing evidence")
        out=readout(self)
        atomic(self.root/"final.json",out)
        return out

    @classmethod
    def reopen_closed(cls,root,contract,clock):
        """Recover sealed evidence on the host, never issue any actions."""
        check((Path(root)/"origin.json").is_file(),"missing origin")
        final=rd(Path(root)/"final.json")
        t=cls(root,contract,clock)
        check(final["contract"]==sha(contract),"different final contract")
        t.cursor=final["operations"]
        t.tip=final["tip"]
        for _,_,commit,_ in t.events():
            t.elapsed=commit["end"]
        # Hour keys are integers in memory, strings after JSON decoding. Compare
        # original canonical bytes, not a lexically re-sorted re-encoding.
        check((Path(root)/"final.json").read_bytes()==encoded(readout(t)),
              "final does not follow committed choices")
        return t


def validate_fit(v):
    check(v.get("drained") is True and v["status"] in {"ok","candidate_error","timeout","cutoff"},
          "unknown training status")
    if v["status"]=="ok":
        check(type(v.get("units")) is int and 0<=v["units"]<=2000 and v.get("trained") is True,
              "unscored or nontraining result")
        for field in ("artifact","prediction","program","snapshot"):
            check(len(v[field])==64 and set(v[field])<=set("0123456789abcdef"),"bad fit digest")
    check(not {"audit","audit_score","truth","private"} & v.keys(),"nonpublic feedback")


def readout(tape):
    selected=None
    baseline=None
    unique=set()
    seen=set()
    snapshots={}
    costs={}
    history=[]
    errors=set()
    repeated=0
    repeat_error=0
    submissions=0
    failed=0
    truncated=0
    trainings=0
    first_gain=None
    inference=0
    compact=0
    for req,intent,receipt,body in tape.events():
        role=req["role"]
        t=receipt["end"]
        duration=t-intent["begin"]
        costs[role]=costs.get(role,0.)+duration
        if role in ("generate","compact","draft","improve","debug","analyze"):
            inference+=int(body.get("sent",False))
            compact+=int(role=="compact" and body["status"]=="ok" and not receipt["late"])
        if role not in ("parent","train"):
            continue
        submissions+=1
        validate_fit(body)
        trainings+=int(body.get("trained",False))
        if t>=WINDOW or body["status"]=="cutoff":
            truncated+=1
            continue
        code=body["program"]
        repeated+=int(code in seen)
        seen.add(code)
        if receipt["late"] or body["status"]!="ok":
            check(role!="parent","baseline failed")
            failed+=1
            failure=(code,body.get("failure_kind",body["status"]))
            repeat_error+=int(failure in errors)
            errors.add(failure)
            continue
        if role=="parent":
            check(baseline is None and submissions==1,"not common initial program")
            baseline=body["units"]
        elif code not in unique:
            check(baseline is not None,"missing anchor")
            if body["units"]>baseline and first_gain is None:
                first_gain=t
        unique.add(code)
        if selected is None or body["units"]>selected["units"]:
            selected={k:body[k] for k in ("units","program","snapshot","artifact","prediction")}
            selected.update(at=t,trial=req["index"])
        history.append(dict(at=t,training_count=trainings,units=selected["units"],
                            winner=selected["trial"],valid_distinct=len(unique)))
    check(baseline is not None,"no valid common parent")
    for hour in CHECKPOINTS:
        snapshots[str(hour)]=next((p for p in reversed(history) if p["at"]<3600*hour),None)
    from stream import progress
    view=progress(tape)
    check(view["asof"][24]["selected"]=={"event":selected["trial"],"units":selected["units"]},
          "independent online selector mismatch")
    return dict(contract=sha(tape.origin["contract"]),tip=tape.tip,operations=tape.cursor,
                live_curve=view["asof"],by_completed_fit=view["by_completed_fit"],
                selected=selected,visible_denominator=2000,parent_units=baseline,
                checkpoints=snapshots,by_completed_evaluation=history,
                first_strict_gain_s=first_gain,distinct_valid_new=len(unique)-1,
                attempts_including_parent=submissions,training_started=trainings,
                failed=failed,censored=truncated,duplicate_programs=repeated,
                repeated_same_failure=repeat_error,model_calls=inference,compacts=compact,
                elapsed_by_role=costs,last_receipt_s=tape.elapsed,external_audit=None)

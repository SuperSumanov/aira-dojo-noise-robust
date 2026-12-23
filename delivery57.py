"""Local receipt proof only. No scheduler or admission flow."""
from ledger import rd, check, sha, encoded
import action27

HEAD = """TWO-WINDOW LOCAL REHEARSAL
Make one distinct change to solution.py per window. Explicitly submit in each window.
Read the receipt before revising. Keep notes. The host never executes arbitrary source."""


def intro(contract, parent, feedback):
    return "\n".join((HEAD, contract, "Initial solution:", parent,
                      "Parent receipt: " + encoded(feedback).decode()))


class MissingFirstSubmission(RuntimeError):pass
class MissingSecondSubmission(RuntimeError):pass
class UnchangedSubmission(RuntimeError):pass

def expired(window):
    raise (MissingFirstSubmission if window==1 else MissingSecondSubmission)("no timely explicit submission")

def different(code,prior):
    if not code.strip() or sha(code.encode()) in prior:
        raise UnchangedSubmission("empty or duplicate candidate")

def prove(t,i,ordinal,feedback,*,read_only=False):
    cfg=t.origin["contract"]
    check(cfg["purpose"]=="qualification" and cfg["arm"]=="workspace" and ordinal in (1,2),"not WQ")
    from search import seed_for
    rows=[]
    for j,role in zip(range(i-2,i+1),("generate","snapshot","train")):
        b=rd(t.file(j,"body"))
        it=rd(t.file(j,"intent"))
        e=rd(t.file(j,"commit"))
        req=it["request"]
        check(req["role"]==role and req["index"]==j and e["body"]==sha(b)
              and e["intent"]==sha(it) and b["drained"] is True and
              (not rows or req["prev"]==sha(rows[-1][2])),"interrupted action chain")
        rows.append((req,b,e))
    (g,m,ge),(s,snap,se),(k,r,ce)=rows
    check(m["status"]==snap["status"]=="ok" and m["stop"]=="stop" and
          not ge["late"] and not se["late"] and g["key"]==sha(m["wire"]) and
          g["until"]==s["until"] and se["end"]<s["until"],"missing timely snapshot")
    name,args,why,_=action27.dispatch(m,"generate",synthetic=cfg.get("synthetic") is True)
    check((name,args,why)==("train_eval",{},"ok"),"not a submission")
    program=sha(snap["code"].encode())
    seed=seed_for(cfg["fit_seed"],0)
    status="timeout" if ce["late"] else r["status"]
    expected=dict(ordinal=ordinal,status=status,program=program,seed=seed,
        score=r["units"]/2000 if status=="ok" else None,
        output="execution timeout" if ce["late"] else r.get("feedback","")[:8192])
    check(program==r["program"]!=cfg["parent"] and r["trained"] is True and seed==r["seed"]
          and r["ordinal"]==ordinal and k["cap"]==600 and r["status"] in ("ok","timeout","candidate_error")
          and feedback==expected,"invalid submission or feedback")
    check(r["snapshot"] == m["wire"]["workspace"] == snap["snapshot"]
          and s["key"] == sha([r["snapshot"], snap["git"]])
          and k["key"] == sha(dict(ordinal=ordinal, program=program, seed=seed,
                                    context={"request": i-2, "segment": m["wire"]["segment"]},
                                    workspace=r["snapshot"], git=snap["git"])),
          "training receipt is not bound to the submitted tree")

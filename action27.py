"""Both switches are independently versioned and bound to SPEC, never chosen by the model."""
import math, json
from ledger import sha,check,encoded
from scoped_format import prepare,parse_action
from offline_contract import SCHEMAS, signature
from phase_schema import duplicate_free,bad_constant,finite

CONSTRAIN=True
PROJECT=True
def policy():
    return dict(version=27, constrain=CONSTRAIN, project=PROJECT)

def envelope(scope,stage,settings,payload):
    q,proof=prepare(scope,stage,settings,payload)
    if not CONSTRAIN:
        proof=dict(proof,ordered_constraint_sha=None)
    return (q if CONSTRAIN else payload),dict(**policy(),request=proof)

def echo(result,ids):
    choice=result["choices"][0]
    actual=choice.get("prompt_token_ids")
    check(type(actual) is list and actual and all(type(i) is int and i>=0 for i in actual)
          and actual==ids,"missing or mismatched choice prompt echo")
    if "prompt_token_ids" in result:
        check(encoded(result["prompt_token_ids"])==encoded(actual),"conflicting top level echo")
    check(choice.get("finish_reason") in ("stop","length") and type(choice.get("text")) is str
          and type(result.get("id")) is str and result["id"],"unknown completion terminal")
    return dict(source="choices[0]",top="prompt_token_ids" in result,ids=actual)

def verify_echo(w):
    e=w["echo"]
    check(e["source"]=="choices[0]" and type(e["top"]) is bool and type(e["ids"]) is list and
          encoded(e["ids"])==encoded(w["prompt_ids"]) and w.get("stop") in ("stop","length") and
          type(w.get("text")) is str and w.get("service_id"),"unverified wire")

def short_action(w,stage):
    obj,why=parse_action("short",stage,w["text"],w["stop"])
    return obj or {"tool":"invalid","args":{}}

def long_stage(role):
    return {"generate":"edit","compact":"compact"}[role]

def dispatch(body,role,*,synthetic=False):
    """Use the same boundary for parsing and history. Never extract an inner JSON."""
    raw=body["text"]
    if not synthetic:
        verify_long(role,body)
    if not synthetic or "</think>" in raw:
        before,mark,text=raw.partition("</think>")
        if not CONSTRAIN and not mark:raw="</think>"+raw;text=before
        obj,reason=parse_action("workspace",long_stage(role),raw,body.get("stop"))
    else:
        # Trusted non-thinking CPU fixture (never accepted as a real actor).
        text=raw
        obj,reason=parse_action("workspace",long_stage(role),"</think>"+raw,body.get("stop","stop"))
    if not obj:return "invalid",{},reason,text
    return obj["tool"],obj["args"],reason,text

def expected(scope,stage,opts,ids):
    cfg={k:opts[k] for k in ("model","max_tokens","seed","temperature")}
    if scope=="workspace":cfg["top_p"]=opts["top_p"]
    p=dict(cfg,prompt=ids,return_token_ids=True,skip_special_tokens=True,logprobs=1)
    return envelope(scope,stage,opts if scope=="workspace" else dict(thinking=False),p)[1]

def verify_long(role,body):
    verify_echo(body)
    w=body["wire"]
    check(w["ws27"]["flags"]==policy() and body["format27"]==expected("workspace",long_stage(role),
          w["settings"],body["prompt_ids"]),"wrong workspace response contract")

def append_rejection(messages,trail,turn,reason):
    # No tool action or snapshot may intervene. Each caller feeds only observed rejections.
    if trail and trail[-1]["index"]==len(messages)-1 and trail[-1]["stage"]=="edit":
        entry=trail[-1]
    else:
        entry=dict(stage="edit",index=len(messages),turns=[],kinds={})
        trail.append(entry)
        messages.append(None)
    entry["turns"].append(turn)
    counts=entry["kinds"]
    counts[reason]=counts.get(reason,0)+1
    messages[-1]={"role":"user","content":encoded({"error":{"code":"invalid_action",
      "failed":len(entry["turns"]),"stage":"edit","kinds":counts,"required":"one_json_object"}}).decode()}

def contract(segment,trail):
    return dict(flags=policy(),segment=segment,errors=json.loads(encoded(trail)))

def verify_short(req,w):
    verify_echo(w)
    opts=w["sampling"]
    limit=req["compact_plan"]["cap"] if req.get("compact_plan") else 3072
    check(opts==dict(temperature=.7,seed=req["seed"],model="qwen3.8-27b",max_tokens=limit,
          return_token_ids=True,logprobs=1,skip_special_tokens=True) and
          len(w["response_ids"])<=limit and req["seed"]==26121301+req["turn"] and
          w["format27"]==expected("short",req["stage"],opts,w["prompt_ids"]),"short contract mismatch")

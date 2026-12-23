"""Frozen WS27 CPU-checked contract. Tool execution remains under sandbox control."""
import hashlib
import json
from copy import deepcopy
from pathlib import PurePosixPath
from phase_schema import SCHEMAS as BASE, classify as decode, request_payload as original_request

def branches(schema):
    return schema.get("anyOf",[schema])

def variants(stage):
    """Admit canonical and observed wire styles, not permutations of filesystem values."""
    out=[]
    for spec in branches(BASE[stage]):
        f=spec["properties"]["args"]["properties"]
        orders=[list(f)]
        if stage=="resume":
            orders.append(sorted(f))  # host user message is generated with sort_keys=True
        if set(f)>={"path","command"}:
            orders.append(["path","command"]+[k for k in f if k not in ("command","path")])
        for order in orders:
            block=deepcopy(spec)
            p=block["properties"]
            a=p["args"]
            a["properties"]={k:f[k] for k in order}
            a["required"]=[k for k in order if k in a["required"]]
            out.append(block)
            # Canonical serialization of a call by a host puts args first.
            out.append({**block,"properties":{"args":a,"tool":p["tool"]},"required":["args","tool"]})
    return {"anyOf":out}

SCHEMAS={s:variants(s) for s in BASE}

def signature(spec):
    return hashlib.sha256(json.dumps(spec,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def request_payload(payload,stage):
    if type(payload.get("max_tokens")) is not int or type(payload.get("n",1)) is not int:
        raise ValueError("invalid budgets")
    if set(payload)&{"stop","stop_token_ids","best_of","ignore_eos","extra_body","guided_grammar","guided_regex"}:
        raise ValueError("unexpected service fields")
    if stage not in BASE:raise ValueError("unknown stage")
    q=original_request(payload,stage)
    q["structured_outputs"]={"json":SCHEMAS[stage]}
    return q

def classify(stage,text,finish):
    obj,reason=decode(stage,text,finish)
    if reason=="ok":
        args=obj["args"]
        if "insert_line" in args and type(args["insert_line"]) is not int:return None,"action_shape"
        if "seconds_at_compact" in args and type(args["seconds_at_compact"]) is not int:return None,"action_shape"
    return obj,reason

def state_check(stage,obj,*,expected=None):
    """Only preconditions. Success NEVER authorizes execution. Sandbox/ledger still mandatory."""
    args=obj["args"]
    if stage=="resume":
        if not expected or args!=expected:return "ack_mismatch"
    if stage=="finish" and args["last_id"]!="E02":return "wrong_round"
    if stage=="compact" and (args["last_id"]!="E01" or not 12<=len(args["summary"])<=3000):return "bad_handoff"
    if obj["tool"]=="text_editor":
        path=args["path"]
        p=PurePosixPath(path)
        if not path or "\0" in path or ".." in p.parts or p.is_absolute() and not p.is_relative_to("/workspace"):
            return "editor_path"
        if stage=="notes" and str(p) not in ("notes.md","/workspace/notes.md"):return "notes_path"
        if args["command"]=="str_replace" and not args["old_str"]:return "empty_match"
        if args["command"]=="insert" and args["insert_line"]<0:return "insert_line"
    return "pass_to_original_checks"

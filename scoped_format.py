"""Frozen WS27 CPU-checked contract. Tool execution remains under sandbox control."""
import json
from copy import deepcopy
from offline_contract import SCHEMAS,signature,request_payload,classify

def long_spec(stage):
    if stage not in ("edit","compact"):raise ValueError("not a long workspace stage")
    spec=deepcopy(SCHEMAS[stage])
    for entry in spec["anyOf"]:
        p=entry["properties"]
        name=p["tool"]["enum"][0]
        if name=="train_eval":
            p["args"]={"type":"object","properties":{},"required":[],"additionalProperties":False}
        if name=="compact":
            p["args"]={"type":"object","properties":{"summary":{"type":"string"}},
                       "required":["summary"],"additionalProperties":False}
    return spec

def long_rule(stage):
    # No service-global reasoner change. Input template already ends with an opening think.
    obj={"type":"structural_tag","format":{"type":"sequence","elements":[
        {"type":"any_text","excludes":["</think>"]},
        {"type":"const_string","value":"</think>"},
        {"type":"regex","pattern":r"[ \t\r\n]*"},
        {"type":"json_schema","json_schema":long_spec(stage),"style":"json","any_order":False}]}}
    return {"structural_tag":json.dumps(obj,separators=(",",":"),ensure_ascii=False,allow_nan=False)}

def prepare(scope,stage,settings,payload):
    """At the final HTTP boundary. Returns request and an ordered constraint fingerprint."""
    if scope=="dojo":
        return payload,None  # including Analyze's existing schema
    if (not payload.get("prompt") or payload.get("model")!="qwen3.8-27b" or settings.get("adapter") is not None
            or payload.get("return_token_ids") is not True or payload.get("skip_special_tokens") is not True
            or payload.get("logprobs")!=1 or type(payload.get("seed")) is not int or
            type(payload.get("max_tokens")) is not int or len(payload["prompt"])+payload["max_tokens"]>65536):
        raise ValueError("identity or token budget")
    if scope=="short":
        if settings.get("thinking") is not False or payload.get("temperature")!=.7:
            raise ValueError("unexpected short sampling")
        q=request_payload(payload,stage)
    elif scope=="workspace":
        if (settings.get("enable_thinking") is not True or settings.get("reasoning_effort")!="medium"
            or payload.get("temperature")!=.6 or payload.get("top_p")!=.95
            or payload["max_tokens"]!=(3072 if stage=="compact" else 16384)
            or set(payload)!={"max_tokens","temperature","top_p","model","seed","logprobs","prompt",
                              "return_token_ids","skip_special_tokens"}):
            raise ValueError("unexpected long sampling")
        q=dict(payload,structured_outputs=long_rule(stage))
    else:raise ValueError("unknown scope")
    return q,dict(contract="offline-single-v2",scope=scope,stage=stage,
                  ordered_constraint_sha=signature(q["structured_outputs"]))

def parse_action(scope,stage,raw,finish):
    if scope=="short":return classify(stage,raw,finish)
    if scope!="workspace" or stage not in ("edit","compact"):raise ValueError("not this parser")
    if finish!="stop":return None,"truncated" if finish=="length" else "unfinished"
    # This parser is valid ONLY for the associated structural tag, where the first
    # delimiter is compulsory. Never use it for arbitrary stored prose or a legacy wire.
    if not isinstance(raw,str):return None,"no_boundary"
    _,delimiter,answer=raw.partition("</think>")
    if not delimiter:return None,"no_boundary"
    if stage=="edit":
        cmd,why=classify(stage,answer,finish)
        if cmd and cmd["tool"]=="train_eval" and cmd["args"]:return None,"action_shape"
        return cmd,why
    from phase_schema import duplicate_free,bad_constant,finite
    try:
        obj=json.loads(answer,object_pairs_hook=duplicate_free,parse_constant=bad_constant,parse_float=finite)
        json.dumps(obj,ensure_ascii=False,allow_nan=False).encode()
    except (ValueError,OverflowError,RecursionError,TypeError,UnicodeError):
        return None,"not_one_json"
    if (not isinstance(obj,dict) or set(obj)!={"tool","args"} or obj["tool"]!="compact"
        or not isinstance(obj["args"],dict) or set(obj["args"])!={"summary"}
        or not isinstance(obj["args"]["summary"],str) or not obj["args"]["summary"].strip()):
        return None,"action_shape"
    return obj,"ok"

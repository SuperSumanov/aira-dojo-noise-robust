"""Frozen WS27 CPU-checked contract. Tool execution remains under sandbox control."""
import json, math

S={"type":"string"}
N={"type":"integer"}
def closed(fields,optional=()):
    return {"type":"object","properties":fields,"required":[k for k in fields if k not in optional],"additionalProperties":False}

def action(tool,fields,optional=()):
    return closed({"tool":{"type":"string","enum":[tool]},"args":closed(fields,optional)})

def editor(verb,**kwargs):
    return action("text_editor",{"command":{"type":"string","enum":[verb]},"path":S,**kwargs})

WRITES=[editor("create",file_text=S),editor("str_replace",old_str=S,new_str=S),editor("insert",insert_line=N,new_str=S)]
SCHEMAS={
    "edit":{"anyOf":[action("bash",{"command":S}),editor("view"),*WRITES,action("train_eval",{"note":S},("note",))]},
    "notes":{"anyOf":WRITES},
    "compact":action("compact",{"last_id":S,"summary":S}),
    "resume":action("resume",{"last_id":S,"trained":S,"current":S,"status":S,
        "score":{"anyOf":[{"type":"number"},{"type":"null"}]},"seconds_at_compact":N}),
    "finish":action("finish",{"last_id":S}),
}
# This is the existing cap, not an extra recovery allowance.
def limit(stage):
    return 1200 if stage=="compact" else 3072

def duplicate_free(kv):
    d=dict(kv)
    if len(kv)!=len(d):raise ValueError("duplicate")
    return d

def bad_constant(_):raise ValueError("non-finite")

def finite(text):
    f=float(text)
    if not math.isfinite(f):raise ValueError("non-finite")
    return f

def matches(spec, value):
    """Closed subset used by SCHEMAS only. Reject unfamiliar schema keywords."""
    if set(spec) == {"anyOf"}:
        return any(matches(option, value) for option in spec["anyOf"])
    kind = spec["type"]
    if kind == "object":
        if (set(spec) != {"type", "properties", "required", "additionalProperties"}
                or spec["additionalProperties"] is not False):
            raise ValueError("unsupported object schema")
        fields = spec["properties"]
        return (type(value) is dict and set(spec["required"]) <= value.keys() <= fields.keys()
                and all(matches(fields[k], v) for k, v in value.items()))
    if set(spec) - {"type", "enum"}:
        raise ValueError("unsupported primitive schema")
    return (type(value) in {"string": (str,), "integer": (int,), "number": (int, float),
                            "null": (type(None),)}[kind]
            and ("enum" not in spec or value in spec["enum"]))


def classify(stage,text,finish):
    """No scanning for inner JSON, repair, tool execution, feedback spoofing or retries."""
    if stage not in SCHEMAS:raise ValueError("unknown phase")
    if finish!="stop":return None,"truncated" if finish=="length" else "unfinished"
    if not isinstance(text,str) or not text.strip():return None,"empty"
    try:
        obj=json.loads(text,object_pairs_hook=duplicate_free,parse_constant=bad_constant,parse_float=finite)
        json.dumps(obj,allow_nan=False,ensure_ascii=False).encode("utf-8")
    except (ValueError,TypeError,UnicodeError,OverflowError,RecursionError):
        return None,"not_one_json"
    if not matches(SCHEMAS[stage], obj):return None,"action_shape"
    return obj,"ok"

def request_payload(current,stage):
    """Short non-thinking /v1/completions request. Keep the effective model settings."""
    if current.get("n",1)!=1 or current.get("max_tokens",0) not in range(1,limit(stage)+1):
        raise ValueError("unexpected call budget")
    if set(current)&{"response_format","guided_json","structured_outputs","grammar","tools"}:
        raise ValueError("mixed wire contracts")
    return dict(current,structured_outputs={"json":SCHEMAS[stage]})

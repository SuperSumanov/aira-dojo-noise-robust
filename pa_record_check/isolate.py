"""Verify one local object, then run only four reviewed in-memory AST fragments."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap
from types import SimpleNamespace as Box

PIN="02d7d5725ed4332c31ad9bd579faefe441351163"
FILE="src/persistent_agent/src/session.py"
BLOB="936ddbceecd3f18053b6116cea59127ab602e361"
FILE_DIGEST="f168ce8addc610664450339d81434fe16ec32b8ebf4b4837d29c398ea8efd829"
PARTS={
    755:(755,82,"f9b3980cdca2058d6b9e17a1bcf61f859cf618cc4d25c23252ee2029042d8839"),
    792:(807,691,"b6fdaa2b93512789730b11913db87940cdd371095e942863ab89f8e1256d2177"),
    809:(844,1926,"86de6c46ff0c8a60a1c9b9f5d16dc8a46cdb4182ac40551d0da4b7dd92792f3e"),
    860:(869,518,"ad57abf54c084dff1f0bb81a320dd7cf278977003b1e3a39390d43094a59e952")}
CALLS={755:{"bool"},792:{"self.episodes.append","self._update_best_episode"},
       809:{"int","round","json.dumps","clean_and_truncate","feedback_lines.append",
            "self.messages.append",r"'\n'.join"},
       860:{"float","self.best_episode.get"}}
NAMES=set("""analysis bool exec_ok grade ep_record passed public_ep req self snapshot train_res
clean_and_truncate feedback_lines feedback_text int json next_edit_min round train_log verdict
Any best cur dict float str""".split())
ATTRS=set("""analysis.is_bug analysis.metric analysis.skipped analysis.summary feedback_lines.append
grade.valid_submission grade.warmup_score grade.warmup_feedback json.dumps req.entry_command
req.forced_fallback req.tool_call_id self.cfg self.cfg.episode_edit_timeout_s self.cfg.max_tool_output_chars
self.episode_id self.episodes self.episodes.append self.messages self.messages.append snapshot.commit
self._update_best_episode self.best_episode self.best_episode.get self.grader self.grader.lower_is_better""".split())
ATTRS.add(r"'\n'.join")
KINDS=set("""And Assign Attribute BoolOp Call Load Module Name Not Store UnaryOp Constant Dict Expr
Subscript Add BinOp Compare Div FormattedValue If IfExp IsNot JoinedStr List keyword
FunctionDef Gt Is Lt Or Return Tuple arg arguments""".split())

def need(cond,code):
    if not cond: raise ValueError(code)

def raw(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
def sha(b):return hashlib.sha256(b).hexdigest()

def verify_object(blob,data):
    need(blob==BLOB,"REV")
    need(len(data)==37782 and sha(data)==FILE_DIGEST,"FILE")
    need(hashlib.sha1(b"blob "+str(len(data)).encode("ascii")+b"\0"+data).hexdigest()==BLOB,"BLOB")

def prepare(repo,env):
    need(Path(repo).resolve(strict=True)==repo and repo.is_dir(),"REPO")
    need(FILE=="src/persistent_agent/src/session.py","PATH")
    def get(*args):
        r=subprocess.run(["git","--no-optional-locks","-C",str(repo),*args],env=env,
                         input=b"",capture_output=True,timeout=6)
        need(r.returncode==0 and not r.stderr,"NO_PIN")
        return r.stdout
    target=PIN+":"+FILE
    blob=get("rev-parse","--verify",target).strip().decode("ascii")
    need(blob==BLOB,"REV")
    data=get("cat-file","blob",target)
    verify_object(blob,data)
    lines=data.splitlines(keepends=True)
    code={}
    for start,(end,size,key) in PARTS.items():
        piece=b"".join(lines[start-1:end])
        need(len(piece)==size and sha(piece)==key,"PART")
        need(not re.search(rb"(?i)(?:password|credential|api[_-]?key|secret|private[_-]?key|https?://|/home/|/research/|/mnt/|ssh\s|@)",piece),"SCREEN")
        graph=ast.parse(textwrap.dedent(piece.decode("utf-8")))
        need(all(type(n).__name__ in KINDS for n in ast.walk(graph)),"NODE")
        names={n.id for n in ast.walk(graph) if isinstance(n,ast.Name)}
        attrs={ast.unparse(n) for n in ast.walk(graph) if isinstance(n,ast.Attribute)}
        calls={ast.unparse(n.func) for n in ast.walk(graph) if isinstance(n,ast.Call)}
        need(names<=NAMES and attrs<=ATTRS and calls==CALLS[start],"DEPENDENCY")
        defs=[n for n in ast.walk(graph) if isinstance(n,ast.FunctionDef)]
        if start==860:
            need(len(defs)==1 and defs[0].name=="_update_best_episode" and not defs[0].decorator_list,"METHOD")
        else:need(not defs,"UNEXPECTED_DEF")
        code[start]=compile(graph,"<reviewed-"+str(start)+">","exec",dont_inherit=True)
    return code

def trial(code,value,bug):
    """One empty host, two approved submission records, no executable artifacts."""
    allow={k:fn for k,fn in (("bool",bool),("float",float),("dict",dict),("str",str),
                             ("int",int),("round",round))}
    host=Box(episodes=[],messages=[],best_episode=None,grader=Box(lower_is_better=True),
             cfg=Box(max_tool_output_chars=100,episode_edit_timeout_s=3600))
    ns={"__builtins__":allow,"Any":object,"self":host,
        "json":Box(dumps=json.dumps),"clean_and_truncate":lambda *args,**kwargs:""}
    exec(code[860],ns)
    host._update_best_episode=ns["_update_best_episode"].__get__(host)
    def best():
        return None if host.best_episode is None else host.best_episode["submission_id"]
    evidence=[]
    thin=[]
    rich=[]
    for sid,cv,warm,is_bug in ((1,.25,.125,False),(2,value,.25,bug)):
        host.episode_id=sid
        ns.update(exec_ok=True,grade=Box(valid_submission=True,warmup_score=warm,
                                         warmup_feedback=dict(status="scored",score=warm)),
                  analysis=Box(metric=cv,is_bug=is_bug,skipped=False,summary=""),
                  req=Box(entry_command="placeholder",forced_fallback=False,tool_call_id="t"+str(sid)),
                  ep_record=dict(submission_id=sid,episode_id=sid,attempt_id=1),
                  snapshot=Box(commit="v"+str(sid)),train_log="",
                  train_res=dict(exit_code=0,timed_out=False,duration_s=1.0))
        before=best()
        n,m=len(host.episodes),len(host.messages)
        exec(code[755],ns)
        exec(code[792],ns)
        after=best()
        exec(code[809],ns)
        need(len(host.episodes)==n+1 and len(host.messages)==m+1,"NO_APPEND")
        record=host.episodes[-1]
        need("submission_id" in record and type(record["submission_id"]) is int,"MISSING_ID")
        note=host.messages[-1]
        basic={k:record[k] for k in ("submission_id","passed","warmup_score")}
        thin.append(basic.copy())
        rich.append({**basic,**({"cv_metric":record["cv_metric"]} if "cv_metric" in record else {})})
        evidence.append(dict(key=record["submission_id"],passed=record["passed"],before=before,
                             after=after,updated=before!=after,record_added=True,feedback_added=True,
                             feedback_role=note["role"],tool_key_matches=note.get("tool_call_id")==ns["req"].tool_call_id,
                             cv_in_feedback=("extracted_cv_metric="+str(cv)) in note["content"],
                             warmup_in_feedback=json.dumps(ns["grade"].warmup_feedback,ensure_ascii=False) in note["content"],
                             cv_present=record.get("cv_metric") is not None))
        need(best()==after and type(after) in (int,type(None)),"READBACK")
    # Only detached projections and event facts leave this function.
    return raw({"rows":thin}),raw({"rows":rich,"lower_is_better":host.grader.lower_is_better}),raw(evidence)

"""Seven in-memory control paths. No service, evaluation, model or disk payload."""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace as Box

sys.path.insert(0,str(Path(__file__).resolve().parent))
import pin
from pin import need, OutOfScope

BEFORE="A\nslot=A"
AFTER="A\nslot=B"
ENTRY="virtual"
CMD="NOEXEC"
SLOT="delivery"
EDIT="edit_file"
SUBMIT="submit_and_evaluate"
TOOLS=[dict(type="function",function=dict(name=n)) for n in (EDIT,SUBMIT)]
# Input batches, expected full source, actual observations, pre-submit visibility.
CASES=(
    ("xml",("EQ",),AFTER,"EQ",False),
    ("native",("EQ",),AFTER,"EQ",False),
    ("xml",("ZQ",),BEFORE,"ZQ",False),
    ("xml",("MQ",),BEFORE,"MQ",False),
    ("xml",("QE",),BEFORE,"Q",False),
    ("native",("QE",),BEFORE,"Q",False),
    ("xml",("Z","Q"),BEFORE,"ZQ",True),
)
TARGET=dict(chains=7,replies=8,wire=15,cut=7,declarations=14,edit=5,written=2,
            rejected_zero=2,rejected_multiple=1,skipped_edit=2,handed=7,tool_obs=12,
            pre_visible=1,empty_grade=7,review=0)
COUNTS=dict.fromkeys(TARGET,0)
PHASE="init"


def add(key,n=1):
    COUNTS[key]+=n
    need(COUNTS[key]<=TARGET[key],"denominator")


def forbid(*args,**kwargs):
    raise OutOfScope("unexpected")


class Captured(BaseException):
    pass


class ExecutorError(Exception):
    pass


class APIUnavailable(Exception):
    pass


class Identifier:
    next_id=0

    @classmethod
    def uuid4(cls):
        cls.next_id+=1
        need(cls.next_id<=10,"identifier")
        return Box(hex=f"{cls.next_id:02x}"+"0"*30)


def transport_call(tag):
    if tag=="Q":
        return SUBMIT,dict(entry_file=ENTRY,entry_command=CMD,submission_path=SLOT,summary="fixed")
    return EDIT,dict(path=ENTRY,old_str={"E":"slot=A","Z":"slot=C","M":"A"}[tag],new_str="slot=B")


def response(batch,xml,serial):
    content=[]
    calls=[]
    for i,tag in enumerate(batch):
        name,args=transport_call(tag)
        if xml:
            content.append("<tool_call>\n"+json.dumps(dict(name=name,arguments=args))+"\n</tool_call>")
        else:
            calls.append(Box(id=f"fixed{serial}_{i}",function=Box(name=name,arguments=json.dumps(args))))
    message=Box(content="\n".join(content),reasoning_content=None,tool_calls=calls,model_extra={})
    choice=Box(message=message,finish_reason="tool_calls",model_extra={},logprobs=None)
    return Box(choices=[choice],model_extra={},usage=None)


class Text:
    def __init__(self):
        self.body=BEFORE
        self.writes=0
        self.samples=[]

    def is_file(self):
        return True

    def read_text(self,*,encoding):
        need(encoding=="utf-8","encoding")
        return self.body

    def write_text(self,text,*,encoding):
        need(encoding=="utf-8" and not self.writes,"write")
        self.writes+=1
        self.body=text
        add("written")

    def sample(self,stage):
        self.samples.append((stage,self.body))
        return self.body


def resolve(state,path):
    need(path==ENTRY and isinstance(state,Text),"path")
    return state


def readonly(state,path):
    need(state is path,"path")
    return False


def display(state,path):
    need(state is path,"path")
    return ENTRY


class Position:
    def __init__(self,pieces=()):
        self.pieces=pieces

    def __truediv__(self,name):
        need(type(name) is str and len(self.pieces)<2,"slot")
        return Position(self.pieces+(name,))

    def resolve(self):
        need(self.pieces==(SLOT,),"slot")
        return self

    def is_relative_to(self,root):
        return root.pieces==()

    def exists(self):
        return False

    unlink=forbid


def analysis(**kwargs):
    need(kwargs["skipped"] is True and kwargs["is_bug"] is True and
         kwargs["metric"] is None and kwargs["turns_used"]==0,"review")
    return Box(**kwargs,calls=(),effective_duration_s=0.,wall_duration_s=0.)


def request(**kwargs):
    need(not kwargs["forced_fallback"] and kwargs.get("tool_call_id")
         and kwargs["entry_command"]==CMD and kwargs["entry_file"]==ENTRY
         and kwargs["submission_path"]==SLOT,"submission")
    return Box(**kwargs)


def formatted(result,max_chars):
    need(result["exit_code"]==1 and not result["timed_out"] and max_chars==24000,"nonzero")
    return "MEM_NONZERO"


def clean(text,max_chars):
    need(text=="MEM_NONZERO" and max_chars>=len(text),"clean")
    return text


def fixtures():
    return dict(uuid=Identifier, time=Box(monotonic=lambda:0.,sleep=forbid),
                log=Box(info=lambda *a:None,warning=forbid),
                _format_qwen_tools_block=lambda tools,choice:"TOOLS",
                APIConnectionError=APIUnavailable,APIStatusError=APIUnavailable,
                APITimeoutError=APIUnavailable,ExecutorError=ExecutorError,
                _SubmissionRequest=request,AnalysisResult=analysis,
                _display_path=display,_is_under_readonly_data=readonly,
                _resolve_workspace_path=resolve,format_exec_observation=formatted,
                clean_and_truncate=clean,run_readonly_analysis=forbid)


class MemoryExecutor:
    def __init__(self,lib,text):
        self.lib=lib
        self.text=text
        self.kills=0
        self.edits=[]

    def edit_file(self,path,old,new):
        add("edit")
        payload=dict(path=path,old_str=old,new_str=new)
        need(payload in [transport_call(t)[1] for t in "EZM"],"edit_arguments")
        initial=self.text.body
        count=initial.count(old)
        try:
            result=self.lib.handle_edit_file(self.text,payload)
        except ValueError as problem:
            tb=problem.__traceback__
            while tb.tb_next is not None:
                tb=tb.tb_next
            need(tb.tb_frame.f_code is self.lib.handle_edit_file.__code__
                 and ((count==0 and tb.tb_lineno==17) or (count==2 and tb.tb_lineno==19))
                 and self.text.body==initial and not self.text.writes,"edit_error")
            self.edits.append("Z" if count==0 else "M")
            add("rejected_zero" if count==0 else "rejected_multiple")
            raise ExecutorError("ZERO_HIT" if count==0 else "TWO_HITS") from None
        need(count==1 and self.text.writes==1 and self.text.body==AFTER
             and result["path"]==ENTRY,"written")
        self.edits.append("E")
        return result

    def read_file(self,path,start_line,end_line):
        need((path,start_line,end_line)==(ENTRY,1,1000),"read")
        return {"content":self.text.sample("source")}

    def kill_all(self):
        need(not self.kills,"cleanup")
        self.kills+=1

    def exec(self,command,timeout_s):
        need(command==CMD and timeout_s==1. and self.kills==1,"execute")
        self.text.sample("entry")
        add("handed")
        return dict(exit_code=1,timed_out=False,duration_s=0.,stdout="",stderr="")

    read_image=write_file=forbid


class G:
    lower_is_better=True
    task_description=""
    def grade(self,*,submission_path,results_output_dir,exec_ok):
        need(submission_path.pieces==(SLOT,) and results_output_dir.pieces[0]=="episodes"
             and exec_ok is False,"grade")
        add("empty_grade")
        return Box(valid_submission=False,test_score=None,warmup_score=None,warmup_feedback={},report={})


def describe(batch,parsed,history):
    need(len(parsed)==len(batch)==len(history),"count_calls")
    for tag,call,record in zip(batch,parsed,history,strict=True):
        name,args=transport_call(tag)
        need(call.id and call.id==record["id"] and name==call.name==record["function"]["name"]
             and json.loads(call.arguments)==args==json.loads(record["function"]["arguments"]),"mapping")


class Client:
    def __init__(self,lib,mode,plan):
        self.lib=lib
        self.xml=mode=="xml"
        self.cfg=Box(tool_mode="qwen_xml" if self.xml else "native",model="memory",temperature=0.,
                     top_p=1.,extra_body={},reasoning_effort=None,preserve_thinking=True)
        self._client=Box(chat=Box(completions=Box(create=self.capture)))
        self.plan=plan
        self.incoming=[]
        self.outgoing=[]
        self.declared=[]
        self.assistants=[]

    def chat(self,**kwargs):
        need(len(self.incoming)==len(self.outgoing) and kwargs["tools"]==TOOLS,"chat")
        self.incoming.append(deepcopy(kwargs))
        answer=self.lib.chat(self,**kwargs)
        batch=self.plan[len(self.outgoing)-1]
        raw=answer.assistant_message
        describe(batch,answer.tool_calls,raw["tool_calls"])
        self.assistants.append(deepcopy(raw))
        self.declared.extend((tag,t.id) for tag,t in zip(batch,answer.tool_calls,strict=True))
        need(len(set(k for _,k in self.declared))==len(self.declared),"collision")
        add("declarations",len(batch))
        add("replies")
        return answer

    def capture(self,**kwargs):
        i=len(self.outgoing)
        need(len(self.incoming)==i+1 and i<=len(self.plan),"request_order")
        self.outgoing.append(deepcopy(kwargs))
        add("wire")
        if i==len(self.plan):
            add("cut")
            raise Captured()
        return response(self.plan[i],self.xml,COUNTS["wire"])

class Chain:
    def __init__(self,lib,mode,batches):
        self.lib=lib
        self.agent_llm=Client(lib,mode,batches)
        self.agent_tools=deepcopy(TOOLS)
        self.cfg=Box(max_turns_per_episode=4,turn_max_tokens=32,session_timeout_s=99.,
                     max_episodes=1,episode_edit_timeout_s=20.,train_timeout_s=1.,
                     max_tool_output_chars=8000,default_entry_command=CMD,
                     default_entry_file=ENTRY,default_submission_path=SLOT)
        self.episode_id=self.attempt_id=self.segment_id=1
        self.turn_id=self.submission_id=self.last_prompt_tokens=0
        self.edit_elapsed_s=self.session_elapsed_s=0.
        self.messages=[dict(role="system",content="system"),dict(role="user",content="start")]
        self.working_dir=Position()
        self.output_dir=Position()
        self.text=Text()
        self.executor=MemoryExecutor(lib,self.text)
        self.grader=G()
        self.episodes=[]
        self.best_episode=None
        self.records=[]
        self.history=[]
        self.trace=Box(append_episode=lambda v:self.records.append(deepcopy(v)),
                       append_llm_call=lambda v:self.history.append(deepcopy(v)))
        self.analysis_llm=None
        self.returns=[]

    def _current_edit_budget_s(self):return 20.
    def _status_footer(self):return ""
    def _maybe_compact(self):return False
    def _checkpoint(self):return None

    def _snapshot_git_episode(self):
        self.text.sample("snapshot")
        return Box(commit=None,error=None,diff_stat="",diff_text="")

    def _run_edit_window(self):
        return self.lib._run_edit_window(self)

    def _run_tool(self,name,args):
        need(name==EDIT,"other_tool")
        result=self.lib._run_tool(self,name,args)
        self.returns.append(result[0])
        return result

    def _read_entry_source(self,path):
        return self.lib._read_entry_source(self,path)

    def _run_episode_evaluation(self,req):
        need(self.episode_id==self.attempt_id==1 and not self.episodes,"retry")
        return self.lib._run_episode_evaluation(self,req)

    def _update_best_episode(self,ep):
        need(ep["passed"] is False and ep["cv_metric"] is None,"no_score")
        return self.lib._update_best_episode(self,ep)


def check_history(client,position,observations,expected_batches,edits):
    # Observe two independent copies, taken before calling the client and at create.
    incoming=client.incoming[position]["messages"]
    outgoing=client.outgoing[position]
    raw=incoming[2:]
    out=outgoing["messages"][2:]
    expected_calls=client.declared[:sum(map(len,expected_batches))]
    declared=[k for msg in raw if msg["role"]=="assistant" for k in msg["tool_calls"]]
    need([(tc["function"]["name"],tc["id"]) for tc in declared]==
         [(transport_call(t)[0],i) for t,i in expected_calls],"history_calls")
    need([msg for msg in raw if msg["role"]=="assistant"]==
         client.assistants[:len(expected_batches)],"assistant_messages")
    keyed={tag:uid for tag,uid in expected_calls}
    actual=[msg for msg in raw if msg["role"]=="tool"]
    need([msg["tool_call_id"] for msg in actual]==[keyed[tag] for tag in observations],
         "reply_ids")
    for tag,msg in zip(observations,actual,strict=True):
        text=msg["content"]
        if tag=="Q":
            need("MEM_NONZERO" in text,"failed_submission")
        else:
            need(len(edits)==1 and text==edits[0],"edit_observation")
            if tag=="Z":need("ZERO_HIT" in text,"zero_observed")
            if tag=="M":need("TWO_HITS" in text,"multiple_observed")
    if not client.xml:
        need(out==raw and outgoing["tools"]==TOOLS and outgoing["tool_choice"]=="auto","native")
        return
    need("tools" not in outgoing and "tool_choice" not in outgoing,"xml_wire")
    need([msg["role"] for msg in out]==["assistant","user"]*len(expected_batches),
         "wire_blocks")
    reply_order=[]
    for i,batch in enumerate(expected_batches):
        assistant,reply=out[2*i:2*i+2]
        need(set(assistant)==set(reply)=={"role","content"},"xml_outer")
        need(assistant["content"]==client.assistants[i]["content"] and
             assistant["content"].count("<tool_call>")==len(batch),"no_duplicate")
        objects=re.findall(r"<tool_call>(.*?)</tool_call>",assistant["content"],re.S)
        need(len(objects)==len(batch),"declarations")
        for obj,tag in zip(objects,batch,strict=True):
            name,args=transport_call(tag)
            need(json.loads(obj)==dict(name=name,arguments=args),"xml_order")
        responses=re.findall(r"<tool_response>(.*?)</tool_response>",reply["content"],re.S)
        need(len(responses)==(1 if batch.startswith("Q") else len(batch)),"xml_responses")
        reply_order.extend(block.strip() for block in responses)
    need(reply_order==[msg["content"].strip() for msg in actual],"xml_reply_order")


def check_case(lib,case):
    global PHASE
    mode,batches,expected,observations,pre=case
    chain=Chain(lib,mode,batches)
    client=chain.agent_llm
    PHASE="chain"
    try:
        lib.run(chain)
    except Captured:
        pass
    else:
        forbid()
    PHASE="observe"
    need(len(client.outgoing)==len(client.incoming)==len(batches)+1 and
         len(chain.history)==len(batches) and len(chain.episodes)==len(chain.records)==1,"opportunities")
    need((chain.episode_id,chain.attempt_id,chain.submission_id)==(1,2,1)
         and chain.best_episode is None and chain.edit_elapsed_s==0.,"retry_state")
    ep=chain.records[0]
    need(ep["passed"] is False and ep["train_exit_code"]==1 and not ep["train_timed_out"]
         and ep["valid_submission"] is False and ep["analysis_skipped"] is True
         and ep["analysis_turns"]==0 and not ep["forced_fallback"]
         and all(ep[k] is None for k in ("cv_metric","warmup_score","test_score")),"terminal")
    need(chain.text.samples==[("snapshot",expected),("source",expected),("entry",expected)],"entry")
    need(chain.text.writes==int(expected==AFTER) and
         chain.executor.edits==[v for v in observations if v!="Q"],"actions")
    need([(v["role"],v["content"]) for v in client.incoming[0]["messages"]]==
         [("system","system"),("user","start")],"prefix")
    need(client.incoming[-1]["messages"]==chain.messages,"captured")
    if pre:
        need(batches==("Z","Q"),"pre")
        check_history(client,1,"Z",("Z",),chain.returns)
        add("pre_visible")
    else:
        need(len(batches)==1,"batch")
    check_history(client,-1,observations,batches,chain.returns)
    add("skipped_edit",2-len(observations))
    add("tool_obs",len(observations))
    add("chains")


def report(ok,phase,counts):
    if ok:need(counts==TARGET and phase=="done","completion")
    need(phase in {"init","pin","chain","observe","done"},"phase")
    record=dict(status="complete" if ok else "stopped",phase=phase,
                confirmed=counts,planned=TARGET)
    raw=json.dumps(record,sort_keys=True,separators=(",",":"))
    need(len(raw)<2048 and json.loads(raw)==record,"report")
    return raw


def main():
    global PHASE
    need(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
         and Path(pin.__file__).resolve()==Path(__file__).resolve().with_name("pin.py"),"local")
    report(True,"done",TARGET)
    report(False,"init",COUNTS)
    PHASE="pin"
    lib=pin.load(sys.stdin.buffer,fixtures())
    for case in CASES:
        check_case(lib,case)
    need(Identifier.next_id==10,"xml_identifiers")
    output=report(True,"done",COUNTS)
    PHASE="done"
    return output


if __name__=="__main__":
    try:
        line=main()
    except BaseException:
        line=report(False,PHASE,COUNTS)
        print(line,flush=True)
        sys.exit(1)
    print(line,flush=True)

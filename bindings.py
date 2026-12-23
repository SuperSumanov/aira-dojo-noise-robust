"""Dependency injection at the workspace, model and training boundaries."""
import json
import time

from durable import StopInfrastructure, validate_fit
from ledger import scan, regular, atomic, snapshot, Rejected, check, sha, rd
from search import CONTEXT
from toolbox import COMMANDS, Deadline, LocalBox
from training import PARENT


class Project:
    """Identity and snapshot binding. The local box is for trusted synthetic input."""
    def __init__(self,box):
        self.box=box
        self.root=box.root
        self.work=self.root/"work"

    def identities(self):
        return sha(scan(self.work)),sha(scan(self.work,include_git=True))

    def check_current(self,state,git):
        check((state,git)==self.identities(),"live state no longer matches durable history")

    def initialize(self,parent,settings,left):
        end=time.monotonic()+left
        self.work.mkdir()
        atomic(self.work/"solution.py",parent.encode())
        atomic(self.work/"config.json",settings)
        self.box.bootstrap(end-time.monotonic())
        state,git=self.identities()
        check(snapshot(self.root,self.work)[0]==state,"parent changed at freeze")
        atomic(self.root/"fits/0/solution.py",parent.encode())
        return state,git

    def tool(self,name,args,state,git,left):
        end=time.monotonic()+left
        self.check_current(state,git)
        status="ok"
        try:
            result=self.box.tool(name,args,end-time.monotonic())
            text=result["text"]
            if result["exit"]!=0:
                status="candidate_error"
        except Deadline:
            status,text="timeout","Command stopped; inspect draft before the next action."
        except Rejected as exc:
            status,text="candidate_error",str(exc)
        current,fingerprint=self.identities()
        return dict(status=status,drained=True,feedback=text[:8192],workspace=current,git=fingerprint)

    def freeze(self,state,git,left):
        self.check_current(state,git)
        try:
            version,_=snapshot(self.root,self.work)
            check(version==state,"snapshot mismatch")
            source=regular(self.root/"snapshots"/version/"tree/solution.py",2<<20).decode("utf8")
        except (Rejected,UnicodeError,FileNotFoundError):
            return dict(status="candidate_error",drained=True)
        return dict(status="ok",drained=True,code=source,snapshot=version,git=git)


class Service:
    """Inject an approved local transport. No client or automatic server startup."""
    synthetic = False

    def __init__(self,transport):
        check(transport.model=="qwen3.8-27b" and transport.adapter is None
              and transport.local_only and transport.ids_verified and transport.medium_verified,
              "unqualified inference transport")
        self.identity = transport.identity
        self.transport=transport

    def count(self, messages, left):
        try:
            return len(self.tokens(messages, time.monotonic()+left))
        except Deadline:
            check(self.transport.aborted_and_drained(), "tokenizer timeout not drained")
            raise

    def tokens(self,messages,end):
        left=end-time.monotonic()
        if left<=0:raise Deadline()
        body=dict(model=self.transport.model,messages=messages,add_generation_prompt=True,
                  chat_template_kwargs=dict(enable_thinking=True,reasoning_effort="medium"))
        result=self.transport.post("/tokenize",body,left)
        ids=result["tokens"]
        check(ids and len(ids)==result["count"] and all(type(x)is int and x>=0 for x in ids),
              "invalid template result")
        return ids

    def generate(self,role,req,left):
        end=time.monotonic()+left
        cfg=req["settings"]
        sent=False
        try:
            ids=self.tokens(req["messages"],end)
            if len(ids)+cfg["max_tokens"]>CONTEXT:
                raise StopInfrastructure("prompt exceeded validated context; do not silently truncate")
            opts={k:cfg[k] for k in ("temperature","top_p","seed","max_tokens","model")}
            opts.update(prompt=ids,logprobs=1,return_token_ids=True,skip_special_tokens=True)
            import action27
            ws=role in ("generate","compact")
            proof=None
            if ws:
                check(req["schema"] is None and req["ws27"]["flags"]==action27.policy(),"bad stage or policy")
                opts,proof=action27.envelope("workspace",action27.long_stage(role),cfg,opts)
            elif req["schema"] is not None:
                opts["structured_outputs"]={"json":json.loads(req["schema"])}
            if time.monotonic()>=end:raise Deadline()
            sent=True
            result=self.transport.post("/v1/completions",opts,end-time.monotonic())
        except Deadline:
            check(self.transport.aborted_and_drained(),"unconfirmed model cancellation")
            return dict(status="timeout",sent=sent,drained=True)
        check(result["model"]==self.transport.model and len(result["choices"])==1,
              "response identity")
        choice=result["choices"][0]
        tokens=choice.get("token_ids")
        extra={}
        if ws:
            extra.update(echo=action27.echo(result,ids),format27=proof)
        usage=result["usage"]
        check(tokens and usage["completion_tokens"]==len(tokens) and usage["prompt_tokens"]==len(ids)
              and choice.get("prompt_token_ids")==ids,"missing or different actual tokens")
        return dict(status="ok",sent=True,drained=True,prompt_ids=ids,response_ids=tokens,
                    logprobs=(choice.get("logprobs") or {}).get("token_logprobs"),
                    text=choice["text"],stop=choice["finish_reason"],service_id=result["id"],**extra)


def frozen(root, state):
    folder = root / "snapshots" / state
    manifest = rd(folder / "manifest.json")
    check(sha(manifest) == state and scan(folder / "tree") == manifest,
          "frozen workspace corrupted")
    return folder / "tree"


class Backend:
    """An actor implements count/generate; a trainer sees only a frozen directory and ticket."""
    parent = PARENT

    def __init__(self, root, config, actor, trainer):
        self.root = root
        self.config = config
        self.actor = actor
        self.trainer = trainer
        self.identity = sha([actor.identity, trainer.identity, config])
        self.project = Project(LocalBox(root))
        self.tool = self.project.tool
        self.freeze = self.project.freeze
        self.generate = actor.generate
        self.count = actor.count

    def initialize(self, left):
        state, git = self.project.initialize(self.parent, self.config["training"], left)
        preview = dict(commands=list(COMMANDS), config=self.config["training"])
        return dict(status="ok", workspace=state, git=git, preview=preview, drained=True)

    def fit(self, code, key, left):
        stop = time.monotonic() + left
        self.project.check_current(key["workspace"], key["git"])
        tree = frozen(self.root, key["workspace"])
        check(regular(tree / "solution.py", 2 << 20) == code.encode(), "stale source")
        ticket = self.root / "fits" / str(key["ordinal"]) / "ticket.json"
        check(not ticket.exists(), "duplicate training dispatch")
        atomic(ticket, key)
        result = self.trainer.train_eval(tree, rd(ticket), stop - time.monotonic())
        validate_fit(result)
        check(result["snapshot"] == key["workspace"] and result["trained"] is True
              and type(result.get("observed_optimizer_steps")) is int
              and result["observed_optimizer_steps"] > 0, "no training evidence")
        frozen(self.root, key["workspace"])
        return result

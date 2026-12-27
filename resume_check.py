"""Local, single-fork checkpoint check. No real workspace or pending request is resumed."""
from copy import deepcopy
import os
import json
import sys
from pathlib import Path

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
try:
    from session_trial import Session, scenario, suite, digest, SUBMIT, check
except ImportError:
    if __name__ != "__main__":
        raise
    print(json.dumps({"code": 3}))
    raise SystemExit(1)


def verify_cut(mode, state, tree, local, paid):
    """Validate the specific safe point in this fixture, not arbitrary user state."""
    check(mode in ("mid", "completed", "active") and type(local) is int and local == 80, 634)
    finished = mode == "completed"
    active = 80 * (.25 + (22.25 if mode == "active" else .75))
    wall = active + 80
    expected = dict(episode_id=2 if finished else 1, attempt_id=1,
                    submission_id=int(finished), segment_id=0, turn_id=80, compactions=0)
    check(all(type(state[k]) is int and state[k] == v for k, v in expected.items()), 635)
    check(state["edit_elapsed_s"] == (0 if finished else active) and
          state["edit_wall_s"] == (0 if finished else wall) and
          state["session_elapsed_s"] == wall + (6 if finished else 0), 636)
    check(paid == wall + 80 * .5 + (7.25 if finished else 0) and tree == "v80", 637)
    history = state["messages"]
    check(len(state["episodes"]) == int(finished), 638)
    if finished:
        check(state["episodes"][-1]["passed"] is True and history[-1]["role"] == "user", 638)
        history = history[:-1]
    assistant, reply = history[-2:]
    tools = assistant.get("tool_calls", [])
    check(assistant["role"] == "assistant" and len(tools) == 1 and
          tools[0]["function"]["name"] == "edit" and reply["role"] == "tool"
          and reply["tool_call_id"] == tools[0]["id"], 639)

class Complete(Exception):
    pass

class Fork(Session):
    def __init__(self,loaded,mode,enabled,snapshot=None,expected_pin=None):
        opts=dict(scenario(),deadline=float("inf"),call_limit=float("inf"),
                  attempt_limit=float("inf"),restore_after_first=False,compact=False,
                  session_limit=86400.,queue=.25)
        super().__init__(opts,enabled,*loaded)
        self.cfg.cold_start_edit_timeout_s=1800.
        self.cfg.episode_edit_timeout_s=1200.
        self.cfg.edit_wall_timeout_s=3600.
        self.cfg.max_turns_per_episode=80
        self.cfg.max_episodes=200
        self.branch_mode=mode
        self.after_completed=(mode=="completed")
        self.target=2 if self.after_completed else 1
        self.forked=snapshot is not None
        self.copying=False
        self.capture=None
        self.start_sid=0
        self.ordinary_in_window={}
        self.after_fork=[]
        self.delivery_log=[]
        if snapshot is not None:
            # Only the existing state and unchanged synthetic workspace are restored.
            # Offset the independent ledger by the complete already-paid prefix.
            check(expected_pin is not None and digest(snapshot)==expected_pin,640)
            s=deepcopy(snapshot["payload"])
            verify_cut(mode,s,snapshot["external_tree"],snapshot["ordinary_in_prior_invocation"],
                       snapshot["paid"])
            self.restore_hash=digest(s)
            self.elapsed=snapshot["paid"]
            self.tree=snapshot["external_tree"]
            self.start_sid=s["submission_id"]
            self.actor=s["episode_id"],s["attempt_id"]
            self.mark("restore",1.5)
            self.part("restore",state=s)
            check(self.messages==s["messages"] and self.hardware_info==s["hardware_info"],620)
            self.copying=True
            self._checkpoint()
            self.copying=False
            self.after_fork=[]
            check(self.elapsed==snapshot["paid"]+2.,641)

    def model_cost(self, compact):
        check(not compact,621)
        return .25,.75

    def tool_cost(self):
        return 22.25 if self.branch_mode=="active" else .75

    def outcome(self):
        return "valid"

    def record_boundary(self):
        # A local counter for measurement only. The native local is never set or restored.
        self.ordinary_in_window[self.loops]=self.ordinary_in_window.get(self.loops,0)+1
        check(self.turn_id<=81,622)
        if self.forked:
            self.after_fork.append(dict(kind="ordinary",turn=self.turn_id,
                                   clock=self.elapsed,episode=self.episode_id,attempt=self.attempt_id))

    def proposals(self):
        return ["edit"] if self.turn_id<=80 else [SUBMIT]

    def append_episode(self,row):
        check(self.submission_id==self.start_sid+len(self.receipts)+1,623)
        self.receipts.append(deepcopy(row))
        self.mark("receipt_sync",.75,submission=self.submission_id)
        self.last_receipt=True

    def save_state(self,state):
        self.mark("checkpoint",.5,post_receipt=self.last_receipt)
        if self.copying:
            check(digest(state)==self.restore_hash,624)
            return
        post=self.last_receipt
        self.last_receipt=False
        if post:
            item=self.attempts[-1]
            item["closed_at"]=self.elapsed
            self.delivery_log.append(self.submission_id)
            if self.submission_id==self.target:
                raise Complete
        at_boundary=(self.turn_id==80 and
                     ((not self.after_completed and not post and self.submission_id==0)
                      or (self.after_completed and post and self.submission_id==1)))
        if at_boundary and not self.forked:
            check(self.compactions==0 and state["turn_id"]==80,625)
            verify_cut(self.branch_mode,state,self.tree,self.ordinary_in_window[self.loops],self.elapsed)
            if not post:
                check(self.messages[-1]["role"]=="tool" and self.tools is not None,626)
            self.capture=dict(payload=deepcopy(state),paid=self.elapsed,external_tree=self.tree,
                              native_clock=[self.edit_elapsed_s,self.edit_wall_s,self.session_elapsed_s],
                              ordinary_in_prior_invocation=self.ordinary_in_window[self.loops])
            self.forked=True
            self.mark("equal_wait",2.)

    def _run_episode_evaluation(self,req):
        if self.forked:
            self.after_fork.append(dict(kind="handoff",turn=self.turn_id,clock=self.elapsed,
                                  episode=self.episode_id,attempt=self.attempt_id))
        return super()._run_episode_evaluation(req)

    def finish(self):
        try:self.control_loop()
        except Complete:pass
        else:raise AssertionError("missing post-receipt checkpoint")
        row=self.attempts[-1]
        count=sum(s==self.target for s in self.delivery_log)
        check(count==1 and self.delivery_log[-1]==self.target,642)
        return dict(trigger=row["trigger"],episode=row["episode"],attempt=row["attempt"],
                    submission=row["submission"],global_turn=self.turn_id,compactions=self.compactions,
                    ordinary_current_invocation=self.ordinary_in_window.get(self.loops,0),
                    post_fork_ordinary=sum(x["kind"]=="ordinary" for x in self.after_fork),
                    events_after_fork=self.after_fork,tree=self.tree,entry=self.receipts[-1]["entry_command"],
                    paid=self.elapsed,trigger_at=row["trigger_at"],edit_s=row["edit_s"],
                    edit_wall_s=row["edit_wall_s"],session_s=row["session_s"],
                    outer_reset=[self.edit_elapsed_s,self.edit_wall_s],
                    feedback_at=row["feedback_appended"],feedback_count_after_fork=count,
                    next_input_after_final=None,checkpointed=row["closed_at"]==self.elapsed,
                    synthetic_pass=row["passed"],real_completion=None)

def trial(loaded,mode,watch):
    continuous=Fork(loaded,mode,watch)
    a=continuous.finish()
    s=continuous.capture
    check(s is not None and s["ordinary_in_prior_invocation"]==80,627)
    pin=digest(s)
    resumed=Fork(loaded,mode,watch,s,pin)
    b=resumed.finish()
    check(pin==digest(s) and a["tree"]==b["tree"] and a["entry"]==b["entry"],628)
    check(a["checkpointed"] and b["checkpointed"] and a["synthetic_pass"] and b["synthetic_pass"],629)
    for result in (a,b):
        extra=result["post_fork_ordinary"]
        check(extra in (0,1) and result["global_turn"]==80+extra and
              result["trigger_at"]==s["paid"]+2+1.75*extra and
              result["paid"]==result["trigger_at"]+7.25,643)
    if mode=="mid":
        check(a["trigger"]=="turn_limit" and b["trigger"]=="explicit"
              and a["global_turn"]==80 and b["global_turn"]==81 and b["paid"]-a["paid"]==1.75,630)
    if mode=="active":
        check(a["trigger"]==b["trigger"]=="active_edit" and a["paid"]==b["paid"]
              and a["post_fork_ordinary"]==b["post_fork_ordinary"]==0,631)
    if mode=="completed":
        check(a==b and a["trigger"]=="explicit" and a["episode"]==2 and
              continuous.inputs[-1]==resumed.inputs[-1],632)
    return dict(mode=mode,checkpoint_match=True,paid_prefix=s["paid"],
        state_counters={k:s["payload"][k] for k in ("episode_id","attempt_id","submission_id",
                         "turn_id","compactions","segment_id","edit_elapsed_s","edit_wall_s","session_elapsed_s")},
        local_before=s["ordinary_in_prior_invocation"],continuous=a,resumed=b)

def run(repo):
    loaded=suite(repo,session_loop=True)
    result=[]
    for mode in ("mid","completed","active"):
        off,on=[trial(loaded,mode,watch) for watch in (False,True)]
        check(off==on,633)
        result.append(dict(off,observation_equal=True))
    return result

def counts(repo):
    mid, completed, active = run(repo)
    return dict(code=0, cases=3,
                continuous=mid["continuous"]["global_turn"],
                resumed=mid["resumed"]["global_turn"],
                after_completion_extra=(completed["resumed"]["global_turn"]
                                        -completed["continuous"]["global_turn"]),
                at_edit_limit_extra=(active["resumed"]["global_turn"]
                                     -active["continuous"]["global_turn"]))


if __name__=="__main__":
    os.environ["GIT_NO_LAZY_FETCH"]="1"
    try:
        check(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
              and __debug__ and len(sys.argv)==3 and sys.argv[1]=="--repo",2)
        result=counts(Path(sys.argv[2]).resolve())
    except Exception as exc:
        result={"code":exc.args[0] if exc.args and type(exc.args[0]) is int else 99}
    print(json.dumps(result,sort_keys=True))
    raise SystemExit(int(bool(result["code"])))

"""Offline single-session fixture for continuing across paid attempts."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as Box
import json
import os
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from isolated_window import Window, SUBMIT, check, digest
from pinned_functions import suite
from opportunity import assess


class Pause(Exception):
    pass


class Stop(Exception):
    pass


def base_plan():
    # Each slot is a ceiling for one separate, non-overlapping cost, not an observation.
    return dict(restore=0., queue=3., generate=4., tool=2., handoff=2.,
                execute=6., feedback=3., seal=2.)


def scenario():
    return dict(deadline=100., session_limit=100., restore=1., first_sync=.75, queue=2.,
                attempt_limit=3, call_limit=4, timeout=False, drained=True,
                compact=True, keep=True, restore_after_first=True, current_bound=base_plan())


class Session(Window):
    """Only in-memory effects. The actual outer loop, window and verdict use the pinned code."""
    def __init__(self, config, observe, labels, code):
        super().__init__("explicit_default", observe, labels, code)
        self.options = deepcopy(config)
        self.cfg.max_episodes = 2
        self.cfg.session_timeout_s = config["session_limit"]
        self.cfg.cold_start_edit_timeout_s = 10.
        self.cfg.episode_edit_timeout_s = 1.
        self.cfg.edit_wall_timeout_s = 16.
        self.cfg.max_turns_per_episode = 3
        self.agent_tools = ("edit", SUBMIT)
        self.events = []
        self.observation = []
        self.attempts = []
        self.prior_feedback = []
        self.points = []
        self.actor = None
        self.last_receipt = False
        self.did_restore = False
        self.stop_reason = None
        self.loops = 0
        self.regular_calls = self.calls = 0
        self.previous_tree = None
        self.tree_sources = {}
        self.current = None
        # Observe entry only after the upstream loop itself has admitted the window.
        original = self._run_edit_window

        def enter():
            self.loops += 1
            check(self.loops < 6, 110)
            self.actor = (self.episode_id, self.attempt_id)
            self.mark("window_entry", edit_s=self.edit_elapsed_s, edit_wall_s=self.edit_wall_s,
                      session_s=self.session_elapsed_s)
            if self.elapsed >= self.options["deadline"]:
                self.stop_reason = "full_deadline_before_work"
                raise Stop
            if len(self.attempts) >= self.options["attempt_limit"]:
                self.stop_reason = "attempt_limit"
                raise Stop
            return original()

        self._run_edit_window = enter

    def note(self, kind, value):
        if self.observe:
            self.observation.append((kind, digest(value)))

    def mark(self, kind, cost=0., **fields):
        check(cost >= 0,111)
        began = self.elapsed
        self.elapsed += cost
        row = dict(run="sample", event="v"+str(len(self.events)+1), order=len(self.events)+1,
                   episode=self.actor[0], attempt=self.actor[1], kind=kind,
                   start=began, at=self.elapsed, cost=cost, **fields)
        self.events.append(row)
        self.note(kind,row)
        return row

    def record_boundary(self):
        o = self.options
        point = dict(run="sample", episode=self.episode_id, attempt=self.attempt_id,
                     order=len(self.events)+1, event="v"+str(len(self.events)+1),
                     paid_s=self.elapsed, edit_s=self.edit_elapsed_s, edit_wall_s=self.edit_wall_s,
                     session_s=self.session_elapsed_s, deadline=o["deadline"],
                     active_limit=self._current_edit_budget_s(), wall_limit=self.cfg.edit_wall_timeout_s,
                     session_limit=self.cfg.session_timeout_s, attempts_left=o["attempt_limit"]-len(self.attempts),
                     calls_left=o["call_limit"]-self.calls, calls_needed=1, retained=True,
                     dependencies_match=True, in_flight=False, bounds=deepcopy(o["current_bound"]))
        self.points.append(dict(point=point, projected=assess(**point)))
        self.mark("request_boundary", tree=self.tree, remaining=o["deadline"]-self.elapsed)

    def save_state(self, state):
        self.checkpoints.append(deepcopy(state))
        digest_before = digest(state)
        self.mark("checkpoint", .5, post_receipt=self.last_receipt)
        check(digest_before == digest(state),112)
        if not self.last_receipt:
            return
        self.last_receipt = False
        item = self.attempts[-1]
        item["closed_at"] = self.elapsed
        item["left"] = self.options["deadline"] - self.elapsed
        item["fresh_evaluation"] = (item["graded"] and item["drained"] is True and
                                    self.elapsed < self.options["deadline"])
        if self.elapsed >= self.options["deadline"]:
            self.mark("close_after_deadline")
        if self.options["restore_after_first"] and self.submission_id == 1 and not self.did_restore:
            raise Pause

    def append_llm_call(self, row):
        super().append_llm_call(row)
        self.mark("trace", .25, call=self.calls, operator=row["call_type"])

    def append_episode(self, row):
        check(self.submission_id == len(self.attempts)+1 and row["submission_id"] == self.submission_id,113)
        self.receipts.append(deepcopy(row))
        amount = self.options["first_sync"] if self.submission_id == 1 else .75
        self.mark("receipt_sync",amount,submission=self.submission_id)
        self.last_receipt = True

    def model_cost(self, compact):
        return (.5,1.5) if compact else (self.options["queue"],3.)

    def proposals(self):
        check(self.actor in ((1,1),(1,2),(2,1)),114)
        return ["edit"] if self.actor==(1,2) else ["edit",SUBMIT]

    def tool_cost(self):
        return .75

    def outcome(self):
        if self.actor==(1,1):
            return "timeout" if self.options["timeout"] else "invalid"
        return "valid"

    def chat(self, *, messages, max_tokens, tools=None, tool_choice=None):
        compact = tools is None
        self.index = 0
        if not compact:
            self.record_boundary()
        if self.elapsed >= self.options["deadline"] or self.calls >= self.options["call_limit"]:
            self.stop_reason = "full_deadline" if self.elapsed >= self.options["deadline"] else "call_limit"
            raise Stop
        self.calls += 1
        if not compact:
            self.regular_calls += 1
        incoming = deepcopy(messages)
        self.inputs.append(digest([incoming,max_tokens,tools,tool_choice]))
        sources = []
        for i, msg in enumerate(self.prior_feedback):
            direct = msg in incoming
            relayed = any("retained_"+str(i+1) in m["content"] for m in incoming)
            if direct or relayed:
                state = "direct" if direct else "summary"
                sources.append([i+1,state])
                row = self.attempts[i]
                if row["first_delivery"] is None:
                    row["first_delivery"] = self.elapsed
                    row["delivery_via"] = "compact" if compact else "ordinary"
                if not compact and row["ordinary_delivery"] is None:
                    row["ordinary_delivery"] = self.elapsed
                    row["ordinary_mode"] = state
        self.mark("request",call=self.calls,operator="compact" if compact else "agent_turn",
                  observed=sources)
        queue,generation = self.model_cost(compact)
        self.mark("queue",queue)
        self.mark("generate",generation)
        if compact:
            # No reply details are exported. The fixture summary is informed only by its input.
            text = " ".join("retained_"+str(i) for i,_ in sources) if self.options["keep"] else "none"
            proposals = []
        else:
            text = ""
            proposals = self.proposals()
        planned = [Box(id="p%d_%d"%(self.calls,i),function=Box(name=name,arguments="{}"))
                   for i, name in enumerate(proposals)]
        self.shaping = True
        try:
            shaped = self.part("shape",msg=Box(tool_calls=planned),visible_content=text,
                               raw_content=text,use_xml=False,tools=tools)
        finally:
            self.shaping = False
        calls = shaped["tool_calls"]
        response = shaped["assistant_message"]
        self.current = [t.id for t in calls]
        high = self.actor==(1,1) and self.options["compact"] and not compact
        return Box(tool_calls=calls, content=text,assistant_message=response,duration_s=queue+generation,
                   prompt_tokens=110 if high else 8,completion_tokens=None,reasoning_content=None,
                   finish_reason=None,raw_extra=None)

    def _run_tool(self, name, args):
        check(name=="edit" and args=={},115)
        parent=self.tree
        self.tree = "v"+str(self.regular_calls)
        self.tree_sources[self.tree]=parent
        self.mark("tool",self.tool_cost(),tree=self.tree,derived_from=parent)
        return "accepted",None

    def _run_episode_evaluation(self, req):
        # Only fixture charging and outcome. No project host code, model, executor or grader.
        trigger = self.labels[req.summary] if req.forced_fallback else "explicit"
        index = None if req.forced_fallback else self.current.index(req.tool_call_id)
        start = self.elapsed
        self.mark("handoff",trigger=trigger,submit_index=index,tree=self.tree,
                  entry=req.entry_command,edit_s=self.edit_elapsed_s,edit_wall_s=self.edit_wall_s,
                  session_s=self.session_elapsed_s)
        self.mark("prepare",1.)
        outcome=self.outcome()
        check(outcome in ("valid","invalid","timeout"),119)
        timeout = outcome=="timeout"
        self.mark("execute",4.,timed_out=timeout)
        drained=True
        if timeout:
            self.mark("cancel",.5)
            drained = self.options["drained"]
            self.mark("drain",.5,proven=drained)
            if drained is not True:
                self.stop_reason="unknown_drain"
                raise Stop
        self.mark("assess",1.)
        exec_ok = not timeout
        grade=Box(valid_submission=outcome=="valid", warmup_score=None, test_score=None,
                  report=None,warmup_feedback=None)
        review=Box(is_bug=timeout, metric=None, skipped=True,summary="",
                   turns_used=0,wall_duration_s=0, effective_duration_s=0)
        passed=self.part("verdict",exec_ok=exec_ok,grade=grade,analysis=review)["passed"]
        snapshot = Box(commit=self.tree,error=None)
        train = dict(exit_code=int(timeout),timed_out=timeout,duration_s=4)
        scope = self.part("receipt",req=req,snapshot=snapshot,eval_start=start,passed=passed,
                          train_log="",train_res=train,analysis=review,grade=grade)
        record=scope["ep_record"]
        self.mark("feedback_appended",submission=record["submission_id"],passed=record["passed"],
                  session_s=self.session_elapsed_s)
        self.prior_feedback.append(deepcopy(self.messages[-1]))
        self.attempts.append(dict(episode=self.actor[0],attempt=self.actor[1],
            submission=record["submission_id"],trigger=trigger,trigger_at=start,submit_index=index,
            edit_s=record["edit_duration_s"],edit_wall_s=record["edit_wall_s"],
            session_s=self.session_elapsed_s,tree=self.tree,git_parent=self.previous_tree,
            previous_submission=record["submission_id"]-1 if self.previous_tree else None,
            derived_from=self.tree_sources.get(self.tree),feedback_appended=self.elapsed,
            first_delivery=None,delivery_via=None,ordinary_delivery=None,ordinary_mode=None,
            passed=record["passed"],graded=bool(exec_ok and grade.valid_submission),
            timed_out=timeout,drained=drained))
        self.previous_tree=self.tree
        return record

    def collect(self):
        while True:
            try:
                self.control_loop()
                break
            except Pause:
                check(not self.did_restore,116)
                self.did_restore=True
                kept=deepcopy(self.checkpoints[-1])
                self.messages=[]
                self.mark("resume",self.options["restore"])
                self.part("restore",state=kept)
                check(self.messages==kept["messages"] and self.episode_id==kept["episode_id"]
                      and self.attempt_id==kept["attempt_id"],116)
            except Stop:
                break
        if not self.stop_reason:
            self.stop_reason = ("episode_limit" if self.episode_id>self.cfg.max_episodes
                                else "native_session_limit")
        for item in self.attempts:
            if "closed_at" not in item:
                item.update(closed_at=None,left=None,fresh_evaluation=False)
        self.mark("stop", reason=self.stop_reason)
        return dict(events=self.events,attempts=self.attempts,decisions=self.points,
                    end=self.stop_reason,paid_s=self.elapsed,session_s=self.session_elapsed_s,
                    remaining=self.options["deadline"]-self.elapsed,
                    calls=self.calls,ordinary=self.regular_calls,submissions=self.submission_id,
                    reached_windows=self.loops,restored=self.did_restore,
                    fresh=sum(x["fresh_evaluation"] for x in self.attempts),
                    input_proofs=self.inputs,trace_proof=digest(self.log),
                    checkpoint_proof=digest(self.checkpoints),receipt_proof=digest(self.receipts))


def replay(config, loaded):
    traces = []
    for enabled in (False, True):
        machine = Session(config, enabled, *loaded)
        traces.append(machine.collect())
        check(bool(machine.observation) == enabled,117)
    check(traces[0]==traces[1],118)
    return dict(traces[0],observation_equal=True)


def run(repo):
    loaded=suite(repo,session_loop=True)
    normal=replay(scenario(),loaded)
    a,b,c=normal["attempts"]
    check([(x["episode"],x["attempt"],x["passed"]) for x in (a,b,c)]
          ==[(1,1,False),(1,2,True),(2,1,True)],120)
    check([x["trigger"] for x in (a,b,c)]==["explicit","active_edit","explicit"],121)
    check(b["submit_index"] is None and a["delivery_via"]=="compact" and
          a["ordinary_mode"]=="summary" and b["ordinary_mode"]=="direct"
          and c["first_delivery"] is None and normal["restored"],122)
    return normal


if __name__=="__main__":
    try:
        check(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and __debug__,2)
        check(len(sys.argv) in (3,4) and sys.argv[1]=="--repo" and sys.argv[3:] in ([],["--report"]),2)
        os.environ["GIT_NO_LAZY_FETCH"]="1"
        report=run(Path(sys.argv[2]).resolve())
        if len(sys.argv)==4:
            print(json.dumps(report,sort_keys=True))
        else:
            print(json.dumps({k:report[k] for k in ("end","submissions","calls","session_s","paid_s","fresh","observation_equal")}))
    except Exception as error:
        print(json.dumps(dict(code=error.args[0] if error.args and type(error.args[0]) is int else 99)))
        raise SystemExit(1)

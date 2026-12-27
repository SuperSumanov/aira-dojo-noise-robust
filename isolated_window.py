"""Pinned method-level differential test. Only invented inputs and in-memory effects."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as Box
import json
import os
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from pinned_functions import suite, bind
from prefix_evidence import prefix, late_join

CASES = ("active", "wall", "turn", "active_wall", "wall_turn", "explicit_default",
         "overrun_submit", "invalid_continue", "malformed", "suffix_a", "suffix_b",
         "compact_a", "compact_b", "summary_a", "summary_b", "resume_a", "resume_b",
         "slow_suffix", "retry", "tail")
SUBMIT = "submit_and_evaluate"


def check(b, code):
    if not b:
        raise ValueError(code)


def digest(x):
    return sha256(json.dumps(x, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


class Halt(Exception):
    pass


class Parser:
    JSONDecodeError = json.JSONDecodeError
    dumps = staticmethod(json.dumps)

    def __init__(self, machine):
        self.m = machine

    def loads(self, data):
        if self.m.shaping:
            return json.loads(data)
        i = self.m.index
        self.m.index += 1
        try:
            result = json.loads(data)
        except json.JSONDecodeError:
            self.m.note("invalid", i)
            raise
        self.m.parsed.append(i)
        self.m.note("parsed", i)
        return result


def fixture(name):
    check(name in CASES, 72)
    spec = dict(active=20, wall=40, turns=5, generation=.75, queue=.25)
    tools = [("edit", "prefix")]
    if name in ("active", "active_wall", "overrun_submit"):
        spec["active"] = .5
    if name in ("wall", "wall_turn", "active_wall", "overrun_submit"):
        spec["wall"] = 1.5
    if name in ("turn", "wall_turn", "malformed"):
        spec["turns"] = 1
    if name in ("turn", "malformed"):
        tools = []
    elif name in ("explicit_default", "overrun_submit", "retry"):
        tools += [(SUBMIT, "default")]
    elif name == "invalid_continue":
        tools = [(SUBMIT, "bad"), ("edit", "prefix"), (SUBMIT, "default"), ("edit", "a")]
    elif name.startswith(("suffix_", "compact_", "summary_", "resume_")) or name == "slow_suffix":
        tools += [(SUBMIT, "default"), ("edit", "b" if name.endswith("_b") else "a")]
        if name == "slow_suffix":
            spec["queue"] = 3.25
    return spec, tools


class Window:
    """Adapters for the host services. No command runner or real filesystem executor."""
    def __init__(self, case, observe, labels, code):
        self.case, self.observe, self.labels = case, observe, labels
        self.cost, self.events, self.steps = 0, [], []
        self.instrument_elapsed = 0
        self.spec, self.tools = fixture(case)
        self.clock = Box(monotonic=lambda: self.elapsed)
        self.elapsed = 0.
        self.tree = "initial"
        self.episode_id, self.attempt_id, self.submission_id = 1, 1, 0
        self.edit_elapsed_s = self.edit_wall_s = self.session_elapsed_s = 0.
        self.last_snapshot_tag = self.best_episode = None
        self.episodes = []
        self.hardware_info = "fixture"
        self.segment_id = self.turn_id = self.compactions = self.last_prompt_tokens = 0
        self.system_prompt, self.initial_task_prompt = "system", "task"
        self.messages = [dict(role="system", content="system"), dict(role="user", content="task")]
        self.agent_tools = ("edit", SUBMIT)
        self.cfg = Box(cold_start_edit_timeout_s=self.spec["active"], episode_edit_timeout_s=20,
                       edit_wall_timeout_s=self.spec["wall"], max_turns_per_episode=self.spec["turns"],
                       default_entry_command="default", default_entry_file="entry",
                       default_submission_path="artifact", turn_max_tokens=256, compact_max_tokens=2048,
                       compact_trigger_tokens=100, compact_context_limit_tokens=8192,
                       max_tool_output_chars=32, preserve_thinking=False)
        self.log, self.checkpoints, self.receipts, self.prod, self.inputs = [], [], [], [], []
        self.join_keys = []
        self.trace, self.agent_llm = self, self
        self.shaping = False
        self.parsed, self.executed = [], []
        self.index = self.id_count = 0
        self.handoff = self.decision = self.next_input = self.compact_input = None
        self.part = bind(self, code, Parser(self))

    def note(self, kind, value):
        if self.observe:
            start = time.perf_counter_ns()
            t = time.thread_time_ns()
            self.events.append((kind, digest(value)))
            self.cost += time.thread_time_ns()-t
            self.instrument_elapsed += time.perf_counter_ns()-start

    def fresh_id(self):
        self.id_count += 1
        return Box(hex="%012d" % self.id_count)

    def _status_footer(self):
        return ""

    def save_state(self, state):
        self.checkpoints.append(deepcopy(state))
        self.steps.append("checkpoint")
        self.note("checkpoint", state)

    def append_llm_call(self, row):
        self.join_keys.append(dict(run="trial", attempt=self.attempt_id, call="c"+str(self.turn_id)))
        self.log.append(deepcopy(row))
        self.steps.append("trace")
        self.note("log", row)

    def append_episode(self, row):
        self.receipts.append(deepcopy(row))
        self.steps.append("receipt")
        self.note("receipt", row)

    def _run_tool(self, name, args):
        check(name == "edit" and args == {"v": "prefix"}, 73)
        self.executed.append(self.index-1)
        self.elapsed += .5
        self.tree = "edited"
        self.steps.append("synthetic_edit")
        self.note("effect", self.tree)
        return "ok", None

    def chat(self, *, messages, max_tokens, tools=None, **kwargs):
        incoming = deepcopy(messages)
        is_compact = tools is None
        self.inputs.append(digest([incoming, max_tokens, tools, kwargs]))
        self.steps.append("compact_input" if is_compact else "request")
        self.note("input", incoming)
        if self.prod and not is_compact:
            if self.handoff:
                self.next_input = incoming
            raise Halt
        if is_compact:
            self.compact_input = incoming
            self.elapsed += 1
            text = "neutral"
            if self.case.startswith("summary_"):
                # Scripted indirect retention. Derive the alias from actual compact input.
                alias = json.loads(next(m for m in incoming if m["role"] == "assistant")
                                   ["tool_calls"][-1]["function"]["arguments"])["v"]
                text = "summary-" + alias
            assistant = dict(role="assistant", content=text)
            calls = []
            duration = 1
        else:
            duration = self.spec["generation"] + self.spec["queue"]
            self.elapsed += duration
            tc = []
            for i, (op, value) in enumerate(self.tools):
                arg = "{" if value == "bad" else "{}" if value == "default" else json.dumps({"v": value})
                tc.append(Box(id="t"+str(i), function=Box(name=op, arguments=arg)))
            malformed = self.case == "malformed"
            text = "<tool_call>broken</tool_call>" if malformed else ""
            self.shaping = True
            try:
                shaped = self.part("shape", msg=Box(tool_calls=tc), visible_content=text,
                                   raw_content=text, use_xml=malformed, tools=tools)
            finally:
                self.shaping = False
            assistant, calls = shaped["assistant_message"], shaped["tool_calls"]
        # The producer commits even a response with zero decoded proposals, before trace/export.
        src = dict(run="trial", episode=self.episode_id, attempt=self.attempt_id,
                   call="c"+str(self.turn_id), turn=self.turn_id, segment=self.segment_id,
                   kind="compact" if is_compact else "agent_turn", output=digest(assistant),
                   input=digest(incoming), positions=list(range(len(calls))))
        self.prod.append((src, digest(src)))
        self.note("generated", src)
        self.steps.append("generated")
        high = self.case.startswith(("compact_", "summary_")) and not is_compact
        return Box(tool_calls=calls, content=text, assistant_message=assistant, duration_s=duration,
                   prompt_tokens=110 if high else 8, completion_tokens=None, reasoning_content=None,
                   finish_reason="synthetic", raw_extra=None)

    def submit_position(self, req):
        return int(req.tool_call_id[1:])

    def evaluate_fixture(self, req):
        # No train or grade call. Attach a synthetic outcome after the real method returned.
        start = self.elapsed
        reasons = self.labels
        label = reasons[req.summary] if req.forced_fallback else "explicit"
        self.decision = dict(run="trial", episode=self.episode_id, attempt=self.attempt_id,
                             decision_id="d1", at=start, current_tree=self.tree,
                             entry=req.entry_command, environment="fixture", deadline=100)
        self.early = prefix(None, self.decision)
        self.handoff = dict(tree=self.tree, entry=req.entry_command, environment="fixture",
                            active=self.edit_elapsed_s, wall=self.edit_wall_s,
                            submitted_by="host" if req.forced_fallback else "agent",
                            submit_index=None if req.forced_fallback else self.submit_position(req),
                            trigger=label)
        self.steps.append("handoff")
        self.note("decision", self.decision)
        self.elapsed += 2
        passed = self.case != "retry"
        self.steps.append("synthetic_outcome")
        self.note("outcome", passed)
        grade = Box(valid_submission=passed, warmup_score=None, test_score=None,
                    report=None, warmup_feedback=None)
        review = Box(is_bug=False, metric=None, skipped=True, turns_used=0, wall_duration_s=0,
                     effective_duration_s=0, summary="")
        received = self.part("receipt", req=req, snapshot=Box(commit=self.tree, error=None),
                     eval_start=start, passed=passed, train_log="", grade=grade, analysis=review,
                     train_res=dict(exit_code=0, timed_out=False, duration_s=2))
        check(self.submission_id == 1 and self.messages[-1]["role"] in ("tool", "user"), 74)
        self.delivery_role = self.messages[-1]["role"]
        self.late = late_join(self.early, dict(run="trial", episode=self.episode_id,
            attempt=self.attempt_id, decision_id="d1", submitted_at=self.elapsed,
            submission_id=self.submission_id))
        check(self.late["prefix"] == self.early and self.late["consumed"] is None, 79)
        self.steps.append("feedback")
        self.part("advance", ep_record=received["ep_record"])
        if self.case.startswith("resume_"):
            state = deepcopy(self.checkpoints[-1])
            self.messages = []
            self.part("restore", state=state)
            self.steps.append("restore")

    def run(self):
        try:
            req = self._run_edit_window()
            self.evaluate_fixture(req)
            self._run_edit_window()
            raise ValueError(75)
        except Halt:
            pass
        check((self.handoff is None) == (self.case == "tail"), 76)
        check(len(self.prod) == len(self.log) and len(self.prod) > 0, 77)
        anchor = tuple(seal for _, seal in self.prod)
        data = []
        for (src, seal), row, join in zip(self.prod, self.log, self.join_keys):
            projected = dict(join, output=digest(row["assistant_message"]), input=digest(row["messages"]),
                             kind=row["call_type"],
                             turn=row["turn_id"], segment=row["segment_id"], episode=row["episode_id"],
                             positions=list(range(len(row["assistant_message"].get("tool_calls", [])))))
            check(seal == digest(projected), 78)
            data.append(dict(projected, seal=seal, attempt_from="fixture_boundary",
                             trainable=row["trainable"], consumed=None))
        check(len(data)==len(anchor), 78)
        h = self.handoff or {}
        index = h.get("submit_index")
        first = self.prod[0][0]
        skipped = [] if index is None else [n for n in first["positions"] if n > index]
        def included(messages):
            if messages is None or not skipped:
                return None
            return any(digest(m) == first["output"] for m in messages)
        detail = dict(case=self.case, run="trial", episode=1, attempt=1, call=first["call"],
            input_digest=self.inputs[0], output_digest=first["output"],
            generated=first["positions"], proposals=[t[0] for t in self.tools],
            valid_json_fixture=[t[1]!="bad" for t in self.tools],
            invalid=[i for i,x in enumerate(self.tools) if x[1]=="bad" and i<self.index],
            generated_reply=True, whole_parse_failure=self.case=="malformed",
            parsed=self.parsed, executed=self.executed, submit_index=index,
            skipped_after_submit=skipped, host_default=None if not h else h["submitted_by"]=="host",
            submitted_by=h.get("submitted_by"), trigger=h.get("trigger"), decision=self.decision,
            tree=h.get("tree"), entry=h.get("entry"), environment=h.get("environment"),
            edit_s=h.get("active"), wall_s=h.get("wall"), generation_s=self.spec["generation"],
            queue_s=self.spec["queue"], fake_cost=self.elapsed, elapsed_at_stop=self.elapsed,
            checkpoint_count=len(self.checkpoints), feedback_count=len(self.receipts),
            delivery_event=getattr(self,"delivery_role",None),
            available_to_next_request=included(self.next_input),
            available_to_compact=included(self.compact_input),
            next_digest=self.inputs[-1] if self.next_input else None,
            next_attempt=[self.episode_id,self.attempt_id] if self.next_input else None,
            context_kind=("unknown" if self.next_input is None else
                          "summary" if self.case.startswith("summary_") else
                          "dropped" if self.compactions else "direct" if skipped else "not_applicable"),
            recovered="restore" in self.steps, inventory=data, production_anchor=digest(anchor),
            prefix=getattr(self,"early",None), late_join=getattr(self,"late",None),
            consumed=None, token_ranges=None, exported_positions=None, checkpoint_consumption=None,
            pool=None, batch=None, stages=self.steps, real_tools=0,
            outcome_count=len(self.receipts), tool_count=len(self.executed),
            decoded_replies=len(self.prod), model_calls=0, boundary_requests=len(self.inputs))
        return detail, digest([self.inputs, self.checkpoints, self.log, self.receipts, self.steps,
                               self.messages, self.decision, self.handoff, self.spec, self.elapsed])


def audit_inventory(anchor, rows, pieces, receipt=None):
    """Check proposal positions only. Token lineage is unavailable in this fixture."""
    seals = []
    seen = set()
    for row in rows:
        identity = (row["run"], row["call"])
        check(identity not in seen, 80)
        seen.add(identity)
        core = {k: row[k] for k in ("run", "call", "episode", "attempt", "turn",
                                     "segment", "positions", "input", "output", "kind")}
        check(digest(core) == row["seal"], 80)
        seals.append(row["seal"])
    check(digest(seals) == anchor, 81)
    # Empty calls must still carry a header in the independent projection.
    check(len(rows) == len(pieces) and all(
        r["seal"] == p["seal"] and digest(r["positions"]) == digest(p["positions"])
        for r, p in zip(rows, pieces)), 82)
    if receipt is not None:
        check(receipt.get("inventory") == anchor, 83)
    return None


def controls(data):
    by = {r["case"]: r for r in data}
    check(len(by)==len(CASES), 84)
    for name, label in (("active","active_edit"), ("wall","wall"), ("turn","turn_limit"),
                        ("active_wall","active_edit"), ("wall_turn","wall"),
                        ("malformed","turn_limit")):
        r=by[name]
        check(r["trigger"]==label and r["host_default"] and r["submit_index"] is None
              and r["delivery_event"]=="user", 85)
    check(by["explicit_default"]["entry"]==by["wall"]["entry"]=="default"
          and not by["explicit_default"]["host_default"], 86)
    check(by["overrun_submit"]["trigger"]=="explicit" and by["overrun_submit"]["edit_s"]>=.5
          and by["overrun_submit"]["wall_s"]>=1.5, 86)
    bad=by["invalid_continue"]
    check(bad["invalid"]==[0] and bad["parsed"]==[1,2] and bad["executed"]==[1]
          and bad["skipped_after_submit"]==[3], 87)
    check(not by["malformed"]["generated"] and not by["malformed"]["parsed"]
          and by["malformed"]["inventory"][0]["kind"]=="agent_turn", 88)
    for group in ("suffix", "compact", "summary", "resume"):
        a,b=[by[group+"_"+k] for k in ("a","b")]
        for key in ("input_digest","tree","entry","environment","edit_s","wall_s","queue_s",
                    "generation_s","feedback_count","checkpoint_count","fake_cost","decision","prefix",
                    "trigger","submit_index","parsed","executed","skipped_after_submit","stages"):
            check(a[key]==b[key], 89)
        check(a["generated"]==[0,1,2] and a["parsed"]==[0,1] and a["executed"]==[0]
              and a["skipped_after_submit"]==[2] and a["submit_index"]==1, 89)
        check(a["output_digest"]!=b["output_digest"]
              and (a["next_digest"]==b["next_digest"]) == (group=="compact"), 89)
        check(a["available_to_next_request"] == (group in ("suffix","resume")), 89)
        if group in ("compact","summary"):
            check(a["available_to_compact"] is True,89)
        check(a["recovered"]==(group=="resume"), 89)
    check(by["retry"]["next_attempt"]==[1,2] and by["suffix_a"]["next_attempt"]==[2,1], 90)
    check(by["tail"]["decision"] is None and by["tail"]["feedback_count"]==0
          and by["tail"]["next_digest"] is None, 90)
    check(by["slow_suffix"]["output_digest"]==by["suffix_a"]["output_digest"]
          and by["slow_suffix"]["fake_cost"]>by["suffix_a"]["fake_cost"]
          and by["slow_suffix"]["edit_s"]==by["suffix_a"]["edit_s"], 90)
    for r in data:
        rows = r["inventory"]
        anchor = r["production_anchor"]
        blocks = [dict(seal=x["seal"],positions=x["positions"]) for x in rows]
        check(audit_inventory(anchor,rows,blocks) is None, 91)
        check(audit_inventory(anchor,rows,blocks,dict(inventory=anchor)) is None, 91)
        try:
            audit_inventory(anchor,rows[:-1],blocks[:-1])
        except ValueError as exc:
            check(exc.args==(81,), 91)
        else:
            raise ValueError(91)
        if r["decision"]:
            check(r["prefix"]["status"]=="unknown" and r["late_join"]["submission_id"]==1
                  and r["late_join"]["consumed"] is None, 91)


def main(repo):
    labels, code = suite(repo)
    data = []
    for i, name in enumerate(CASES):
        pair = {}
        budgets = {}
        elapsed = {}
        for flag in (bool(i%2), not bool(i%2)):
            machine=Window(name,flag,labels,code)
            clock=time.perf_counter_ns()
            begin=time.thread_time_ns()
            pair[flag]=machine.run()
            budgets["on" if flag else "off"]=time.thread_time_ns()-begin
            elapsed["on" if flag else "off"]=time.perf_counter_ns()-clock
            if flag:
                budgets["observation"]=machine.cost
                budgets["events"]=len(machine.events)
                elapsed["observation"]=machine.instrument_elapsed
        check(pair[False]==pair[True], 92)
        row,fingerprint=pair[True]
        data.append(dict(row, identical=True, semantic_digest=fingerprint, cpu_ns=budgets,
                         elapsed_ns=elapsed))
    controls(data)
    return data


if __name__=="__main__":
    try:
        check(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and __debug__, 2)
        args=sys.argv[1:]
        check(len(args) in (2,3,4) and args[0]=="--repo" and
              args[2:] in ([],["--report"],["--wire"],["--wire","--report"]), 2)
        os.environ["GIT_NO_LAZY_FETCH"]="1"
        if "--wire" in args[2:]:
            from wire_check import run_wire
            report=run_wire(Path(args[1]).resolve(),sys.modules[__name__],"--report" in args[2:])
        else:
            rows=main(Path(args[1]).resolve())
            report=dict(code=0, pairs=len(rows), observed=sum(x["identical"] for x in rows))
            if args[2:]:
                report["cases"]=rows
    except Exception as exc:
        report=dict(code=exc.args[0] if exc.args and type(exc.args[0]) is int else 99)
    print(json.dumps(report,sort_keys=True))
    raise SystemExit(int(bool(report["code"])))

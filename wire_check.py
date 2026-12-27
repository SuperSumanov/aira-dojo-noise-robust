"""One bounded XML-to-client experiment. Inputs and transport dependencies are synthetic."""
from copy import deepcopy
from types import SimpleNamespace as Box
import json

from pinned_functions import suite


def block(name, **arguments):
    obj = {"name": name, "arguments": arguments}
    return "<tool_call>" + json.dumps(obj, separators=(",", ":")) + "</tool_call>"


def scripts():
    prefix = block("write_file", path="toy", content="V") + block("submit_and_evaluate", summary="toy")
    a = prefix + block("read_file", path="A")
    b = prefix + block("read_file", path="B")
    entries = dict(end=prefix, text=prefix+" A note for the next edit.", tool_a=a, tool_b=b,
                   late=prefix+"</think>"+block("write_file", path="toy", content="B"), id_only=a)
    for group in ("drop", "summary", "restore"):
        entries[group+"_a"], entries[group+"_b"] = a, b
    return entries


def without_ids(messages):
    rows = deepcopy(messages)
    for m in rows:
        m.pop("tool_call_id", None)
        for item in m.get("tool_calls", []):
            item.pop("id", None)
    return rows


def tool_schema():
    return [dict(type="function", function=dict(
        name=name, parameters=dict(type="object",
            properties={key: dict(type="string") for key in keys}, required=list(keys))))
        for name, keys in (("write_file", ("path", "content")),
                           ("submit_and_evaluate", ("summary",)), ("read_file", ("path",)))]


def run_wire(repo, base, report=False):
    labels, code = suite(repo, wire=True)
    samples = scripts()
    check = base.check
    check(len(samples["tool_a"]) == len(samples["tool_b"])
          and sum(a != b for a, b in zip(samples["tool_a"], samples["tool_b"])) == 1, 110)

    class XMLWindow(base.Window):
        def __init__(self, case, observe):
            super().__init__("resume_a" if case.startswith("restore_") else "turn", observe, labels, code)
            self.variant = case
            self.cfg.tool_mode = "qwen_xml"
            self.cfg.preserve_thinking = True
            self.cfg.model = "fixture"
            self.cfg.temperature, self.cfg.top_p = 0, 1
            self.cfg.reasoning_effort, self.cfg.extra_body = "medium", {}
            self.cfg.max_turns_per_episode = 1
            self.cfg.default_entry_command = "E"
            self.agent_tools = tool_schema()
            self.frames = {}
            self.tree = "base"
            self.summary_alias = None
            if case == "id_only":
                self.id_count = 500

        def _run_tool(self, name, args):
            check(name == "write_file" and args["path"] == "toy" and args["content"] in ("V", "B"), 111)
            self.executed.append(self.index-1)
            self.tree = args["content"]
            self.elapsed += .5
            self.steps.append("in_memory_edit")
            self.note("effect", self.tree)
            return "ok", None

        def submit_position(self, req):
            identifiers = [item["id"] for item in self.log[0]["assistant_message"]["tool_calls"]]
            check(len(set(identifiers)) == len(identifiers) and req.tool_call_id in identifiers, 112)
            return identifiers.index(req.tool_call_id)

        def chat(self, *, messages, max_tokens, tools=None, tool_choice=None):
            compact = tools is None
            stage = "compact" if compact else "next" if self.prod else "initial"
            check(stage not in self.frames, 113)
            before = deepcopy(messages)
            self.shaping = True
            try:
                request = self.part("request", messages=messages, tools=tools, tool_choice=tool_choice,
                                    temperature=None, timeout_s=None, max_tokens=max_tokens)
                body = request["kwargs"]
                check(request["use_xml"] and body["messages"] == request["wire_messages"]
                      and "tools" not in body and messages == before, 114)
                self.frames[stage] = (before, deepcopy(body))
                self.inputs.append(base.digest(body))
                self.steps.append(stage+"_request")
                self.note("client_messages", body["messages"])
                if stage == "next":
                    self.next_input = before
                    raise base.Halt
                if compact:
                    self.compact_input = before
                    text = "fixed summary"
                    if self.variant.startswith("summary_"):
                        # The scripted compactor reads only the XML actually present in its own request.
                        matches = [alias for alias in ("A", "B") if any(
                            m["role"] == "assistant" and block("read_file", path=alias) in m["content"]
                            for m in body["messages"])]
                        check(len(matches) == 1, 115)
                        self.summary_alias = "retained-"+matches[0]
                        text = self.summary_alias
                else:
                    text = samples[self.variant]
                msg = Box(content=text, tool_calls=[], model_extra=None)
                shaped = self.part("shape", msg=msg, use_xml=request["use_xml"], tools=tools)
            finally:
                self.shaping = False
            assistant, calls = shaped["assistant_message"], shaped["tool_calls"]
            check(assistant["content"] == text, 116)
            if not compact:
                self.tools = [(tc.name, "valid") for tc in calls]
                self.decoded = [tc.name for tc in calls]
            self.elapsed += 1
            src = dict(run="trial", episode=self.episode_id, attempt=self.attempt_id,
                       call="c"+str(self.turn_id), turn=self.turn_id, segment=self.segment_id,
                       kind="compact" if compact else "agent_turn", output=base.digest(assistant),
                       input=base.digest(before), positions=list(range(len(calls))))
            self.prod.append((src, base.digest(src)))
            self.steps.append("generated")
            self.note("generated", src)
            large = self.variant.startswith(("drop_", "summary_")) and not compact
            return Box(tool_calls=calls, content=shaped["visible_content"], assistant_message=assistant,
                       duration_s=1, prompt_tokens=110 if large else 8, completion_tokens=None,
                       reasoning_content=shaped["reasoning_content"], finish_reason=None, raw_extra=None)

        def trial(self):
            item, semantic = self.run()
            first = self.log[0]["assistant_message"]
            before, body = self.frames["next"]
            wire = body["messages"]
            check(self.receipts and len(self.receipts) == 1 and self.next_input == before, 117)
            check(self.handoff["submitted_by"] == ("host" if self.variant == "late" else "agent"), 118)
            prior = self.checkpoints[-1]["messages"]
            # Find the actual feedback before any replacement of the message list.
            feedback = next(s["messages"][-1] for s in self.checkpoints
                            if s["submission_id"] == 1 and s["segment_id"] == 0)
            check(feedback["role"] == self.delivery_role, 119)
            internal_full = first in before
            wire_full = first in wire
            wire_text = sum(m["role"] == "assistant" and m["content"] == first["content"] for m in wire)
            summarized = self.summary_alias is not None and any(
                self.summary_alias in m["content"] for m in wire)
            compacted = "compact" in self.frames
            check(wire_text == int(not compacted) and internal_full == (not compacted)
                  and not wire_full and prior == before, 120)
            for stage, (direct, payload) in self.frames.items():
                check(not any("tool_call_id" in x or "tool_calls" in x for x in payload["messages"]), 121)
                if stage == "compact":
                    check(first in direct and any(x["content"] == first["content"]
                          for x in payload["messages"] if x["role"] == "assistant"), 122)
            if not compacted:
                check(sum(m["content"].count("<tool_call>") for m in wire if m["role"] == "assistant")
                      == first["content"].count("<tool_call>"), 123)
                check(any(feedback["content"] in m["content"] for m in wire), 124)
            record = dict(case=self.variant, chars=len(samples[self.variant]), decoded=len(self.decoded),
                parsed=item["parsed"], executed=item["executed"], skipped=item["skipped_after_submit"],
                submit_index=item["submit_index"], trigger=item["trigger"],
                fake_elapsed=self.elapsed, active=item["edit_s"], wall=item["wall_s"],
                feedback_count=len(self.receipts), tool_count=len(self.executed),
                ordinary_requests=2, compact_requests=int(compacted), restored=item["recovered"],
                internal_messages=len(before), client_messages=len(wire),
                assistant_object_internal=internal_full, assistant_object_wire=wire_full,
                assistant_text_wire=bool(wire_text), summary_alias_wire=summarized,
                feedback_tool_id="tool_call_id" in feedback,
                tool_wrappers=sum(m["content"].count("<tool_response>") for m in wire if m["role"]=="user"),
                next_visibility="summary" if summarized else "direct" if wire_text else "dropped",
                stop_reason=None, eos=None, backend_template=None, final_tokens=None,
                truncated=None, used=None, exported=None, direct_weight=None, consumed=None)
            check(record["executed"] == [0] and record["feedback_count"] == 1, 125)
            if self.variant == "late":
                check(self.tree=="B" and record["submit_index"] is None
                      and record["trigger"]=="turn_limit" and record["decoded"]==1, 126)
            else:
                check(self.tree=="V" and record["submit_index"]==1 and record["parsed"]==[0,1]
                      and record["skipped"]==([] if self.variant in ("end","text") else [2]), 127)
            private = dict(script=samples[self.variant], assistant=first, trace=self.log,
                           handoff=self.handoff, frames=self.frames, feedback=feedback,
                           steps=self.steps, semantic=semantic)
            return record, private

    cases = []
    retained = {}
    for name in samples:
        off = XMLWindow(name, False).trial()
        on = XMLWindow(name, True).trial()
        check(off == on, 128)
        cases.append(dict(off[0], observation_equal=True))
        retained[name] = off[1]
    records = {row["case"]:row for row in cases}

    def compare(a,b):
        x,y=retained[a],retained[b]
        xi,xbody=x["frames"]["next"]
        yi,ybody=y["frames"]["next"]
        xwire,ywire=xbody["messages"],ybody["messages"]
        equal_clocks=all(records[a][k]==records[b][k] for k in ("active","wall","fake_elapsed"))
        identical_header = lambda data: {k:v for k,v in data.items() if k!="messages"}
        logical = lambda data: [m for m in data if m["role"]=="system"]
        same_entry = x["handoff"]["entry"] == y["handoff"]["entry"]
        same_tree = x["handoff"]["tree"] == y["handoff"]["tree"]
        check(x["frames"]["initial"]==y["frames"]["initial"] and
              identical_header(xbody)==identical_header(ybody) and logical(xwire)==logical(ywire),129)
        phases = [("raw_answer", x["script"]==y["script"]),
                  ("assistant_object", x["assistant"]==y["assistant"]),
                  ("handoff", x["handoff"]==y["handoff"]),
                  ("feedback", x["feedback"]==y["feedback"]),
                  ("compact_input", x["frames"].get("compact")==y["frames"].get("compact")),
                  ("ordinary_input", xi==yi), ("wire_messages", xwire==ywire)]
        compact_equal = None
        if "compact" in x["frames"] and "compact" in y["frames"]:
            compact_equal = x["frames"]["compact"][1]["messages"]==y["frames"]["compact"][1]["messages"]
        result=dict(reference=a, variant=b, first_difference=next((k for k,v in phases if not v),None),
            same_handoff=x["handoff"]==y["handoff"], same_tree=same_tree, same_entry=same_entry,
            same_cost=equal_clocks, initial_equal=True, request_controls_equal=True,
            same_feedback_content=x["feedback"]["content"]==y["feedback"]["content"],
            same_feedback_id=x["feedback"].get("tool_call_id")==y["feedback"].get("tool_call_id"),
            internal_equal=xi==yi, internal_without_ids_equal=without_ids(xi)==without_ids(yi),
            wire_equal=xwire==ywire, compact_wire_equal=compact_equal,
            wire_changed_messages=sum(left!=right for left,right in zip(xwire,ywire))+abs(len(xwire)-len(ywire)),
            observation_equal=True)
        check(equal_clocks and same_entry,130)
        if b=="id_only":
            check(not result["internal_equal"] and result["internal_without_ids_equal"]
                  and result["wire_equal"] and not result["same_feedback_id"],131)
        elif b=="late":
            check(not same_tree and not result["same_handoff"],132)
        else:
            check(result["same_feedback_content"] and result["same_feedback_id"]
                  and result["same_handoff"] and result["wire_equal"]==(a=="drop_a"),133)
        return result

    matrix = [("end","text"),("end","tool_a"),("text","tool_a"),("tool_a","tool_b"),
              ("tool_a","id_only"),("end","late"),("drop_a","drop_b"),
              ("summary_a","summary_b"),("restore_a","restore_b")]
    pairs=[compare(a,b) for a,b in matrix]
    out=dict(code=0, count=len(cases), paired=len(pairs), matched=sum(r["observation_equal"] for r in cases))
    if report:
        out.update(cases=cases,pairs=pairs)
    return out

"""CPU-only projections. The fixtures contain identifiers, counts and categorical flags only."""
import math
import re


def sample(enriched=False):
    calls, submissions, links = [], [], []
    order = turn_counter = 0
    for n, ep, attempt, ok, default, failed in (
        (1, 1, 1, False, False, True), (2, 1, 2, False, True, False),
        (3, 1, 3, True, False, False), (4, 2, 1, True, False, False),
        (5, 3, 1, False, True, True), (6, 3, 2, None, False, False)
    ):
        kinds = ["agent_turn"]
        if n == 2:
            kinds += ["compact"]
        if n in (2, 3, 4):
            kinds += ["analysis"]
        for kind in kinds:
            order += 1
            segment = int(n >= 3 or (n == 2 and kind == "analysis"))
            turn_counter += int(kind != "analysis")
            turn = 1 if kind == "analysis" else turn_counter
            row = dict(timestamp=100+order, episode_id=ep, segment_id=segment,
                       turn_id=turn, call_type=kind, trainable=kind != "analysis",
                       duration_s=0.25, completion_tokens=12)
            if kind == "analysis":
                row["attempt_id"] = attempt
            calls.append(row)
            links.append(dict(run="demo", event="c"+str(order), order=order,
                              episode_id=ep, segment_id=segment, turn_id=turn, call_type=kind,
                              attempt_id=attempt, snapshot="ctx"+str(order)))
        if ok is None:
            break
        order += 1
        submissions.append(dict(timestamp=100+order, episode_id=ep, attempt_id=attempt,
            submission_id=n, git_commit="v"+str(n), forced_fallback=default,
            train_exit_code=int(failed), train_timed_out=n == 5, valid_submission=ok,
            is_bug=failed, passed=ok, edit_duration_s=2.0, edit_wall_s=3.0,
            train_duration_s=4.0, analysis_wall_s=0. if failed else .5))
        links.append(dict(run="demo", event="s"+str(n), order=order, submission_id=n,
                          git_parent="v"+str(n-1), derived_from="v0" if n == 3 else "v"+str(n-1)))
    state = dict(episode_id=1, attempt_id=3, submission_id=2, segment_id=1, turn_id=3,
                 compactions=1, edit_elapsed_s=0., edit_wall_s=0., session_elapsed_s=20.)
    return dict(calls=calls, submissions=submissions, state=state,
                sidecar=links if enriched else None)


VERSION = "projection-1.3"
CALL = set("timestamp episode_id segment_id turn_id call_type trainable duration_s completion_tokens".split())
SUB = set(("timestamp episode_id attempt_id submission_id git_commit forced_fallback "
           "train_exit_code train_timed_out valid_submission is_bug passed edit_duration_s "
           "edit_wall_s train_duration_s analysis_wall_s").split())
STATE = set(("episode_id attempt_id submission_id segment_id turn_id compactions "
             "edit_elapsed_s edit_wall_s session_elapsed_s").split())
ACTION = {"agent_turn", "compact", "analysis"}
META = {"run", "event", "order"}
MATCH = {"episode_id", "segment_id", "turn_id", "call_type"}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def symbol(value):
    return type(value) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value)


def validate(row, fields):
    require(type(row) is dict and set(row) == fields, "non-projected or missing fields")
    for name, value in row.items():
        if name in {"episode_id", "attempt_id", "order"}:
            require(type(value) is int and value > 0, "bad counter")
        elif name in {"submission_id", "segment_id", "turn_id", "compactions", "completion_tokens"}:
            require(type(value) is int and value >= 0, "bad count")
        elif name.endswith("_s") or name == "timestamp":
            require(type(value) in (float, int) and math.isfinite(value) and value >= 0, "bad time")
        elif name == "train_exit_code":
            require(type(value) is int, "bad exit")
        elif name in {"passed", "trainable", "is_bug", "valid_submission",
                      "train_timed_out", "forced_fallback"}:
            require(type(value) is bool, "flag required")
        elif name == "call_type":
            require(type(value) is str and value in ACTION, "call type")
        else:
            require(symbol(value) or (value is None and name in
                    {"git_commit", "git_parent", "derived_from"}), "categorical identifier required")


def call_key(row):
    # Analysis turns are local to the analysis invocation. Do not match them by turn alone.
    return (row["episode_id"], row["segment_id"], row["turn_id"], row["call_type"],
            row.get("attempt_id") if row["call_type"] == "analysis" else None)


def project(*, calls, submissions, state, sidecar=None):
    """One complete synthetic run, with a checkpoint possibly predating the last attempt."""
    validate(state, STATE)
    sublinks, calllinks, seen, orders, runs = {}, {}, set(), set(), set()
    for row in sidecar or ():
        sub = "submission_id" in row
        validate(row, META | ({"submission_id", "git_parent", "derived_from"} if sub else
                              MATCH | {"attempt_id", "snapshot"}))
        require(row["event"] not in seen and row["order"] not in orders, "duplicate supplement")
        seen.add(row["event"])
        orders.add(row["order"])
        runs.add(row["run"])
        lookup = sublinks if sub else calllinks
        k = row["submission_id"] if sub else call_key(row)
        require(k not in lookup, "ambiguous supplement")
        lookup[k] = row
    require(len(runs) <= 1, "multiple runs")
    if sidecar is not None:
        require(len(sublinks) == len(submissions), "incomplete submission boundaries")
    indexed, subrows, after = {}, [], {0: (1, 1)}
    last = 0
    for sid, row in enumerate(submissions, 1):
        validate(row, SUB)
        ep, at = after[sid - 1]
        require((row["submission_id"], row["episode_id"], row["attempt_id"]) == (sid, ep, at),
                "submission counter conflict")
        passed = (row["train_exit_code"] == 0 and not row["train_timed_out"] and
                  row["valid_submission"] and not row["is_bug"])
        require(row["passed"] is passed, "contradictory verdict")
        link = sublinks.get(sid, {})
        if sidecar is not None:
            require(link.get("order", 0) > last, "submission ordering")
            last = link["order"]
        indexed[ep, at] = sid
        after[sid] = (ep+1, 1) if passed else (ep, at+1)
        subrows.append(dict(row, event=link.get("event"), order=link.get("order"),
                            git_parent=link.get("git_parent"),
                            derived_from=link.get("derived_from"),
                            submit_action_tokens=0 if row["forced_fallback"] else None,
                            scorable=None, selected=None))
    require(after.get(state["submission_id"]) == (state["episode_id"], state["attempt_id"]),
            "checkpoint is not a post-attempt boundary")
    result, used = [], set()
    for row in calls:
        validate(row, CALL | ({"attempt_id"} if row["call_type"] == "analysis" else set()))
        require(row["trainable"] is (row["call_type"] != "analysis"), "training conflict")
        k = call_key(row)
        require(k not in used, "ambiguous native identity")
        used.add(k)
        evidence = calllinks.get(k)
        at = row.get("attempt_id")
        ep = row["episode_id"]
        if evidence:
            at = evidence["attempt_id"]
            preceding = sum(s["order"] < evidence["order"] for s in sublinks.values())
            require(after[preceding] == (ep, at), "premature or stale action")
        sid = indexed.get((ep, at))
        if sid is not None and row["call_type"] == "analysis":
            source = submissions[sid - 1]
            require(not source["train_timed_out"] and source["train_exit_code"] == 0,
                    "analysis skipped after execution failure")
        if at is not None and sid is None:
            require(after[len(submissions)] == (ep, at), "unreachable attempt")
        reason = ("no_attempt_key" if at is None else "no_submission_yet" if sid is None else None)
        result.append(dict(row, attempt_id=at, submission_id=sid, reason=reason,
                           event=evidence["event"] if evidence else None,
                           order=evidence["order"] if evidence else None,
                           snapshot=evidence["snapshot"] if evidence else None,
                           loss_mask=None, consumed=None))
    require(calllinks.keys() <= used, "unmatched supplement")
    counts = {name: sum(r["reason"] == reason for r in result)
              for name, reason in (("linked", None), ("missing", "no_attempt_key"),
                                   ("tail", "no_submission_yet"))}
    return dict(version=VERSION, calls=result, submissions=subrows, checkpoint=dict(state),
                counts=counts, run=next(iter(runs), None))


def evidence_views(events, fragment, deliveries_complete):
    """Return only projected input provenance. No backend values, scores or selection."""
    from exposure_v12 import exposure
    require(symbol(fragment) and type(deliveries_complete) is bool, "invalid question")
    records = exposure(events)
    lookup = {(r["run"], r["event"]): r for r in events}
    views = []
    for r in records:
        raw = lookup[r["run"], r["call"]]
        seen = r["first_seen"].get(fragment)
        snap = raw["snapshot"]
        status = r["current"].get(fragment)
        if status == "absent":
            status = "lost"
        if status is None:
            status = "never" if deliveries_complete and snap and snap["complete"] else "unknown"
        sources = []
        if status == "direct":
            sources = [seen["event"]]
        if status == "summary":
            sources = [s for s in snap["summaries"] if fragment in
                       (lookup[r["run"], s]["retained"] or [])]
        views.append(dict(run=r["run"], call=r["call"], time=raw["order"],
                          first_delivery=seen["event"] if seen and deliveries_complete else None,
                          delivered_at=seen["order"] if seen and deliveries_complete else None,
                          visibility=status, sources=sources,
                          available=[fragment] if status == "direct" else [],
                          cost=None, cache_access=None,
                          unknown_reason="no_final_input_proof" if status == "unknown" else None))
    return views


def views():
    """Keep action, deadline and writable scope fixed across all five cases."""
    from exposure_v12 import pair
    result = {}
    for state in ("never", "lost", "summary", "direct", "unknown"):
        events = pair(state == "summary")
        if state == "never":
            events[3]["source"] = []
            events[2]["snapshot"]["direct"] = []
            del events[1]
        if state == "direct":
            events[5]["snapshot"]["direct"] = ["detail"]
        if state == "unknown":
            events[5]["snapshot"] = None
        r = evidence_views(events, "detail", True)[2]
        r.update(current="v0", time_left=12, writable=["transform", "parameters"],
                 cost=1, cache_access="synthetic_read_if_valid")
        result[r["visibility"]] = r
    return result


def lineage():
    """Separate synthetic file copies, real derivation records and current dependency values."""
    from copy import deepcopy
    versions = {"v0": {"transform": {"operation": "bucket", "revision": 1},
                       "parameters": {"width": 2}, "public_case": {"count": 3}}}
    origins = {}
    for name, git_parent, base, width in (("v1", "v0", "v0", 0), ("v2", "v1", "v1", 1),
                                           ("v3", "v2", "v0", 2)):
        versions[name] = deepcopy(versions[base])
        versions[name]["parameters"]["width"] = width
        origins[name] = dict(git_parent=git_parent, derived_from=base, changed=["parameters"])
    return versions, origins


def public_trigger():
    """No label, outcome, patch choice or model action. Only a public arithmetic failure."""
    versions, _ = lineage()
    inputs = versions["v1"]
    try:
        _ = inputs["public_case"]["count"] // inputs["parameters"]["width"]
    except ZeroDivisionError:
        return dict(category="zero_division", public_case=dict(inputs["public_case"]),
                    parameters=dict(inputs["parameters"]), transform=dict(inputs["transform"]))
    raise ValueError("failure not reproduced")


def trigger_info(status, *, source_proven=True, cache_allowed=True, unchanged=True):
    """Offline audit projection. Conditions are explicit synthetic evidence, never inferred."""
    require(type(status) is str and status in views(), "unknown condition")
    require(all(type(v) is bool for v in (source_proven, cache_allowed, unchanged)), "bad evidence")
    row = views()[status]
    have_cache = source_proven and cache_allowed and unchanged
    return dict(source_attempt=(1, 1) if source_proven else None,
                first_delivery=row["first_delivery"] if source_proven else None,
                delivered_at=row["delivered_at"] if source_proven else None,
                current_at=row["time"], current=row["current"],
                available=row["available"] if source_proven else [],
                recheck_cost=1 if have_cache else None,
                invalid_if=["missing_source", "permission_changed", "source_or_dependency_changed"],
                reason=None if source_proven else "unknown_source")


def behavior(status, *, recheck=False, budget=0, cache_allowed=True, source_proven=True,
             source_files=None):
    """Build only permitted input. Requesting a read does not establish that it is free."""
    require(type(recheck) is bool and type(budget) is int and budget >= 0, "bad charge")
    expected = lineage()[0]["v1"]
    observed = expected if source_files is None else source_files
    info = trigger_info(status, source_proven=source_proven, cache_allowed=cache_allowed,
                        unchanged=exact(observed, expected))
    if recheck:
        require(info["recheck_cost"] is not None and budget >= info["recheck_cost"],
                "unavailable public evidence")
        return dict(input=public_trigger(), spent=info["recheck_cost"])
    if source_proven and status == "direct":
        return dict(input=public_trigger(), spent=0)
    if source_proven and status == "summary":
        return dict(input={"category": public_trigger()["category"]}, spent=0)
    return dict(input={}, spent=0)


def exact(a, b):
    if type(a) is not type(b):
        return False
    if type(a) is dict:
        return a.keys() == b.keys() and all(exact(a[k], b[k]) for k in b)
    return type(a) in (int, str) and a == b


def compact_collision():
    """Two distinct failure details outside both the history and recent commit windows."""
    def world(detail):
        rows = [dict(episode=1, attempt=j, submission=j, committed="v"+str(j),
                     category=detail if j == 1 else "other",
                     passed=False, default=False, duration=3, entry="same")
                for j in range(1, 18)]
        # All optional metrics absent. Identical task, current state, status and summary.
        public = dict(summary="prior_failure", current="v17", status="clean",
                      recent=[r["committed"] for r in rows[-5:]][::-1],
                      history=[(r["episode"], r["passed"], r["default"], r["duration"], r["entry"])
                               for r in rows[-15:]])
        return rows, public
    return world("zero_division"), world("missing_parameter")


def linked_context(condition, enriched=True):
    """Join the manufactured retry fixture and its final-input evidence after a restore.

    Only the synthetic producer supplies retention and delivery records. No real
    messages are decoded or searched. Logical events use the open slots between calls.
    """
    require(condition in ("never", "lost", "summary", "direct", "unknown"), "condition")
    projected = project(**sample(enriched))
    if projected["run"] is None:
        return dict(visibility="unknown", available=[], reason="no_stable_event_key")
    calls = projected["calls"]
    sub1, sub2, sub3 = projected["submissions"][:3]
    compact, = [r for r in calls if r["call_type"] == "compact"]
    target, = [r for r in calls if r["call_type"] == "agent_turn" and r["submission_id"] == 3]
    require(sub1["order"] < compact["order"] < sub2["order"] < target["order"] < sub3["order"]
            and sub2["forced_fallback"] and compact["segment_id"] < target["segment_id"],
            "incorrect synthetic ordering")
    events = []

    def emit(event, order, kind, **extra):
        events.append(dict(event=event, order=order, kind=kind, run=projected["run"], **extra))

    prior = condition != "never"
    if prior:
        emit("first_delivery", 10*sub1["order"]+1, "delivered",
             submission=sub1["event"], fragment="detail")
    emit(compact["event"], 10*compact["order"], "compact",
         source=["detail"] if prior else [], retained=["detail"] if condition == "summary" else [])
    emit("restore", 10*sub2["order"]+1, "resume", checkpoint=compact["event"])
    snap = dict(call=target["event"], complete=True, summaries=[compact["event"]],
                direct=["detail"] if condition == "direct" else [])
    emit(target["event"], 10*target["order"], "action", mode="rollback",
         snapshot=None if condition == "unknown" else snap,
         parent=sub3["git_parent"], derived_from=sub3["derived_from"])
    # Later receipt cannot affect the earlier call.
    emit("late_default", 10*target["order"]+1, "delivered",
         submission=sub2["event"], fragment="late")
    view, = evidence_views(events, "detail", True)
    view.update(snapshot=target["snapshot"], episode=target["episode_id"],
                attempt=target["attempt_id"], segment=target["segment_id"],
                submission=target["submission_id"], derived_from=sub3["derived_from"],
                git_parent=sub3["git_parent"], reason=view["unknown_reason"])
    return view


def audit_tokens(projection, reference, parts):
    """Cross-check a synthetic token inventory. Never claims an optimizer consumed it."""
    from exposure_v12 import restore
    indexed = {r["event"]: r for r in projection["calls"] if r["event"] is not None}
    require(bool(reference), "empty inventory")
    for row in reference:
        r = indexed.get(row["call"])
        require(r is not None and r["submission_id"] is not None
                and row["run"] == projection["run"] and row["prefix"] == r["snapshot"]
                and row["episode"] == str(r["episode_id"])
                and row["attempt"] == str(r["attempt_id"])
                and row["submission"] == str(r["submission_id"])
                and row["source"] == r["call_type"], "unbound generation")
    return dict(actions=restore(reference, parts), consumed=None)

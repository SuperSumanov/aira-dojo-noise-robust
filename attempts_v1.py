"""Synthetic retry-event contract. No filesystem, model or reward input."""
import json
import math
import re

SCHEMA = "attempts-v1.1"
BASE = {"event_id", "run_id", "order", "timestamp", "kind"}
KEYS = {
    "call": {"episode_id", "attempt_id", "submission_id", "segment_id", "turn_id",
             "call_type", "trainable", "completion_tokens", "duration_s", "action",
             "source_event_ids", "generated_len", "loss_len", "mask_verified",
             "mask_for_event_id", "token_domain"},
    "submission": {"episode_id", "attempt_id", "submission_id", "git_commit",
                   "git_parent", "derived_from", "incumbent_before", "forced_fallback",
                   "train_exit_code", "train_timed_out", "valid_submission", "is_bug",
                   "passed", "scorable", "selected", "edit_duration_s", "edit_wall_s",
                   "train_duration_s", "analysis_wall_s", "analysis_effective_s",
                   "source_event_ids", "cost", "infrastructure_failure"},
    "feedback": {"source_submission_id", "visible", "visible_at", "source_event_ids"},
    "resume": {"segment_id", "source_event_ids", "source_submission_id"},
}
FLAGS = {"trainable", "mask_verified", "forced_fallback", "train_timed_out",
         "valid_submission", "is_bug", "passed", "scorable", "selected", "visible",
         "infrastructure_failure"}
POSITIVE = {"episode_id", "attempt_id", "submission_id", "order", "source_submission_id"}
COUNTS = {"turn_id", "segment_id", "generated_len", "loss_len", "completion_tokens"}


def require(test, why):
    if not test:
        raise ValueError(why)


def symbol(text):
    return type(text) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", text)


def checked(row):
    require(type(row) is dict and type(row.get("kind")) is str and
            row["kind"] in KEYS, "bad kind")
    allowed = BASE | KEYS[row["kind"]]
    require(set(row) <= allowed, "unexpected field")
    for name in ("run_id", "event_id", "order"):
        require(row.get(name) is not None, "missing stable event key")
    for key, value in row.items():
        if value is None:
            continue
        if key in FLAGS:
            require(type(value) is bool, "expected flag")
        elif key in POSITIVE | COUNTS:
            require(type(value) is int and value >= int(key in POSITIVE), "bad counter")
        elif key == "train_exit_code":
            require(type(value) is int, "bad exit")
        elif key.endswith("_s") or key in {"timestamp", "visible_at", "cost"}:
            require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                    "bad time")
        elif key == "source_event_ids":
            require(type(value) is list and all(map(symbol, value)) and
                    len(set(value)) == len(value), "invalid source list")
        else:
            require(symbol(value), "categorical identifiers only")
    result = {name: row.get(name) for name in sorted(allowed)}
    result["schema"] = SCHEMA
    result["unknown"] = {}
    return result


def completed(s):
    fallback = s["forced_fallback"]
    s["submit_mode"] = (None if fallback is None else "default" if fallback else "explicit")
    code, timeout = s["train_exit_code"], s["train_timed_out"]
    ok = None
    if timeout is True or (code is not None and code != 0):
        ok = False
    elif code == 0 and timeout is False:
        ok = True
    s["exec_ok"] = ok
    if s["infrastructure_failure"] is True:
        require(s["passed"] is not True and s["selected"] is not True, "infrastructure pass")
        s["failure_type"] = "infrastructure"
        return
    rejected = ok is False or s["valid_submission"] is False or s["is_bug"] is True
    passed = ok is True and s["valid_submission"] is True and s["is_bug"] is False
    if passed or rejected:
        require(s["passed"] is None or s["passed"] is passed, "inconsistent verdict")
        s["passed"] = passed
    require(s["selected"] is not True or s["passed"] is not False, "selected failure")
    require(s["selected"] is not True or s["scorable"] is not False, "unscorable selection")
    s["failure_type"] = (
        "timeout" if timeout is True else
        "execution" if timeout is False and ok is False else
        "invalid" if ok is True and s["valid_submission"] is False else
        "bug" if ok is True and s["valid_submission"] is True and s["is_bug"] is True else
        "none" if s["passed"] is True else None
    )


def calls(r):
    typ = r["call_type"]
    require(typ in ("agent_turn", "compact", "analysis"), "bad call")
    if r["trainable"] is not None:
        require(r["trainable"] is (typ != "analysis"), "unexpected trainable flag")
    generated, loss = r["generated_len"], r["loss_len"]
    if loss is not None and generated is not None:
        require(loss <= generated, "loss exceeds generation")
    if r["mask_verified"] is True:
        require(loss is not None and generated is not None, "incomplete mask evidence")
    require(r["mask_for_event_id"] in (None, r["event_id"]), "foreign mask")
    require(r["token_domain"] in (None, "completion", "separate"), "unknown token domain")
    if r["token_domain"] == "completion" and generated is not None:
        require(r["completion_tokens"] == generated, "completion length mismatch")
    if typ == "analysis":
        require(loss in (0, None), "analysis loss forbidden")
    linked_mask = (r["mask_for_event_id"] == r["event_id"] and
                   r["token_domain"] is not None and r["mask_verified"] is True)
    r["loss_eligible"] = (False if typ == "analysis" else
                          loss > 0 if linked_mask and r["trainable"] is True else None)


def link_run(rows):
    events, by_sid, by_attempt, visible = {}, {}, {}, {}
    previous = last_pass = None
    contiguous = True
    for r in rows:
        kind = r["kind"]
        require(r["order"] not in events, "ambiguous event order")
        events[r["order"]] = r["event_id"]
        if r["source_event_ids"] is not None:
            require(all(k in events.values() and k != r["event_id"]
                        for k in r["source_event_ids"]), "missing or later source")
        if kind == "call":
            calls(r)
            r["visible_submission_ids"] = sorted(s for s, t in visible.items() if t < r["order"])
        elif kind == "resume":
            sid = r["source_submission_id"]
            require(sid is None or sid in by_sid, "bad resume source")
        elif kind == "feedback":
            sid = r["source_submission_id"]
            if sid is not None:
                require(sid in by_sid, "missing or later feedback source")
            if r["visible_at"] is not None:
                require(r["visible"] is True and sid is not None, "visibility without origin")
                t = r["visible_at"]
                require(r["order"] <= t, "retroactive visibility")
                visible[sid] = min(visible.get(sid, t), t)
            r["first_visible_at"] = visible.get(sid)
        elif kind == "submission":
            completed(r)
            sid, ep, attempt = r["submission_id"], r["episode_id"], r["attempt_id"]
            require(None not in (sid, ep, attempt), "incomplete submission identity")
            require(sid not in by_sid and (ep, attempt) not in by_attempt, "duplicate attempt")
            require(previous is None or sid > previous["submission_id"], "reversed submissions")
            adjacent = previous is not None and sid == previous["submission_id"] + 1
            if sid == 1:
                require((ep, attempt) == (1, 1), "invalid first attempt")
            if adjacent and previous["passed"] is not None:
                expected = ((previous["episode_id"] + 1, 1) if previous["passed"]
                            else (previous["episode_id"], previous["attempt_id"] + 1))
                require((ep, attempt) == expected, "attempt progression")
            if (not adjacent and sid != 1) or (adjacent and previous["passed"] is None):
                last_pass = None
                contiguous = False
            r["previous_submission_id"] = previous["submission_id"] if adjacent else None
            r["previous_git_snapshot"] = previous["git_commit"] if adjacent else None
            r["previous_passed_id"] = last_pass
            r["complete_prefix"] = contiguous
            if r["passed"] is True:
                last_pass = sid
            previous = by_sid[sid] = by_attempt[ep, attempt] = r
    for r in rows:
        if r["kind"] == "call":
            target = by_attempt.get((r["episode_id"], r["attempt_id"]))
            sid = r["submission_id"]
            if sid is not None and sid in by_sid:
                linked = by_sid[sid]
                for name in ("episode_id", "attempt_id"):
                    require(r[name] in (None, linked[name]), "misbound call")
                target = linked
            if target is not None:
                require(target["order"] > r["order"] and sid in (None, target["submission_id"]),
                        "invalid call link")
                predecessor = by_sid.get(target["submission_id"] - 1)
                if predecessor is not None:
                    require(predecessor["order"] < r["order"], "premature call")
                if predecessor is not None or target["submission_id"] == 1:
                    for name in ("episode_id", "attempt_id", "submission_id"):
                        r[name] = target[name]
                else:
                    r["submission_id"] = None
                    r["unknown"]["submission_id"] = "missing_predecessor"
            elif r["attempt_id"] is None:
                r["unknown"]["attempt_id"] = "no_unique_attempt"
            if target is None:
                r["submission_id"] = None
            if r["submission_id"] is None:
                r["unknown"].setdefault("submission_id", "no_unique_submission")
        for key, val in r.items():
            if val is None:
                r["unknown"].setdefault(key, "no_evidence")


def normalize(rows):
    """Validate allowlisted synthetic projections. Does not mutate the input."""
    kept, runs = {}, {}
    for incoming in rows:
        row = checked(incoming)
        identity = row["run_id"], row["event_id"]
        packed = json.dumps(row, sort_keys=True, allow_nan=False)
        if identity in kept:
            require(kept[identity] == packed, "conflicting replay")
            continue
        kept[identity] = packed
        runs.setdefault(row["run_id"], []).append(row)
    result = []
    for run in sorted(runs):
        timeline = sorted(runs[run], key=lambda x: x["order"])
        link_run(timeline)
        result.extend(timeline)
    return result


def sample():
    """Manufactured, categorical example with an intentionally unresolved call."""
    rows = []

    def add(key, kind, **extra):
        n = len(rows) + 1
        rows.append(dict(run_id="demo", event_id=key, order=n, timestamp=n,
                         kind=kind, **extra))

    def call(key, ep, attempt, segment, turn, action, typ="agent_turn", **details):
        add(key, "call", episode_id=ep, attempt_id=attempt, segment_id=segment,
            turn_id=turn, action=action, call_type=typ, trainable=typ != "analysis",
            duration_s=.2, completion_tokens=8, **details)

    def sub(n, ep, attempt, cause, parent, source, incumbent, default=False):
        add("s" + str(n), "submission", episode_id=ep, attempt_id=attempt,
            submission_id=n, git_commit="v"+str(n), git_parent=parent,
            derived_from=source, incumbent_before=incumbent, forced_fallback=default,
            train_exit_code=1 if cause == "execution" else 0,
            train_timed_out=cause == "timeout", valid_submission=cause == "ok",
            is_bug=False, passed=cause == "ok", scorable=cause == "ok",
            selected=n == 3, edit_duration_s=.4, edit_wall_s=1,
            train_duration_s=2, analysis_wall_s=.1)

    call("c1", 1, 1, 0, 1, "edit", generated_len=8, loss_len=6, mask_verified=True,
         token_domain="completion", mask_for_event_id="c1")
    sub(1, 1, 1, "execution", "base", "base", "base")
    call("c2", 1, 2, 0, 2, "fix")
    call("c3", 1, 2, 0, 3, "summarize", "compact", source_event_ids=["c1", "c2"])
    add("r1", "resume", segment_id=1, source_event_ids=["c3"])
    add("f1", "feedback", source_submission_id=1, visible=True, visible_at=6)
    call("c4", 1, 2, 1, 4, "edit")
    sub(2, 1, 2, "invalid", "v1", "v1", "base", True)
    call("c5", 1, 3, 1, 5, "rollback")
    call("a1", 1, 3, 1, 1, "inspect", "analysis")
    sub(3, 1, 3, "ok", "v2", "base", "base")
    call("c6", 2, 1, 1, 6, "edit")
    sub(4, 2, 1, "ok", "v3", "v3", "v3")
    call("c7", 3, None, 1, 7, "edit")
    sub(5, 3, 1, "timeout", "v4", "v3", "v3", True)
    call("c8", 3, 2, 1, 8, "fix")
    return rows

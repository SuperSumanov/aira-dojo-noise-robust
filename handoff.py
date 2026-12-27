"""Synthetic, read-only handoff checks. No model, tool execution or selection logic."""
import math
import re


def need(ok, code):
    if not ok:
        raise ValueError(code)


def ident(x):
    return type(x) is str and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", x))


def seconds(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


HOST = ("active_edit", "wall", "turn_limit")
CHOICES = ("current", "executable", "incumbent")
VERSION = ("tree", "entry", "dependencies", "parameters", "seed", "cache", "artifact", "environment")
BOUNDARY = ("run", "episode", "attempt", "submission", "at")


def trigger(forced, branch=None, *, gates=None):
    """gates must describe the exact pre-turn decision point, never the rounded receipt."""
    need(type(forced) is bool, 20)
    if not forced:
        need(branch in (None, "explicit") and gates is None, 21)
        return "explicit"
    need(branch in (*HOST, None), 21)
    if gates is not None:
        need(type(gates) in (tuple, list) and len(gates) == 3
             and all(type(x) is bool for x in gates) and any(gates), 22)
        actual = HOST[gates.index(True)]
        need(branch is None or actual == branch, 21)
        return actual
    return branch or "unknown"


def classify_summary(forced, value, catalog):
    """Use only the pinned, in-memory constant map. Neither retain nor emit any text."""
    if forced is True and type(value) is str:
        return trigger(True, catalog.get(value))
    return trigger(forced)


def examples():
    """The timing and evidence are invented. No assessments of a version's quality."""
    shared = dict(run="r", episode=2, attempt=2, submission=4, at=90,
                  dependencies="dep1", parameters="p1", seed=3, cache="cache1", environment="env1",
                  entry="entry", retained=True, restorable=True, ready_cost=1,
                  delivery_cost=6, expires=110, checked=None, evaluated=False)
    records = [
        dict(shared, kind="current", tree="draft", created=87),
        dict(shared, kind="executable", tree="previous", created=60, checked=72,
             ready_cost=2),
        dict(shared, kind="incumbent", tree="selected", created=4, checked=6,
             evaluated=True, ready_cost=0, delivery_cost=0),
    ]
    for i, row in enumerate(records):
        row["artifact"] = "artifact" + str(i)
        row["seal_cost"] = int(i != 2)
        row["proof"] = {k: row[k] for k in (*BOUNDARY, *VERSION, "created", "checked",
                                             "evaluated", "retained", "restorable", "expires")}
        row["proof"]["result"] = ("unchecked", "executed_ungraded", "retained")[i]
    return records


def availability(record, deadline):
    """Classify deliverability with a strict, synthetic deadline. No extra evaluation."""
    fields = set(examples()[0])
    need(type(record) is dict and set(record) == fields and record["kind"] in CHOICES, 30)
    r = record
    need(ident(r["run"]) and all(type(r[k]) is int and r[k] > 0
         for k in ("episode", "attempt", "submission")), 30)
    need(seconds(deadline) and seconds(r["at"]), 31)
    for k in ("created", "checked", "expires", "ready_cost", "delivery_cost", "seal_cost"):
        need(r[k] is None or seconds(r[k]), 31)
    for k in ("evaluated", "retained", "restorable"):
        need(r[k] is None or type(r[k]) is bool, 30)
    for k in ("tree", "entry", "dependencies", "parameters", "cache", "artifact", "environment"):
        need(r[k] is None or ident(r[k]), 30)
    need(r["seed"] is None or type(r["seed"]) is int, 30)

    def result(status, reason, ready=None):
        return dict(status=status, reason=reason, ready_at=ready)

    if r["created"] is not None:
        need(r["created"] < r["at"], 32)
    if r["checked"] is not None:
        need(r["checked"] < r["at"] and
             (r["created"] is None or r["created"] <= r["checked"]), 32)
    if r["at"] >= deadline:
        return result("unavailable", "expired")
    if r["retained"] is False or r["restorable"] is False:
        return result("unavailable", "not_recoverable")
    if r["kind"] == "executable":
        need(r["evaluated"] is not True, 33)
        if r["checked"] is None:
            return result("unknown", "no_prior_execution_proof")
    if r["kind"] == "incumbent":
        need(r["evaluated"] is not False, 33)
    for name in sorted(fields - {"checked"}):
        if r[name] is None:
            return result("unknown", "missing_" + name)
    anchor = r["proof"]
    keys = (*BOUNDARY, *VERSION, "created", "checked", "evaluated", "retained", "restorable", "expires")
    need(type(anchor) is dict and not set(anchor)-set(keys)-{"result"}, 35)
    if set(keys)-set(anchor) or anchor.get("result") is None:
        return result("unknown", "incomplete_proof")
    need(all(type(anchor[k]) is type(r[k]) and anchor[k] == r[k] for k in keys), 35)
    if anchor["result"] in ("not_run", "interrupted"):
        return result("unknown", "no_completed_check")
    need(anchor["result"] == {"current": "unchecked", "executable": "executed_ungraded",
                              "incumbent": "retained"}[r["kind"]], 35)
    finish = r["at"] + r["ready_cost"] + r["delivery_cost"] + r["seal_cost"]
    if finish >= min(deadline, r["expires"]):
        return result("unavailable", "too_late", finish)
    mode = {"current": "draft_only", "executable": "prior_check_only",
            "incumbent": "retention_only"}[r["kind"]]
    return result("available", mode, finish)


def compare(records, deadline, *, complete=False):
    """One decision snapshot. Absent evidence cannot be replaced with a new check."""
    need(type(complete) is bool and type(records) is list, 30)
    group = None
    out = {}
    for r in records:
        diagnosis = availability(r, deadline)
        identity = tuple(r[k] for k in BOUNDARY)
        need(group is None or group == identity, 34)
        group = identity
        kind = r["kind"]
        need(kind not in out, 34)
        out[kind] = diagnosis
    table = {r["kind"]: r for r in records}
    if "executable" in table and out["executable"]["status"] == "available":
        x = table["executable"]
        for k in ("current", "incumbent"):
            if k not in table:
                if not complete or k == "current":
                    out["executable"] = dict(status="unknown", reason="missing_comparator", ready_at=None)
                continue
            peer = table[k]
            if any(peer[field] is None for field in VERSION):
                out["executable"] = dict(status="unknown", reason="missing_identity", ready_at=None)
            elif x["tree"] == peer["tree"]:
                out["executable"] = dict(status="unavailable", reason="duplicate", ready_at=None)
            elif k == "current" and any(x[z] != peer[z] for z in
                                        ("entry", "parameters", "seed", "cache", "environment", "dependencies")):
                out["executable"] = dict(status="unavailable", reason="different_controls", ready_at=None)
    for kind in CHOICES:
        if kind not in out:
            out[kind] = dict(status="unavailable" if complete else "unknown",
                             reason="absent" if complete else "missing_inventory", ready_at=None)
    return out


def latest_checked(current, versions, prior, deadline, *, complete=False):
    """Diagnostic only. No model or evaluation call, and no automatic substitution."""
    need(current["kind"] == "current" and type(prior) is list and all(ident(k) for k in prior)
         and type(versions) is list and type(complete) is bool, 34)
    eligibility = []
    uncertain = not complete
    for r in versions:
        need(r["kind"] == "executable", 33)
        result = compare([current, r], deadline, complete=True)["executable"]
        if result["status"] == "unknown":
            uncertain = True
        if result["status"] == "available" and r["tree"] not in prior:
            eligibility.append((r["checked"], r["tree"]))
    if uncertain:
        return dict(status="unknown", tree=None)
    if not eligibility:
        return dict(status="absent", tree=None)
    newest = max(t for t, _ in eligibility)
    keys = {k for t, k in eligibility if t == newest}
    if len(keys) != 1:
        return dict(status="unknown", tree=None)
    return dict(status="available", tree=next(iter(keys)))


class Observer:
    """Diagnostic event sink. Disabled by default. Never forwards raw arguments or text."""

    def __init__(self, enabled=False):
        need(type(enabled) is bool, 23)
        self.enabled = enabled
        self.events = []

    def observe(self, event, **data):
        if not self.enabled:
            return
        need(event in ("generated", "executed", "invalid", "explicit", "host", "handoff",
                       "feedback", "input"), 23)
        allowed = {
            "generated": {"tool", "index"},
            "executed": {"tool", "index", "before", "after", "actor"},
            "invalid": {"tool", "index"}, "explicit": {"tool", "index"},
            "host": {"branch"}, "handoff": {"tree", "entry"},
            "feedback": {"source"}, "input": {"source", "evidence"},
        }
        need(set(data) == allowed[event], 23)
        for k, v in data.items():
            if k in ("index", "source"):
                need(type(v) is int and v >= int(k == "source"), 23)
            else:
                need(ident(v), 23)
        self.events.append((event, dict(data)))

    def summary(self):
        if not self.enabled:
            return None
        generated, processed, decisions, deliveries = {}, set(), set(), {}
        changed = decision = command = previous_tree = None
        previous = -1
        for event, d in self.events:
            if event == "generated":
                need(decision is None and d["index"] == len(generated), 24)
                generated[d["index"]] = d["tool"]
            elif event in {"executed", "invalid", "explicit"}:
                i = d["index"]
                need(decision is None and i == previous+1 and generated.get(i) == d["tool"], 24)
                previous = i
                processed.add(i)
                if event == "explicit":
                    need(d["tool"] == "submit_and_evaluate", 24)
                    decision = ("agent", "explicit", i)
                if event == "executed":
                    need(d["tool"] != "submit_and_evaluate", 24)
                    need(previous_tree is None or previous_tree == d["before"], 24)
                    previous_tree = d["after"]
                    if d["before"] != d["after"]:
                        changed = (d["actor"], i, d["after"])
            elif event == "host":
                need(decision is None and set(generated) == processed, 24)
                decision = ("host", trigger(True, d["branch"]), None)
            elif event == "handoff":
                need(decision is not None and command is None, 24)
                command = (d["tree"], d["entry"])
            elif event == "feedback":
                need(d["source"] not in decisions, 25)
                decisions.add(d["source"])
            elif event == "input":
                need(d["source"] in decisions, 25)
                deliveries.setdefault(d["source"], d["evidence"])
        return dict(decision=decision, last_change=changed, handoff=command,
                    skipped=len(generated)-len(processed), first_delivery=deliveries)


def boundary(record, observer, *, forced, branch=None, gates=None,
             git_parent=None, derived_from=None, previous_submission=None):
    """Offline view of a single attempt. No inference of authorship across a tree change."""
    need(record["kind"] == "current", 30)
    availability(record, record["at"] + 1)
    need(all(x is None or ident(x) for x in (git_parent, derived_from)), 30)
    need(previous_submission is None or type(previous_submission) is int
         and previous_submission == record["submission"]-1 and previous_submission > 0, 30)
    detail = observer.summary()
    need(detail is not None, 26)
    label = trigger(forced, branch, gates=gates)
    actor = "host" if forced else "agent"
    decision = detail["decision"]
    if decision:
        need(actor == decision[0] and label in ("unknown", decision[1]), 21)
        label = decision[1]
    executed = detail["handoff"]
    change = detail["last_change"]
    last_actor = None
    if executed and change and executed[0] == record["tree"] == change[2]:
        last_actor = change[0]
    return dict(identity=tuple(record[k] for k in BOUNDARY), trigger=label,
                submitter=actor, submit_index=decision[2] if decision else None,
                submit_action_tokens=0 if forced else None, current_tree=record["tree"],
                actual=executed, last_observed_change=change, execution_author=last_actor,
                git_parent=git_parent, derived_from=derived_from,
                previous_submission=previous_submission, first_delivery=detail["first_delivery"])

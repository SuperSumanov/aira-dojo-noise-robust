"""One-shot CPU conformance checks. No real backend, configuration or input data."""
import ast
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from handoff import (Observer, availability, boundary, classify_summary, compare, examples,
                     latest_checked, need, trigger)
from inventory import Production, audit, digest, freeze, projection


def refuses(code, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError as error:
        need(error.args == (code,), 90)
    else:
        raise ValueError(91)


def inventory_case():
    # This list is defined at the generator boundary. Exclusions are explicit, not deletions.
    layout = [
        ("agent_turn", 1, 1, 1, "keep"),
        ("agent_turn", 1, 2, 2, "keep"),
        ("compact", 1, 2, 2, "keep"),
        ("host_default", 1, 2, 2, "no_generated_action"),
        ("analysis", 1, 2, 2, "analysis"),
        ("agent_turn", 1, 3, 3, "keep"),
        ("agent_turn", 2, 1, 4, "keep"),
        ("agent_turn", 3, 1, 5, "policy_filter"),
        ("agent_turn", 3, 1, 5, "keep"),
        ("agent_turn", 3, 2, None, "open_tail"),
    ]
    produced = []
    for i, (kind, ep, attempt, sid, disposition) in enumerate(layout):
        count = 0 if kind == "host_default" else 12
        positions = tuple(range(count))
        ids = tuple(i*100+j for j in positions)
        mask = tuple(j % 2 if kind != "analysis" else 0 for j in positions)
        produced.append(Production("demo", "c"+str(i), i+1, ep, attempt, sid, kind, ids,
                                   positions, mask, "format1", "tok1", "mask1", disposition,
                                   "snapshot"+str(i) if count and sid else None,
                                   True if count and sid else None))
    produced = tuple(produced)
    pin = freeze(produced)
    # An independent synthetic export. Only this fixture knows the input generator convention.
    refs, parts, receipts = [], [], []
    for i, p in enumerate(produced):
        refs.append(dict(projection(p), event="ref"+str(i)))
        if p.disposition != "keep":
            continue
        for start in (0, 6):
            at = list(range(start, start+6))
            parts.append(dict(event="piece"+str(len(parts)), run="demo", call=p.call,
                              template="format1", tokenizer="tok1", mask_source="mask1",
                              positions=at, ids=[i*100+j for j in at], mask=[j % 2 for j in at]))
        receipts.append(dict(run="demo", event="r"+str(i), call=p.call, applied=True,
                             inventory=pin, pool="pool1", batch="b"+str(i//4),
                             positions=list(range(1, 12, 2))))
    cp = dict(inventory=pin, receipt_set=digest(receipts), closed=True)
    return produced, pin, refs, parts, receipts, cp


def coverage():
    source, pin, refs, parts, receipts, checkpoint = inventory_case()
    result = audit(source, pin, refs, parts)
    need(result["eligible"] == 36 and result["consumed"] is None and
         result["batch_count"] is None and result["pool_count"] is None, 61)
    cut_refs = [r for r in refs if r["call"] != "c2"]
    cut_parts = [r for r in parts if r["call"] != "c2"]
    refuses(46, audit, source, pin, cut_refs, cut_parts)
    refuses(45, audit, source[:2]+source[3:], pin, cut_refs, cut_parts)
    for field in ("mask", "template", "mask_source"):
        left, right = deepcopy((refs, parts))
        for r in left + right:
            if r["call"] == "c2":
                if field == "mask":
                    if "positions" not in r or 0 in r["positions"]:
                        r["mask"][0] = 1
                else:
                    r[field] = "changed"
        refuses(47, audit, source, pin, left, right)
    refuses(50, audit, source, pin, refs, parts[:-1])
    refuses(49, audit, source, pin, refs, parts+[dict(parts[0], event="another")])
    refuses(44, audit, source, pin, refs+[dict(refs[0], attempt=2)], parts)
    refuses(46, audit, source, pin, refs[:7]+refs[8:], parts)
    for i in (3, 4, 7, 9):
        changed = deepcopy(refs)
        changed[i]["disposition"] = "keep"
        refuses(47, audit, source, pin, changed, parts)
    # A real truncation changes the producer's inventory. The omitted generated suffix
    # stays countable. It may not be dropped solely by both downstream sides.
    truncated = (replace(source[0], retained=tuple(range(6))),) + source[1:]
    refs2 = [dict(refs[0], retained=list(range(6)))] + refs[1:]
    parts2 = parts[:1]+parts[2:]
    refuses(47, audit, source, pin, refs2, parts2)
    tr = audit(truncated, freeze(truncated), refs2, parts2)
    need(tr["generated"] == result["generated"] and tr["eligible"] == 33, 62)
    need(audit(source, pin, refs+refs[:1], parts+parts[:2]) == result, 63)
    for kw in (dict(receipts=receipts[:2]), dict(receipts=receipts),
               dict(checkpoint=checkpoint),
               dict(receipts=receipts, checkpoint=dict(checkpoint, closed=False))):
        need(audit(source, pin, refs, parts, **kw)["consumed"] is None, 64)
    done = audit(source, pin, refs, parts, receipts=receipts+receipts[:1], checkpoint=checkpoint)
    need(done["consumed"] is True and done["pool_count"] == 1 and done["batch_count"] == 3, 65)
    bad = deepcopy(receipts)
    bad[0]["positions"].pop()
    refuses(52, audit, source, pin, refs, parts, receipts=bad, checkpoint=checkpoint)
    refuses(53, audit, source, pin, refs, parts, receipts=receipts,
            checkpoint=dict(checkpoint, receipt_set="stale"))
    refuses(51, audit, source, pin, refs, parts, receipts=receipts[:-1],
            checkpoint=dict(checkpoint, receipt_set=digest(receipts[:-1])))
    return {k: v for k, v in result.items() if type(v) is int}


def fixture_trace(on, host):
    """Prescribed public boundary events, not a session implementation."""
    observer = Observer(enabled=on)
    events = [("chat", "input1", 0)]
    names = ["write", "submit_and_evaluate", "read"]
    if not host:
        names += ["submit_and_evaluate", "write"]
    for i, tool in enumerate(names):
        observer.observe("generated", index=i, tool=tool)
    events.append(("tool", 0, "v1"))
    observer.observe("executed", index=0, tool="write", before="v0", after="v1", actor="editor")
    observer.observe("invalid", index=1, tool=names[1])
    events.append(("tool", 2, "v1"))
    observer.observe("executed", index=2, tool="read", before="v1", after="v1", actor="editor")
    if host:
        observer.observe("host", branch="wall")
    else:
        observer.observe("explicit", tool=names[3], index=3)
    events.extend([("checkpoint", 1), ("handoff", "v1", "entry", 99), ("fake_grade", 1)])
    observer.observe("handoff", tree="v1", entry="entry")
    observer.observe("feedback", source=2)
    observer.observe("input", source=2, evidence="input2")
    observer.observe("input", source=2, evidence="input3")
    events.extend([("resume", 2), ("chat", "input2", 100)])
    return events, observer.summary()


def check_turns():
    need(Observer().summary() is None, 66)
    for host in (True, False):
        left, disabled = fixture_trace(False, host)
        right, record = fixture_trace(True, host)
        expected = ("host", "wall", None) if host else ("agent", "explicit", 3)
        need(left == right and disabled is None and record["decision"] == expected and
             record["last_change"] == ("editor", 0, "v1") and
             record["handoff"] == ("v1", "entry") and record["skipped"] == int(not host)
             and record["first_delivery"] == {2: "input2"}, 66)
    obs = Observer(True)
    obs.observe("generated", index=0, tool="submit_and_evaluate")
    obs.observe("generated", index=1, tool="write")
    obs.observe("explicit", index=0, tool="submit_and_evaluate")
    obs.observe("executed", index=1, tool="write", before="a", after="b", actor="editor")
    refuses(24, obs.summary)
    unknown = Observer(True)
    unknown.observe("feedback", source=3)
    need(unknown.summary()["first_delivery"] == {}, 66)
    refuses(23, unknown.observe, "input", source=3, evidence="x", raw="not_allowed")
    req = Observer(True)
    req.observe("generated", index=0, tool="write")
    req.observe("executed", index=0, tool="write", before="base", after="draft", actor="editor")
    req.observe("host", branch="active_edit")
    req.observe("handoff", tree="draft", entry="entry")
    req.observe("feedback", source=3)
    bound = boundary(examples()[0], req, forced=True, gates=(True, True, False),
                     git_parent="v3", derived_from="v1", previous_submission=3)
    need(bound["submitter"] == "host" and bound["execution_author"] == "editor" and
         bound["submit_action_tokens"] == 0 and bound["first_delivery"] == {}, 66)
    wrong = deepcopy(req)
    wrong.events[-2][1]["tree"] = "other"
    need(boundary(examples()[0], wrong, forced=True)["execution_author"] is None, 66)
    refuses(21, boundary, examples()[0], req, forced=False)
    for gates, cause in (((True, True, True), "active_edit"), ((False, True, True), "wall"),
                         ((False, False, True), "turn_limit")):
        need(trigger(True, gates=gates) == cause, 67)
    need(trigger(True) == "unknown" and trigger(False) == "explicit", 67)
    refuses(21, trigger, True, "wall", gates=(True, True, True))
    refuses(22, trigger, True, gates=(1, False, False))
    refuses(21, trigger, False, "active_edit")


def versions():
    current, old, incumbent = examples()
    need(compare(examples(), 100)["executable"]["ready_at"] == 99, 68)
    need(availability(old, 99)["status"] == "unavailable", 68)
    for field in ("tree", "entry", "artifact", "dependencies", "seed", "proof"):
        need(availability(dict(old, **{field: None}), 100)["status"] == "unknown", 68)
    for change in (dict(checked=90), dict(created=85)):
        refuses(32, availability, dict(old, **change), 100)
    for k in ("attempt", "dependencies", "seed", "tree", "cache"):
        bad = dict(old)
        bad[k] = 8 if type(old[k]) is int else "x"
        refuses(35, availability, bad, 100)
    for k in ("seed", "dependencies", "parameters", "environment", "entry", "cache"):
        changed = deepcopy(old)
        changed[k] = changed["proof"][k] = 8 if k == "seed" else "other"
        need(availability(changed, 100)["status"] == "available", 68)
        need(compare([current, changed, incumbent], 100)["executable"]["status"] == "unavailable", 68)
    for why in ("not_run", "interrupted"):
        need(availability(dict(old, proof=dict(old["proof"], result=why)), 100)["status"]
             == "unknown", 68)
    duplicate = deepcopy(old)
    duplicate["tree"] = duplicate["proof"]["tree"] = incumbent["tree"]
    need(compare([current, duplicate, incumbent], 100)["executable"]["reason"] == "duplicate", 68)
    need(latest_checked(current, [old], [], 100)["status"] == "unknown", 68)
    need(latest_checked(current, [old], [], 100, complete=True)["tree"] == old["tree"], 68)
    need(latest_checked(current, [old], [old["tree"]], 100, complete=True)["status"] == "absent", 68)
    # Identical delivered records cannot distinguish the two earlier inventories.
    def observation(log):
        last, *before = reversed(log)
        receipt = tuple(last[k] for k in ("run", "episode", "attempt", "submission", "tree", "entry", "at"))
        opportunity = latest_checked(last, before, [], 100, complete=True)
        return receipt, opportunity["status"]
    a, status_a = observation([deepcopy(current)])
    b, status_b = observation([old, current])
    need(a == b and (status_a, status_b) == ("absent", "available"), 68)
    peer = deepcopy(old)
    peer["tree"] = peer["proof"]["tree"] = "another"
    need(latest_checked(current, [old, peer], [], 100, complete=True)["status"] == "unknown", 68)
    peer["attempt"] = peer["proof"]["attempt"] = 3
    refuses(34, compare, [current, peer], 100)
    refuses(30, availability, dict(old, score=1), 100)


def static_checks(repo):
    from pin_check import source, inspect_contract, Failure, method
    trees = source(repo)
    catalog = inspect_contract(trees)
    for text, tag in catalog.items():
        need(classify_summary(True, text, catalog) == tag and
             classify_summary(False, text, catalog) == "explicit", 69)
    need(classify_summary(True, None, catalog) == "unknown", 69)
    tie = method(trees["src/session.py"], "_update_best_episode")
    comparator = next(n for n in ast.walk(tie) if isinstance(n, ast.Compare)
                      and isinstance(n.ops[0], ast.Lt))
    comparator.ops[0] = ast.LtE()
    try:
        inspect_contract(trees)
    except Failure as exc:
        need(exc.args == (17,), 69)
    else:
        raise ValueError(69)
    comparator.ops[0] = ast.Lt()
    node = method(trees["src/session.py"], "_run_edit_window")
    loop = next(x for x in node.body if isinstance(x, ast.While))
    loop.body[0], loop.body[1] = loop.body[1], loop.body[0]
    try:
        inspect_contract(trees)
    except Failure as exc:
        need(exc.args == (14,), 69)
    else:
        raise ValueError(69)
    return len(trees)


def main(args):
    need(len(args) == 0 or len(args) == 2 and args[0] == "--repo", 2)
    counts = coverage()
    check_turns()
    versions()
    counts["files"] = static_checks(Path(args[1]).resolve()) if args else 0
    return dict(code=0, **counts)


if __name__ == "__main__":
    try:
        output = main(sys.argv[1:])
    except Exception as exc:
        output = dict(code=exc.args[0] if exc.args and type(exc.args[0]) is int else 99)
    print(json.dumps(output, sort_keys=True))
    raise SystemExit(int(bool(output["code"])))

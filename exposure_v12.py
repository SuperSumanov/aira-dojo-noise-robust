"""Synthetic observations and export fragments. No log reader, reward or model calls."""
import json
import re


def require(condition, message):
    if not condition:
        raise ValueError(message)


def key(x):
    return type(x) is str and re.fullmatch(r"[A-Za-z0-9_:-]{1,96}", x)


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def distinct(rows):
    seen = {}
    for row in rows:
        require(type(row) is dict and key(row.get("run")) and key(row.get("event")), "event key")
        k = row["run"], row["event"]
        data = canonical(row)
        if k in seen:
            require(seen[k] == data, "conflicting event")
            continue
        seen[k] = data
        yield row


def exposure(events):
    """Compute past exposure and current input separately, never from training records."""
    common = {"run", "event", "order", "kind"}
    fields = {
        "delivered": {"submission", "fragment"},
        "compact": {"source", "retained"},
        "resume": {"checkpoint"},
        "action": {"snapshot", "mode", "parent", "derived_from"},
    }
    previous, visible, summaries, records = {}, {}, {}, {}
    output = []
    for row in distinct(events):
        run, event, order, kind = (row[n] for n in ("run", "event", "order", "kind"))
        require(kind in fields and set(row) == common | fields[kind], "unexpected behavior input")
        require(type(order) is int and order > previous.get(run, 0), "invalid logical order")
        previous[run] = order
        past = visible.setdefault(run, {})
        saved = summaries.setdefault(run, {})
        seen = records.setdefault(run, set())
        if kind == "delivered":
            f = row["fragment"]
            require(key(f) and key(row["submission"]), "unbound delivery")
            require(f not in past or past[f]["submission"] == row["submission"], "changed origin")
            past.setdefault(f, dict(submission=row["submission"], order=order, event=event))
        elif kind == "compact":
            source, retained = row["source"], row["retained"]
            require(type(source) is list and all(key(f) for f in source)
                    and len(set(source)) == len(source) and set(source) <= past.keys(), "compact source")
            if retained is not None:
                require(type(retained) is list and all(key(f) for f in retained)
                        and len(set(retained)) == len(retained) and set(retained) <= set(source),
                        "unproven summary")
            saved[event] = (source, retained)
        elif kind == "resume":
            require(row["checkpoint"] in seen, "unresolved checkpoint")
        else:
            require(row["mode"] in ("edit", "rollback", "default", "unfinished"), "bad mode")
            require(all(row[n] is None or key(row[n]) for n in ("parent", "derived_from")),
                    "bad ancestry")
            snap = row["snapshot"]
            current = {f: "unknown" for f in past}
            if snap is not None:
                require(type(snap) is dict and set(snap) == {"call", "complete", "direct", "summaries"}
                        and snap["call"] == event and type(snap["complete"]) is bool, "input manifest")
                direct, summary_ids = snap["direct"], snap["summaries"]
                for ids in (direct, summary_ids):
                    require(type(ids) is list and all(key(f) for f in ids)
                            and len(ids) == len(set(ids)), "bad provenance")
                require(set(direct) <= past.keys() and set(summary_ids) <= saved.keys(), "future input")
                uncertain, paraphrased = set(), set()
                for item in summary_ids:
                    source, retained = saved[item]
                    if retained is None:
                        uncertain.update(source)
                    else:
                        paraphrased.update(retained)
                for f in past:
                    current[f] = ("direct" if f in direct else
                                  "summary" if f in paraphrased else
                                  "unknown" if f in uncertain or not snap["complete"] else "absent")
            output.append(dict(run=run, call=event, first_seen={k: dict(v) for k, v in past.items()},
                               current=current, mode=row["mode"], parent=row["parent"],
                               derived_from=row["derived_from"]))
        seen.add(event)
    return output


def pair(keep=True):
    """A diagnostic detail, independent of any separately retained status."""
    events = []

    def add(event, kind, **extra):
        events.append(dict(run="demo", event=event, order=len(events)+1, kind=kind, **extra))

    def action(name, mode, direct, summaries, parent, source):
        snap = dict(call=name, complete=True, direct=direct, summaries=summaries)
        add(name, "action", mode=mode, snapshot=snap, parent=parent, derived_from=source)

    action("first", "edit", [], [], "p", "p")
    add("seen", "delivered", submission="s1", fragment="detail")
    action("second", "edit", ["detail"], [], "v1", "v1")
    retained = None if keep is None else ["detail"] if keep else []
    add("compact", "compact", source=["detail"], retained=retained)
    add("resume", "resume", checkpoint="compact")
    action("third", "rollback", [], ["compact"], "v2", "p")
    action("fourth", "default", [], ["compact"], "v3", "v3")
    add("delayed", "delivered", submission="s2", fragment="late")
    action("tail", "unfinished", ["late"], [], "v4", "v4")
    return events


IDENTITY = ("run", "episode", "attempt", "submission", "call", "prefix",
            "tokenizer", "template", "mask_version", "source", "prior")
PAYLOAD = {"positions", "ids", "mask"}


def validate_tokens(row, reference=False):
    allowed = set(IDENTITY) | PAYLOAD | (set() if reference else {"event"})
    require(set(row) == allowed, "unexpected export fields")
    require(all(key(row[k]) or (k == "prior" and row[k] is None) for k in IDENTITY),
            "missing stable identity")
    require(all(type(row[k]) is list and row[k] and all(type(x) is int and x >= 0 for x in row[k])
                for k in PAYLOAD), "invalid token arrays")
    require(len({len(row[k]) for k in PAYLOAD}) == 1 and set(row["mask"]) <= {0, 1}, "shape or mask")
    if row["source"] == "analysis":
        require(not any(row["mask"]), "analysis in loss")


def restore(reference, rows):
    """Check against an independent ordered action inventory before any row weighting."""
    calls, expected = {}, []
    for ref in reference:
        validate_tokens(ref, reference=True)
        k = ref["run"], ref["call"]
        require(k not in calls and ref["positions"] == list(range(len(ref["ids"]))), "bad reference")
        calls[k] = ref
        expected.extend((k, j) for j in ref["positions"])
    cursor = 0
    for row in distinct(rows):
        validate_tokens(row)
        k = row["run"], row["call"]
        require(k in calls, "unknown call")
        ref = calls[k]
        require(all(row[n] == ref[n] for n in IDENTITY), "changed action")
        for j, token, mask in zip(row["positions"], row["ids"], row["mask"]):
            require(cursor < len(expected) and expected[cursor] == (k, j), "gap, overlap or reorder")
            require((token, mask) == (ref["ids"][j], ref["mask"][j]), "changed token or mask")
            cursor += 1
    require(cursor == len(expected), "missing suffix")
    return [dict(run=r["run"], call=r["call"], episode=r["episode"], attempt=r["attempt"],
                 submission=r["submission"], effective=[j for j in r["positions"] if r["mask"][j]])
            for r in calls.values()]

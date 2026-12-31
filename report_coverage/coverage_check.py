"""Audit one method's declared task and repetition keys, entirely in memory."""
from dataclasses import dataclass
from math import sqrt
from statistics import mean, stdev
from sys import float_info

_TIERS = ("gold", "silver", "bronze")


@dataclass(frozen=True)
class Report:
    task: str
    repeat: str
    valid: bool
    score: float | None
    medal: str
    submitted: bool | None = None
    reported_lower: bool | None = None
    thresholds: tuple[float, float, float] | None = None


def _require(ok, name):
    if not ok:
        raise ValueError(name)


def _key(pair):
    _require(type(pair) is tuple and len(pair) == 2 and
             all(type(x) is str and x and x == x.strip() for x in pair), "key")
    return pair


def _finite(x):
    return type(x) in (int, float) and -float_info.max <= x <= float_info.max


def _inspect(row, lower):
    _require(type(row.valid) is bool and type(row.medal) is str and row.medal in _TIERS + ("none",), "outcome")
    _require(all(x is None or type(x) is bool for x in (row.submitted, row.reported_lower)), "flags")
    if row.valid:
        _require(_finite(row.score), "score")
    else:
        _require(row.score is None and row.medal == "none", "invalid submission")
    issues = []
    if row.valid and row.submitted is False:
        issues.append("valid_but_absent")
    if row.reported_lower is not None and row.reported_lower != lower:
        issues.append("direction")
    cut = row.thresholds
    if cut is not None:
        _require(type(cut) is tuple and len(cut) == 3 and all(map(_finite, cut)), "thresholds")
        _require(tuple(sorted(cut, reverse=not lower)) == cut, "threshold order")
        if row.valid:
            expected = next((tier for tier, x in zip(_TIERS, cut)
                             if (row.score <= x if lower else row.score >= x)), "none")
            if row.medal != expected:
                issues.append("medal")
    return tuple(issues)


def check(expected, observed, *, lower_is_better, missing):
    """Keep the declared cells. Choose 'failure' or 'withhold' explicitly for missing reports."""
    _require(missing in ("failure", "withhold"), "missing policy")
    keys = {}
    for pair in expected:
        _require(_key(pair) not in keys, "duplicate expected key")
        keys[pair] = None
    _require(keys and isinstance(lower_is_better, dict) and set(lower_is_better) == {k[0] for k in keys} and
             all(type(v) is bool for v in lower_is_better.values()), "directions")
    issues = {}
    for row in observed:
        _require(isinstance(row, Report), "report")
        key = _key((row.task, row.repeat))
        _require(key in keys, "unexpected key")
        _require(keys[key] is None, "duplicate report")
        flags = _inspect(row, lower_is_better[row.task])
        if flags:
            issues[key] = flags
        keys[key] = row

    def counts(rows):
        valid = sum(r is not None and r.valid for r in rows)
        absent = rows.count(None)
        return dict(expected=len(rows), valid=valid, missing=absent, invalid=len(rows)-valid-absent,
                    medals=sum(r is not None and r.medal != "none" for r in rows))

    by_task, by_repeat = {}, {}
    for (task, repeat), row in keys.items():
        by_task.setdefault(task, []).append(row)
        by_repeat.setdefault(repeat, []).append(row)
    tasks = {}
    for task, rows in by_task.items():
        scores = sorted(r.score for r in rows if r is not None and r.valid)
        middle = scores[(len(scores)-1)//2:len(scores)//2+1]
        tasks[task] = dict(counts(rows), mean=mean(scores) if scores else None,
                           median=mean(middle) if middle else None)
    repeats = {k: counts(v) for k, v in by_repeat.items()}
    total = counts(list(keys.values()))
    withheld = bool(total["missing"] and missing == "withhold")
    rates = [] if withheld else [100*v["medals"]/v["expected"] for v in repeats.values()]
    return dict(total, by_task=tasks, by_repeat=repeats, missing_policy=missing,
                missing_keys=tuple(k for k, v in keys.items() if v is None), issues=issues,
                withheld=withheld, mean_pct=mean(rates) if rates else None,
                sem_pct=stdev(rates)/sqrt(len(rates)) if len(rates) > 1 else None)

"""One prefix only. All values describe an already paid boundary or predeclared bounds."""
from math import fsum, isfinite
import re

COSTS = ("restore", "queue", "generate", "tool", "handoff", "execute", "feedback", "seal")


def example():
    return dict(run="demo", episode=1, attempt=2, order=8, event="retry",
                paid_s=40, edit_s=0, edit_wall_s=0, session_s=37, deadline=100,
                active_limit=30, wall_limit=45, session_limit=100,
                attempts_left=1, calls_left=1, calls_needed=1, retained=True,
                dependencies_match=True, in_flight=False,
                bounds=dict(zip(COSTS, (3, 5, 7, 4, 1, 20, 2, 3))))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def number(x):
    return type(x) in (int, float) and isfinite(x) and x >= 0


def assess(**point):
    """Can the stated conservative plan fit? A missing upper bound is not zero.

    This is a fixture-specific guarantee screen. Failing an upper-bound test
    does not prove every realization will miss the deadline.
    """
    expected = set(example())
    require(set(point) <= expected, "unexpected or future field")
    for k in ("run", "event"):
        require(type(point.get(k)) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", point[k]),
                "missing event identity")
    for k in ("episode", "attempt", "order"):
        require(type(point.get(k)) is int and point[k] > 0, "missing boundary")
    for k in ("attempts_left", "calls_left", "calls_needed"):
        v = point.get(k)
        require(v is None or type(v) is int and v >= int(k == "calls_needed"), "count")
    for k in ("retained", "dependencies_match", "in_flight"):
        require(point.get(k) is None or type(point[k]) is bool, "flag")
    for k in ("paid_s", "edit_s", "edit_wall_s", "session_s", "deadline", "active_limit",
              "wall_limit", "session_limit"):
        require(point.get(k) is None or number(point[k]), "clock")
    costs = point.get("bounds")
    require(costs is None or (type(costs) is dict and set(costs) <= set(COSTS)
            and all(v is None or number(v) for v in costs.values())), "cost bounds")

    def verdict(status, reason, done=None):
        return dict(status=status, reason=reason, ready_by=done,
                    margin=None if done is None else point["deadline"]-done)

    def known(*names):
        return all(point.get(n) is not None for n in names)

    if known("edit_s", "edit_wall_s"):
        require(point["edit_s"] <= point["edit_wall_s"], "active exceeds wall")
    for clock, gate, reason in (("paid_s","deadline","full"), ("session_s","session_limit","session"),
                                ("edit_s","active_limit","active"), ("edit_wall_s","wall_limit","wall")):
        if known(clock, gate) and point[clock] >= point[gate]:
            return verdict("unavailable", reason+"_expired")
    if point.get("attempts_left") == 0:
        return verdict("unavailable","no_attempt")
    if point.get("calls_left") == 0 or (known("calls_left","calls_needed") and
                                         point["calls_left"] < point["calls_needed"]):
        return verdict("unavailable","call_limit")
    if point.get("retained") is False or point.get("dependencies_match") is False:
        return verdict("unavailable","cannot_restore")
    if point.get("in_flight") is True:
        return verdict("unknown","outstanding_effect")
    if not known(*expected) or any(costs.get(k) is None for k in COSTS):
        return verdict("unknown","missing_bound_or_evidence")
    done = fsum([point["paid_s"], *costs.values()])
    # Serial full-cost clock. Native clocks gate entry only. They are not additional work.
    if done >= point["deadline"]:
        return verdict("not_guaranteed","bound_reaches_cutoff",done)
    return verdict("available","fits_declared_plan",done)


def layers(point, steps, *, turns_done, turn_limit):
    """Separate a total cost envelope from conditional in-window control reachability.

    The caller is already inside an admitted edit window. Steps are conditional plans,
    never observations of the eventual response. They start at a loop test. A step's
    increments exclude Compact from both edit clocks but charge it to gross cost.
    """
    assess(**point)  # validate field types and reject unexpected keys
    bounds = point.get("bounds")
    at, until = point.get("paid_s"), point.get("deadline")
    total = "unknown"
    if at is not None and until is not None and bounds is not None and all(
            bounds.get(k) is not None for k in COSTS):
        total = "fits" if fsum([at,*bounds.values()]) < until else "not_guaranteed"
    def result(explicit=None, host=None, reason="insufficient_evidence", calls=0):
        return dict(total=total, explicit_reachable=explicit, host_default=host, reason=reason,
                    minimum_calls=calls, actually_closed=None)
    if any(point.get(k) is None for k in ("edit_s","edit_wall_s","active_limit","wall_limit",
                                            "calls_left","attempts_left")):
        return result()
    if turns_done is None or turn_limit is None:
        return result()
    require(type(turns_done) is int and turns_done>=0 and
            type(turn_limit) is int and turn_limit>=0, "turn count")
    require(type(steps) in (list,tuple), "plan")
    if point["attempts_left"] == 0:
        return result(False,False,"no_attempt")
    used = 0
    lo = [point["edit_s"],point["edit_wall_s"]]
    hi = lo.copy()
    cap = [point["active_limit"],point["wall_limit"]]
    for i in range(len(steps)+1):
        if any(v>=t for v,t in zip(lo,cap)) or turns_done+i >= turn_limit:
            return result(False,True,"gate_before_call",used)
        if any(v>=t for v,t in zip(hi,cap)):
            return result(reason="range_straddles_gate",calls=used)
        if i==len(steps):
            return result(reason="plan_ends_before_handoff",calls=used)
        step=steps[i]
        require(type(step) is dict and set(step)=={"active","wall","compact","submit"}, "plan fields")
        require(all(type(step[k]) is bool or step[k] is None for k in ("compact","submit")), "plan flags")
        if step["compact"] is None:
            return result(reason="unknown_compaction",calls=used)
        needed=1+int(step["compact"])
        if used+needed>point["calls_left"]:
            return result(False,False,"model_cap",used)
        used+=needed
        if step["submit"] is None:
            return result(reason="unknown_action",calls=used)
        if step["submit"]:
            return result(True,False,"conditional_explicit",used)
        if step["active"] is None or step["wall"] is None:
            return result(reason="missing_step_bounds",calls=used)
        for j,k in enumerate(("active","wall")):
            interval=step[k]
            require(type(interval) in (tuple,list) and len(interval)==2 and
                    all(map(number,interval)) and interval[0]<=interval[1],"invalid interval")
            lo[j]+=interval[0]
            hi[j]+=interval[1]
        require(all(a<=b for a,b in zip(step["active"],step["wall"])), "inconsistent steps")
    raise AssertionError("unreachable")

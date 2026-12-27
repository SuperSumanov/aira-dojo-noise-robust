"""Single-check availability at one decision. Synthetic projections, no selection or IO."""
import math
import re


ATTEMPT = {"run", "episode", "attempt"}
CONTROLS = {"entry", "dependencies", "parameters", "seed", "cache", "environment"}
COMMON = ATTEMPT | CONTROLS | {"check_id", "artifact"}
CHECK = COMMON | {"tree", "created", "checked", "observed", "result"}
BOUNDS = ("ready_bound", "delivery_bound", "seal_bound")
DECISION = COMMON | set(BOUNDS) | {"decision_id", "at", "deadline", "current_tree",
                                  "retained", "restorable", "evaluated", "expires"}
LINK = ATTEMPT | {"decision_id"}


def sample():
    """One invented prior check. Every time belongs to the same local clock."""
    common = dict(run="demo", episode=1, attempt=2, check_id="check1", artifact="saved1",
                  entry="entry", dependencies="deps", parameters="p", seed=3,
                  cache="cache1", environment="env1")
    evidence = dict(common, tree="old", created=60, checked=72, observed=73,
                    result="executed_ungraded")
    decision = dict(common, decision_id="boundary1", at=90, deadline=100, current_tree="draft",
                    retained=True, restorable=True, evaluated=False, expires=110,
                    ready_bound=2, delivery_bound=6, seal_bound=1)
    return evidence, decision


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _fields(record, allowed):
    _require(type(record) is dict and record.keys() <= allowed, "unexpected field")
    for key, value in record.items():
        if value is None or key == "consumer":
            continue
        if key in {"episode", "attempt", "submission_id", "seed"}:
            ok = type(value) is int and (key == "seed" or value > 0)
        elif key in {"retained", "restorable", "evaluated"}:
            ok = type(value) is bool
        elif key in {"created", "checked", "observed", "at", "deadline", "expires",
                     "submitted_at", "recorded_at", "ready_by", *BOUNDS}:
            ok = type(value) in (int, float) and math.isfinite(value) and value >= 0
        else:
            ok = type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value)
        _require(ok, "invalid field type")


def _missing(record, fields):
    return any(record.get(k) is None for k in fields)


def prefix(evidence, decision):
    """Use one existing, already observed proof and contemporaneous upper bounds only."""
    _fields(decision, DECISION)
    _require(not _missing(decision, LINK | {"at"}), "missing decision identity")
    at = decision["at"]

    def result(status, reason, ready=None):
        return dict({k: decision[k] for k in LINK}, at=at, status=status,
                    reason=reason, ready_by=ready)

    if evidence is None:
        return result("unknown", "no_prior_check")
    _fields(evidence, CHECK)
    for key in ATTEMPT | {"check_id", "artifact"}:
        if evidence.get(key) is not None and decision.get(key) is not None:
            _require(evidence[key] == decision[key], "foreign proof")
    times = [evidence[k] for k in ("created", "checked", "observed")
             if evidence.get(k) is not None]
    _require(times == sorted(times) and all(t < at for t in times), "late or unordered proof")
    if _missing(evidence, CHECK) or _missing(decision, DECISION):
        return result("unknown", "missing_prefix_evidence")
    if evidence["result"] != "executed_ungraded":
        return result("unknown", "no_prior_execution_proof")
    if not decision["retained"] or not decision["restorable"]:
        return result("unavailable", "cannot_restore")
    if decision["evaluated"] or decision["current_tree"] == evidence["tree"]:
        return result("unavailable", "not_distinct_ungraded")
    if any(evidence[k] != decision[k] for k in CONTROLS):
        return result("unavailable", "different_controls")
    ready = at + sum(decision[k] for k in BOUNDS)
    if ready >= min(decision["deadline"], decision["expires"]):
        return result("unavailable", "too_late", ready)
    return result("available", "prior_check_only", ready)


def late_join(projection, later=None):
    """Attach a submission and optional receipt ID off-line. Delivery is not proven by IDs."""
    required = LINK | {"at", "status", "reason", "ready_by"}
    _fields(projection, required)
    _require(projection.keys() == required and not _missing(projection, LINK | {"at"}),
             "missing projection identity")
    report = dict(prefix=dict(projection), submission_id=None, receipt_id=None, consumed=None)
    if later is None:
        return report
    fields = LINK | {"submission_id", "submitted_at"}
    _fields(later, fields | {"consumer"})
    for k in LINK:
        if later.get(k) is not None:
            _require(later[k] == projection[k], "foreign submission")
    if later.get("submitted_at") is not None:
        _require(projection["at"] < later["submitted_at"], "premature submission")
    if _missing(later, fields):
        _require(later.get("consumer") is None, "orphan consumer")
        return report
    report["submission_id"] = later["submission_id"]
    receipt = later.get("consumer")
    if receipt is not None:
        keys = ATTEMPT | {"submission_id"}
        _fields(receipt, keys | {"receipt_id", "recorded_at"})
        for k in keys:
            if receipt.get(k) is not None:
                _require(receipt[k] == later[k], "foreign consumer")
        if receipt.get("recorded_at") is not None:
            _require(later["submitted_at"] < receipt["recorded_at"], "premature consumer")
        if not _missing(receipt, keys | {"receipt_id", "recorded_at"}):
            report["receipt_id"] = receipt["receipt_id"]
    return report

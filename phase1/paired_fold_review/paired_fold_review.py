"""Review prespecified lower-is-better contrasts on complete, paired folds."""

from fractions import Fraction
from math import isfinite, ulp

__all__ = ("review",)


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _items(value, size):
    _require(type(value) is tuple and len(value) == size, "SHAPE")
    return value


def _index(value, minimum):
    return type(value) is int and minimum <= value < 2**31


def _role(name):
    _require(type(name) is str and 1 <= len(name) <= 32 and name.isascii()
             and name[0].isalpha() and name.isidentifier(), "ROLE")


def _rational(value):
    _require(type(value) in (int, Fraction), "RATIONAL")
    p, q = value.numerator, value.denominator
    _require(type(p) is int and type(q) is int and q > 0
             and max(p.bit_length(), q.bit_length()) <= 128, "RANGE")
    return Fraction(p, q)


def _quantity(spec):
    """Return a center and a conservative absolute radius, both rational."""
    _require(type(spec) is tuple and len(spec) in (2, 3)
             and type(spec[0]) is str, "QUANTITY")
    if len(spec) == 2:
        _require(spec[0] == "exact", "QUANTITY")
        return _rational(spec[1]), Fraction(0)

    tag, value, error = spec
    _require(tag == "observed", "QUANTITY")
    radius = _rational(error)
    _require(radius > 0, "ERROR_BOUND")
    if type(value) is float:
        _require(isfinite(value), "FINITE")
        return Fraction(value), radius + Fraction(ulp(value))
    return _rational(value), radius


def _gate(pair):
    op, threshold = _items(pair, 2)
    _require(type(op) is str and op in (">", ">="), "OPERATOR")
    return op, _quantity(threshold)


def _plan(folds, challenger, gates):
    _require(type(folds) is tuple and 2 <= len(folds) <= 16, "FOLDS")
    counts = {}
    for pair in folds:
        fold, n = _items(pair, 2)
        _require(_index(fold, 0) and fold not in counts, "FOLD")
        _require(_index(n, 1), "COUNT")
        counts[fold] = n

    _role(challenger)
    _require(type(gates) is tuple and 1 <= len(gates) <= 16, "GATES")
    rules = {}
    for item in gates:
        other, full, deletion = _items(item, 3)
        _role(other)
        _require(other != challenger and other not in rules, "DUPLICATE_ROLE")
        rules[other] = _gate(full), _gate(deletion)
    return counts, rules


def _cells(rows, counts, roles):
    _require(type(rows) is tuple and len(rows) == len(counts) * len(roles), "COVERAGE")
    cells = {}
    for item in rows:
        fold, role, n, loss = _items(item, 4)
        _require(_index(fold, 0) and fold in counts, "FOLD")
        _role(role)
        _require(role in roles, "UNKNOWN_ROLE")
        _require(_index(n, 1) and n == counts[fold], "COUNT")
        _require((fold, role) not in cells, "DUPLICATE_CELL")
        center, radius = _quantity(loss)
        _require(center >= 0, "NEGATIVE_LOSS")
        cells[fold, role] = center, radius
    # Fixed size plus unique in-domain keys implies full Cartesian coverage.
    return cells


def _compare(center, radius, gate):
    op, (cut, uncertainty) = gate
    lo, hi = center - radius, center + radius
    left, right = cut - uncertainty, cut + uncertainty
    if lo > right:
        verdict = "pass"
    elif hi < left:
        verdict = "fail"
    elif radius == uncertainty == 0:
        # Only an exact equality reaches this branch.
        verdict = "pass" if op == ">=" else "fail"
    else:
        verdict = "uncertain"
    return {"delta": (center, lo, hi), "op": op,
            "threshold": (cut, left, right), "verdict": verdict}


def review(rows, *, folds, challenger, gates):
    """Compare each opponent minus challenger, pooled and omitting one fold.

    folds: tuple of (key, count); rows: tuple of (key, role, count, loss).
    gates: tuple of (opponent, full_gate, deletion_gate). A gate is (op, cut).
    Losses and cuts use ("exact", rational) or ("observed", center, error).
    Invalid input raises ValueError. See README for numeric and trust limits.
    """
    counts, rules = _plan(folds, challenger, gates)
    cells = _cells(rows, counts, set(rules) | {challenger})
    panels = []
    states = set()
    for omit in (None, *counts):
        kept = [f for f in counts if f != omit]
        n = sum(counts[f] for f in kept)
        comparisons = {}
        for other, (full, deletion) in rules.items():
            total = error = Fraction(0)
            for f in kept:
                x, rx = cells[f, other]
                y, ry = cells[f, challenger]
                total += counts[f] * (x - y)
                error += counts[f] * (rx + ry)
            gate = full if omit is None else deletion
            check = _compare(total / n, error / n, gate)
            comparisons[other] = check
            states.add(check["verdict"])
        panels.append({"omit": omit, "n": n, "comparisons": comparisons})

    verdict = "fail" if "fail" in states else (
        "uncertain" if "uncertain" in states else "pass"
    )
    return {"verdict": verdict, "panels": tuple(panels)}

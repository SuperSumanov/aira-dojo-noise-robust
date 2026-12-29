"""Finite-support bounds for the oracle minimum of two nonnegative losses."""

from fractions import Fraction
from math import isfinite, ulp

__all__ = ("review",)
_ZERO = Fraction(0)


def _need(ok, code):
    if not ok:
        raise ValueError(code)


def _record(item, size):
    _need(type(item) is tuple and len(item) == size, "SHAPE")
    return item


def _index(value):
    return type(value) is int and 0 <= value < 2**31


def _role(name):
    _need(type(name) is str and 1 <= len(name) <= 32 and name.isascii()
          and name[0].isalpha() and name.isidentifier(), "ROLE")


def _rational(value):
    _need(type(value) is int or type(value) is Fraction, "RATIONAL")
    p, q = value.numerator, value.denominator
    _need(type(p) is int and type(q) is int and q > 0
          and max(p.bit_length(), q.bit_length()) <= 128, "RANGE")
    return Fraction(p, q)


def _total(spec, n):
    _need(type(spec) is tuple and len(spec) in (2, 3)
          and type(spec[0]) is str, "QUANTITY")
    if len(spec) == 2:
        _need(spec[0] == "exact", "QUANTITY")
        center, radius = _rational(spec[1]), _ZERO
    else:
        tag, value, error = spec
        _need(tag == "observed", "QUANTITY")
        radius = _rational(error)
        _need(radius > 0, "ERROR_BOUND")
        if type(value) is float:
            _need(isfinite(value), "FINITE")
            center = Fraction(value)
            radius += Fraction(ulp(value))
        else:
            center = _rational(value)
    _need(center >= 0, "NEGATIVE_LOSS")
    return n * center, n * max(_ZERO, center - radius), n * (center + radius)


def _inputs(plan, roles, rows):
    _need(type(plan) is tuple and 1 <= len(plan) <= 16, "PLAN")
    _need(type(roles) is tuple and len(roles) in (2, 3), "ROLES")
    for role in roles:
        _role(role)
    _need(len(set(roles)) == len(roles), "DUPLICATE_ROLE")
    folds = {}
    for item in plan:
        key, n, t, a, b = _record(item, 5)
        _need(_index(key) and key not in folds, "FOLD")
        _need(_index(n) and n > 0 and _index(t) and t <= n, "COUNTS")
        a, b = _rational(a), _rational(b)
        _need(a >= 0 and b >= 0, "BOUNDS")
        folds[key] = (n, t, a, b)

    _need(type(rows) is tuple and len(rows) == len(folds) * len(roles), "COVERAGE")
    cells = {}
    for item in rows:
        key, role, n, spec = _record(item, 4)
        _need(_index(key) and key in folds, "FOLD")
        _role(role)
        _need(role in roles, "UNKNOWN_ROLE")
        _need(_index(n) and n == folds[key][0], "COUNTS")
        _need((key, role) not in cells, "DUPLICATE_CELL")
        cells[key, role] = _total(spec, n)
    return folds, cells


def _positive(delta, t, a, b):
    """Largest positive-part sum given the signed sum, before clipping to left."""
    if not t or not (a + b):
        return _ZERO
    k, r = divmod(delta + t * a, a + b)
    return k * b + max(_ZERO, r - a)


def review(rows, *, plan, roles):
    """Review fold means for (left, right[, challenger]), lower is better.

    Each plan item is (key, count, support_cap, negative_cap, positive_cap).
    Each row is (key, role, count, tagged_mean). See README for assumptions.
    Reject malformed or infeasible summaries with ValueError.
    """
    folds, cells = _inputs(plan, roles, rows)
    low = high = gain = candidate = _ZERO
    size = 0
    partial = False
    centers_ok = True
    for key, (n, t, a, b) in folds.items():
        x, xl, xu = cells[key, roles[0]]
        y, yl, yu = cells[key, roles[1]]
        bottom, top = -t * a, t * b
        _need(xl - yu <= top and xu - yl >= bottom, "INFEASIBLE")
        if xl - yu < bottom or xu - yl > top:
            partial = True
        if not bottom <= x - y <= top:
            centers_ok = False

        # The least jointly feasible totals minimize the oracle loss.
        x0, y0 = max(xl, yl + bottom), max(yl, xl - top)
        low += max(_ZERO, x0 - _positive(x0 - y0, t, a, b))
        high += min(xu, yu)
        # The maximum gain can occur at a different corner.
        gain += min(xu, _positive(min(xu - yl, top), t, a, b))
        if len(roles) == 3:
            candidate += cells[key, roles[2]][2]
        size += n

    margin = None if len(roles) == 2 else (low - candidate) / size
    status = "bounds_only" if margin is None else (
        "excluded" if margin > 0 else "not_certified"
    )
    return {"n": size, "oracle": (low / size, high / size),
            "gain_upper": gain / size, "margin_lower": margin, "status": status,
            "partial": partial, "centers_feasible": centers_ok}

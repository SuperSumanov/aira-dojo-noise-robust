"""Sufficient improvement bounds for a fixed probability mixture from aggregate intervals."""
from decimal import Context, Decimal, ROUND_HALF_EVEN
from fractions import Fraction
from typing import NamedTuple


class Certificate(NamedTuple):
    lower: Fraction
    status: str


def _need(condition):
    if not condition:
        raise ValueError("Invalid fields or inconsistent aggregate bounds")


def _number(value):
    _need(type(value) in (int, Fraction, Decimal))
    if type(value) is Decimal:
        _need(value.is_finite())
    return Fraction(value)


def _rows(data, width):
    _need(type(data) in (tuple, list) and data)
    for row in data:
        _need(type(row) in (tuple, list) and len(row) == width)
        yield row


def _log(value):
    """Enclose log of a positive rational by subtracting two outward intervals."""
    _need(value > 0)
    ctx = Context(prec=80, rounding=ROUND_HALF_EVEN, traps=[])

    def bounds(integer):
        if integer == 1:
            return Fraction(0), Fraction(0)
        x = ctx.ln(Decimal(integer))
        _need(x.is_finite())
        return Fraction(ctx.next_minus(x)), Fraction(ctx.next_plus(x))

    a, b = bounds(value.numerator)
    c, d = bounds(value.denominator)
    return a - d, b - c


def _count_range(t, low, high, ranges):
    """Necessary integer count range for group 1 from one interval sum."""
    (a, b), (c, d) = ranges
    start, end = 0, t
    # For each inequality (slope * count <= rhs), round away from exclusion.
    for slope, rhs in ((c - a, high - t*a), (b - d, t*b - low)):
        if slope > 0:
            end = min(end, rhs // slope)
        elif slope < 0:
            start = max(start, -((-rhs) // slope))
        else:
            _need(rhs >= 0)
    _need(start <= end)
    return start, end


def certify(*, weight, support, folds, slopes, capacity_weight, threshold=0):
    """Return a lower bound on mean loss(A) - loss((1-u)A + uB).

    Support rows contain (ratio_lo, ratio_hi, v_lo, v_hi, group).
    Fold rows contain (n, t, D_lo, D_hi, W_lo, W_hi). Slope rows contain (p, r).
    D sums log ratios, W sums v over t terms. Bounds are closed.
    Guarantees require feasible inputs covering all terms. See README.md.
    """
    u, lam, target = map(_number, (weight, capacity_weight, threshold))
    _need(0 < u < 1 and lam >= 0)
    groups = [[], []]
    for lo, hi, vl, vh, group in _rows(support, 5):
        lo, hi, vl, vh = map(_number, (lo, hi, vl, vh))
        _need(0 < lo <= hi and vl <= vh and type(group) is int and group in (0, 1))
        groups[group].append((_log(lo)[0], _log(hi)[1], vl, vh, _log(1-u+u*lo)[0]))

    # A sole group needs no integer correction.
    if not all(groups):
        groups = [groups[0] or groups[1]] * 2

    def spans(a, b):
        return [(min(a*x[0] + b*x[2] for x in g),
                 max(a*x[1] + b*x[3] for x in g)) for g in groups]

    xs, vs, caps = spans(1, 0), spans(0, 1), spans(1, lam)
    planes, tangents = [], []
    for p, r in _rows(slopes, 2):
        p, r = _number(p), _number(r)
        _need(p >= 0 and r >= 0)
        b0, b1 = (min(y-p*xh-r*vh for _, xh, _, vh, y in g) for g in groups)
        planes.append((p, r, b0, min(0, b1-b0)))
        if 0 < p < 1:
            intercept = p*_log(u/p)[0] + (1-p)*_log((1-u)/(1-p))[0]
            tangents.append((p, intercept))

    total, size = Fraction(0), 0
    for n, t, dl, dh, wl, wh in _rows(folds, 6):
        _need(type(n) is int and type(t) is int and 0 <= t <= n and n > 0)
        dl, dh, wl, wh = map(_number, (dl, dh, wl, wh))
        _need(dl <= dh and wl <= wh)
        size += n
        if t == 0:
            _need(dl <= 0 <= dh and wl <= 0 <= wh)
            continue
        ranges = (_count_range(t, dl, dh, xs), _count_range(t, wl, wh, vs),
                  _count_range(t, dl+lam*wl, dh+lam*wh, caps))
        _need(max(a for a, _ in ranges) <= min(b for _, b in ranges))
        qmax = ranges[2][1] if caps[1][1] < caps[0][1] else t
        best = max(p*dl + r*wl + t*b0 + correction*qmax
                   for p, r, b0, correction in planes)
        for p, intercept in tangents:
            best = max(best, p*dl + t*intercept)
        total += best

    lower = total / size
    return Certificate(lower, "guaranteed" if lower > target else "unknown")

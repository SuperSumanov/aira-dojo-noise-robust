"""R01/CHOICE aggregate review; no files, scores, model objects or execution hooks.

A trusted caller must first certify the sealed run and its numerical contract.
All output triples are (nominal, lower, upper) Fractions, not rowwise replays.
"""
from fractions import Fraction as F
from math import isfinite

__all__ = ("review",)
_ARMS = "ABCDE"
_SIZES = (179, 178, 178, 178, 178)
_ZERO = F(0)
_ETA = F(1, 2**40)
_CAP = F(36043653389120, 10**12)  # outward bound for 52 ln(2) plus rounding
_SIX = sum(F((-1)**(k + 1), k * 100**k) for k in range(1, 7))
_GATE = (_SIX - _ETA, _SIX + F(1, 7 * 100**7) + _ETA)


def _cell(value, digits):
    if digits is None:
        if type(value) is not float or not isfinite(value) or not 0 <= value <= 37:
            return None
        x, unit = F.from_float(value), _ZERO
    else:
        if type(value) is not str or len(value) not in (digits + 2, digits + 3):
            return None
        whole, _, tail = value.partition(".")
        if (not value.isascii() or not whole.isdecimal() or not tail.isdecimal()
                or len(tail) != digits or (len(whole) == 2 and whole[0] == "0")):
            return None
        unit = F(1, 10**digits)
        x = int(whole + tail) * unit
    if x - unit > _CAP:
        return None
    return x, max(_ZERO, x - unit - _ETA), x + unit + _ETA


def _judge(band, full):
    _, lo, hi = band
    if full:
        if lo >= _GATE[1]:
            return "pass"
        if hi < _GATE[0]:
            return "fail"
    else:
        if lo > 0:
            return "pass"
        if hi <= 0:
            return "fail"
    return "uncertain"


def _joint(verdicts):
    if "fail" in verdicts:
        return "fail"
    return "uncertain" if "uncertain" in verdicts else "pass"


def _describe(xs):
    mean = sum(xs) / 5
    return dict(mean=mean, median=sorted(xs)[2],
                sample_variance=sum((x - mean)**2 for x in xs) / 4)


def _regret(row, arm):
    # Do not treat the same cell twice as independently uncertain.
    x, lo, hi = row[arm]
    other = [row[b] for b in _ARMS if b != arm]
    return (max(_ZERO, x - min(t[0] for t in other)),
            max(_ZERO, lo - min(t[2] for t in other)),
            max(_ZERO, hi - min(t[1] for t in other)))

def _panel(table, omit):
    folds = [f for f in range(5) if f != omit]
    n = sum(_SIZES[f] for f in folds)

    def pooled(bands):
        return tuple(sum(_SIZES[f] * bands[f][i] for f in folds) / n
                     for i in range(3))

    losses = {a: pooled([row[a] for row in table]) for a in _ARMS}
    base, low_b, high_b = losses["B"]
    contrasts = {}
    for a in "ACDE":
        x, lo, hi = losses[a]
        band = (x - base, lo - high_b - _ETA, hi - low_b + _ETA)
        contrasts[a] = dict(delta=band, verdict=_judge(band, omit is None))

    regrets = [pooled([_regret(row, a) for row in table]) for a in _ARMS]
    oracle = tuple(min(column) for column in zip(*regrets))
    return dict(omit=omit, n=n, losses=losses, contrasts=contrasts,
                headroom=oracle, space_gate=_judge(oracle, omit is None))


def review(rows, *, digits=None):
    """Use exactly 25 (fold, arm, n, loss) tuples, no additional metadata.

    Loss is native float or fixed ASCII decimal with known error <= 1 last unit.
    The first panel is pooled, then omit folds 0..4. Lower losses are better.
    A positive contrast favors B. Space is a necessary condition only.
    """
    if digits is not None and (type(digits) is not int or not 1 <= digits <= 17):
        return {"error": "PRECISION"}
    if type(rows) is not tuple or len(rows) != 25:
        return {"error": "COVERAGE"}
    table = [{} for _ in _SIZES]
    for item in rows:
        if type(item) is not tuple or len(item) != 4:
            return {"error": "SHAPE"}
        f, a, n, loss = item
        if type(f) is not int or not 0 <= f < 5:
            return {"error": "FOLD"}
        if type(a) is not str or len(a) != 1 or a not in _ARMS:
            return {"error": "ARM"}
        if type(n) is not int or n != _SIZES[f]:
            return {"error": "COUNT"}
        if a in table[f]:
            return {"error": "DUPLICATE"}
        cell = _cell(loss, digits)
        if cell is None:
            return {"error": "LOSS"}
        table[f][a] = cell

    # With 25 distinct valid keys the 5x5 Cartesian product is complete.
    panels = tuple(_panel(table, omit) for omit in (None, 0, 1, 2, 3, 4))
    main = _joint([c["verdict"] for panel in panels
                   for c in panel["contrasts"].values()])
    room = _joint([panel["space_gate"] for panel in panels])
    stats = {a: _describe([row[a][0] for row in table]) for a in _ARMS}
    deltas = {a: _describe([row[a][0] - row["B"][0] for row in table])
              for a in "ACDE"}
    return dict(main=main, choice={"pass": "oracle_only", "fail": "no_room",
                                  "uncertain": "uncertain"}[room],
                panels=panels, threshold=_GATE, fold_stats=stats, delta_stats=deltas)

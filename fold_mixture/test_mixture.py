"""Handmade finite-support checks. No input files, model or network."""
from decimal import Decimal as D, localcontext
from fractions import Fraction as F
import importlib.util
from itertools import product
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("mixture", Path(__file__).with_name("mixture.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

HALF = F(1, 2)
PAIR = [(HALF, HALF, 0, 0, 1), (2, 2, 0, 0, 0)]
NARROW = (2, 2, D("-0.8"), D("0.8"), 0, 0)
WIDE = (2, 2, D("-1.4"), D("1.4"), 0, 0)


def run(**kwargs):
    options = dict(weight=HALF, support=PAIR, folds=[NARROW],
                   slopes=[(0, 0)], capacity_weight=0)
    return m.certify(**(options | kwargs))


class TestMixture(unittest.TestCase):
    def test_same_summary_opposite_signs(self):
        # Two copies of either endpoint meet exactly the same loose constraints.
        for ratio, positive in ((D("0.5"), False), (D(2), True)):
            self.assertTrue(WIDE[2] <= 2*ratio.ln() <= WIDE[3])
            self.assertEqual(((1+ratio)/2).ln() > 0, positive)
        self.assertEqual(run(folds=[WIDE]).status, "unknown")

    def test_integer_bound_and_order(self):
        got = run()
        self.assertEqual(got.status, "guaranteed")
        self.assertEqual(got, run(support=PAIR[::-1]))
        self.assertTrue(F(58, 1000) < got.lower < F(60, 1000))
        self.assertEqual(run(threshold=got.lower).status, "unknown")
        self.assertEqual(run(threshold=got.lower - F(1, 10**30)).status, "guaranteed")

    def test_integer_equality_rounding(self):
        spans = [(F(1), F(1)), (F(0), F(0))]
        tiny = F(1, 10**90)
        self.assertEqual(m._count_range(2, F(1), F(1), spans), (1, 1))
        self.assertEqual(m._count_range(2, 1+tiny, F(2), spans), (0, 0))
        self.assertEqual(m._count_range(2, F(0), 1-tiny, spans), (2, 2))
        self.assertRaises(ValueError, m._count_range, 2, 1-tiny, 1-tiny, spans)

    def test_auxiliary_interval(self):
        args = dict(support=[PAIR[0], (2, 2, 2, 2, 0)], folds=[(*WIDE[:4], 2, 2)])
        self.assertEqual(run(**args).status, "unknown")
        self.assertEqual(run(capacity_weight=1, **args).status, "guaranteed")
        self.assertEqual(run(capacity_weight=1, support=args["support"],
                             folds=[(*WIDE[:4], 0, 4)]).status, "unknown")

    def test_zero_terms_and_weighted_pool(self):
        empty = (5, 0, -1, 0, 0, 1)
        self.assertEqual(run(folds=[empty]), (F(0), "unknown"))
        self.assertEqual(run(folds=[NARROW, empty]).lower, run().lower * 2/7)
        self.assertEqual(run(folds=[empty, NARROW]), run(folds=[NARROW, empty]))

    def test_ties_one_group_and_repeated_cells(self):
        # A tied group with equal probabilities in both distributions.
        zero = (3, 3, 0, 0, 3, 3)
        tied = (1, 1, 1, 1, 1)
        self.assertEqual(run(support=[tied, tied], folds=[zero]), (F(0), "unknown"))
        self.assertEqual(run(support=[tied, (*tied[:4], 0)], folds=[zero]), (F(0), "unknown"))
        self.assertEqual(run(support=[PAIR[1]], folds=[(1, 1, 0, 1, 0, 0)]).status,
                         "guaranteed")

    def test_ratio_interval_endpoints(self):
        support = [(HALF, 2, -1, 1, 0)]
        for ratio in (D("0.5"), D(2)):
            center = ratio.ln()
            got = run(support=support, folds=[(1, 1, center-D("1e-20"), center+D("1e-20"), -1, 1)],
                      slopes=[(HALF, 0)])
            self.assertLessEqual(got.lower, F(((1+ratio)/2).ln()) + F(1, 10**24))

    def test_exhaustive_small_panels(self):
        # Compare to direct products. The exact log of the product is an independent oracle.
        cells = [(F(1, 3), 2, 1), (F(4, 3), -1, 0), (F(5, 2), 1, 0)]
        support = [(r, r, v, v, g) for r, v, g in cells]
        with localcontext() as ctx:
            ctx.prec = 110
            for panel in product(cells, repeat=3):
                for weight in (F(1, 4), F(2, 3)):
                    ratio = mixed = F(1)
                    for r, _, _ in panel:
                        ratio *= r
                        mixed *= 1-weight+weight*r
                    span = (D(ratio.numerator)/D(ratio.denominator)).ln()
                    exact = (D(mixed.numerator)/D(mixed.denominator)).ln()/4
                    w = sum(v for _, v, _ in panel)
                    e = D("1e-22")
                    got = run(weight=weight, support=support, capacity_weight=F(1, 3),
                              slopes=[(0, 0), (weight, 0), (F(3, 4), F(2, 5))],
                              folds=[(4, 3, span-e, span+e, w, w)])
                    self.assertLessEqual(got.lower, F(exact) + F(1, 10**100))
                    if got.status == "guaranteed":
                        self.assertGreater(exact, 0)

    def test_invalid_inputs(self):
        for change in (dict(weight=0), dict(weight=1), dict(weight=0.5),
                       dict(capacity_weight=-1), dict(slopes=[(-1, 0)]),
                       dict(slopes=[(0, -1)]), dict(slopes=[]), dict(threshold=D("NaN")),
                       dict(support=[]), dict(support=[(0, 1, 1, 1, 0)]),
                       dict(support=[(1, 1, 0, 0, True)]), dict(support=[(2, 1, 0, 0, 1)]),
                       dict(folds=[]), dict(folds=[(0, 0, 0, 0, 0, 0)]),
                       dict(folds=[(1, 2, 0, 0, 0, 0)]), dict(folds=[(1, 0, 1, 1, 0, 0)]),
                       dict(folds=[(1, 1, 0, 0, 0, 0)]), dict(folds=[(2, 1, 9, 10, 0, 0)]),
                       dict(folds=[(1, 1, 1, -1, 0, 0)]), dict(folds=[(1, 1, -1, 1, 0)])):
            with self.subTest(fields=tuple(change)), self.assertRaises(ValueError):
                run(**change)


if __name__ == "__main__":
    unittest.main()

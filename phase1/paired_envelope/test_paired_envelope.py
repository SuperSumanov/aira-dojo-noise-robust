"""Synthetic totals and an independent, bounded integer reference."""

from fractions import Fraction as Q
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paired_envelope import review


def exact(value):
    return ("exact", value)


def observed(value, error):
    return ("observed", value, error)


def one(x, y, *, n=4, t=3, a=1, b=1, third=None):
    cells = ((8, "left", n, x), (8, "right", n, y))
    roles = ("left", "right")
    if third is not None:
        cells += ((8, "other", n, third),)
        roles += ("other",)
    return review(cells, plan=((8, n, t, a, b),), roles=roles)


class EnvelopeTests(unittest.TestCase):
    def test_integer_and_strict_exclusion(self):
        result = one(exact(1), exact(1), third=exact(Q(2, 3)))
        self.assertEqual(result, {
            "n": 4, "oracle": (Q(3, 4), Q(1)), "gain_upper": Q(1, 4),
            "margin_lower": Q(1, 12), "status": "excluded",
            "partial": False, "centers_feasible": True,
        })
        for third in (exact(Q(3, 4)), observed(Q(2, 3), Q(1, 12))):
            result = one(exact(1), exact(1), third=third)
            self.assertEqual(result["margin_lower"], 0)
            self.assertEqual(result["status"], "not_certified")

    def test_keep_folds_separate(self):
        plan = ((1, 2, 1, 1, 1), (5, 3, 1, 1, 1))
        roles = ("ink", "lime")
        rows = ((5, "lime", 3, exact(2)), (1, "ink", 2, exact(1)),
                (5, "ink", 3, exact(2)), (1, "lime", 2, exact(1)))
        result = review(rows, roles=roles, plan=plan)
        self.assertEqual(result["oracle"], (Q(8, 5), Q(8, 5)))
        self.assertEqual(result["gain_upper"], 0)
        self.assertIsNone(result["margin_lower"])
        self.assertEqual(result["status"], "bounds_only")
        pooled = one(exact(Q(8, 5)), exact(Q(8, 5)), n=5, t=2)
        self.assertEqual(pooled["gain_upper"], Q(1, 5))

    def test_zero_one_sided_and_nonnegative_cap(self):
        for kw in ({"t": 0}, {"a": 0, "b": 0}):
            self.assertEqual(one(exact(2), exact(2), **kw)["oracle"], (2, 2))
        left = one(exact(1), exact(Q(1, 4)), a=0)
        right = one(exact(Q(1, 4)), exact(1), b=0)
        self.assertEqual(left["gain_upper"], Q(3, 4))
        self.assertEqual(right["gain_upper"], 0)
        clipped = one(exact(Q(1, 8)), exact(Q(1, 8)))
        self.assertEqual(clipped["gain_upper"], Q(1, 8))
        self.assertEqual(clipped["oracle"], (0, Q(1, 8)))

    def test_partly_feasible(self):
        for x, y in ((observed(Q(1, 2), Q(3, 4)), exact(2)),
                     (exact(2), observed(Q(1, 2), Q(3, 4)))):
            result = one(x, y, n=1, t=1)
            self.assertTrue(result["partial"])
            self.assertFalse(result["centers_feasible"])
            self.assertEqual(result["oracle"], (1, Q(5, 4)))
        result = one(observed(1, Q(1, 2)), exact(Q(1, 4)), n=1, t=1)
        self.assertTrue(result["partial"])
        self.assertTrue(result["centers_feasible"])
        self.assertEqual(result["gain_upper"], 1)
        self.assertEqual(result["oracle"], (Q(1, 4), Q(1, 4)))

    def test_shared_total_and_float_allowance(self):
        # All differences are nonnegative: the right total fixes the oracle.
        result = one(observed(1, Q(1, 4)), exact(Q(1, 2)), t=4, a=0,
                     third=exact(Q(2, 5)))
        self.assertFalse(result["partial"])
        self.assertEqual(result["gain_upper"], Q(3, 4))
        self.assertEqual(result["margin_lower"], Q(1, 10))
        err = Q(1, 2**100)
        result = one(exact(5), exact(5), third=observed(4.0, err), t=0)
        self.assertEqual(result["margin_lower"], 1 - err - Q(1, 2**50))

    def test_no_feasible_sum(self):
        for x, y, t in ((exact(0), exact(1), 0), (exact(1), exact(0), 3),
                        (observed(0, Q(1, 8)), exact(1), 3)):
            with self.assertRaisesRegex(ValueError, "INFEASIBLE"):
                one(x, y, t=t)

    def test_bounded_rational_grid(self):
        # At most 285 calls; the reference checks at most five splits per call.
        checked = 0
        for t in range(5):
            for neg in (0, 1, 3):
                for pos in (0, 1, 3):
                    a, b = Q(neg, 2), Q(pos, 2)
                    for k in range(-t * neg, t * pos + 1):
                        delta = Q(k, 2)
                        x, y = 8 + max(0, delta), 8 + max(0, -delta)
                        bound = max(min(j * b, delta + (t - j) * a)
                                    for j in range(t + 1))
                        result = one(exact(Q(x, 4)), exact(Q(y, 4)), t=t, a=a, b=b)
                        self.assertEqual(result["gain_upper"], bound / 4)
                        self.assertEqual(result["oracle"], ((x - bound) / 4, 2))
                        checked += 1
        self.assertEqual(checked, 285)

    def test_large_count(self):
        n = 2**31 - 1
        result = one(exact(1), exact(1), n=n, t=n)
        self.assertEqual(result["gain_upper"], Q(n // 2, n))
        self.assertEqual(result["oracle"], (Q(n // 2 + 1, n), 1))

    def test_reject_axes(self):
        plan = ((3, 4, 1, 1, 1),)
        roles = ("one", "two")
        rows = ((3, "one", 4, exact(1)), (3, "two", 4, exact(1)))
        for bad in ((), plan * 2, plan * 17, list(plan), ((True, 4, 1, 1, 1),),
                    ((3, 0, 0, 1, 1),), ((3, 4, 5, 1, 1),),
                    ((3, 4, False, 1, 1),), ((3, 4, 1, -1, 1),),
                    ((3, 4, 1, 1, 1.0),), ((3, 2**31, 0, 0, 0),)):
            with self.assertRaises(ValueError):
                review(rows, plan=bad, roles=roles)
        for bad in (("one",), ("one", "one"), ("one", " two"), ("one", 2)):
            with self.assertRaises(ValueError):
                review(rows, plan=plan, roles=bad)
        for bad in (rows[:1], rows[:1] * 2, list(rows), ((3, "one", 4),) + rows[1:],
                    ((3.0, "one", 4, exact(1)),) + rows[1:],
                    ((3, "one", 4.0, exact(1)),) + rows[1:],
                    ((3, "bad", 4, exact(1)),) + rows[1:]):
            with self.assertRaises(ValueError):
                review(bad, plan=plan, roles=roles)

    def test_reject_numbers(self):
        for bad in (True, exact(False), exact(-1), exact(2.0), exact(2**128),
                    exact(Q(1, 2**128)), ("exact", 0, 1), ("unknown", 1),
                    observed(1, 0), observed(1, -1), observed(1, 0.01),
                    observed("1", 1), observed(float("nan"), 1),
                    observed(float("inf"), 1), observed(0, True)):
            with self.assertRaises(ValueError):
                one(exact(1), exact(1), third=bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)

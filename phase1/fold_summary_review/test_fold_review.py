"""Independent arithmetic fixtures. Run with Python 3.12 and the standard library."""
from fractions import Fraction as F
from math import log
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fold_review import review

SIZES = (179, 178, 178, 178, 178)
ARMS = "ABCDE"


def cells(value):
    return tuple((f, a, n, value(f, a)) for f, n in enumerate(SIZES) for a in ARMS)


class FoldReviewTests(unittest.TestCase):
    def test_fixed_advantage_no_oracle_space(self):
        rows = cells(lambda f, a: 0.5 if a == "B" else 1.0)
        result = review(rows)
        self.assertEqual((result["main"], result["choice"]), ("pass", "no_room"))
        for panel in result["panels"]:
            # The same B cell is both the winner and the comparator.
            self.assertEqual(panel["headroom"], (0, 0, 0))
            for x in "ACDE":
                item = panel["contrasts"][x]
                self.assertEqual(item["delta"][0], F(1, 2))
                self.assertEqual(item["verdict"], "pass")

    def test_unit_columns_reweight_every_panel(self):
        # Each column has a zero in one different fold, and ones elsewhere.
        rows = cells(lambda f, a: float(f != ARMS.index(a)))
        result = review(rows)
        self.assertEqual(result, review(rows[::-1]))
        self.assertEqual((result["main"], result["choice"]), ("fail", "oracle_only"))
        self.assertEqual(result["fold_stats"]["A"],
                         dict(mean=F(4, 5), median=1, sample_variance=F(1, 5)))
        self.assertEqual(result["delta_stats"]["A"],
                         dict(mean=0, median=0, sample_variance=F(1, 2)))
        for panel, omit in zip(result["panels"], (None, 0, 1, 2, 3, 4), strict=True):
            n = 891 if omit is None else (712 if omit == 0 else 713)
            self.assertEqual((panel["omit"], panel["n"]), (omit, n))
            # Direct sums of retained counts, independent of the regret calculation.
            sums = {a: sum(size for f, arm, size, val in rows
                           if arm == a and f != omit and val == 1.0) for a in ARMS}
            for a in ARMS:
                self.assertEqual(panel["losses"][a][0], F(sums[a], n))
            for a in "ACDE":
                point, lower, upper = panel["contrasts"][a]["delta"]
                self.assertEqual(point, F(sums[a] - sums["B"], n))
                self.assertLessEqual(lower, point)
                self.assertLessEqual(point, upper)
            best = F(min(sums.values()), n)
            point, lower, upper = panel["headroom"]
            self.assertEqual(point, best)  # each retained row has minimum zero
            self.assertLessEqual(lower, best)
            self.assertLessEqual(best, upper)
            self.assertEqual(panel["space_gate"], "pass")

    def test_strict_deletion(self):
        def run(other):
            def value(f, a):
                if a == "B":
                    return 0.5
                return other if a == "A" and f != 0 else 1.0
            return review(cells(value))

        for other, outcome in ((0.49, "fail"), (0.5, "uncertain"), (0.51, "pass")):
            result = run(other)
            full, drop_first = result["panels"][:2]
            self.assertEqual(full["contrasts"]["A"]["verdict"], "pass")
            self.assertEqual(drop_first["contrasts"]["A"]["verdict"], outcome)
            self.assertEqual(result["main"], outcome)

    def test_threshold_and_display_uncertainty(self):
        for shift, expected in ((-0.001, "fail"), (0.0, "uncertain"), (0.001, "pass")):
            delta = log(1.01) + shift
            result = review(cells(lambda f, a: 0.5 if a == "B" else 0.5 + delta))
            self.assertEqual(result["main"], expected)
        rounded = review(cells(lambda f, a: "1.00"), digits=2)
        self.assertEqual((rounded["main"], rounded["choice"]), ("uncertain", "uncertain"))
        point, lower, upper = rounded["panels"][0]["headroom"]
        self.assertEqual((point, lower), (0, 0))
        self.assertGreater(upper, F(1, 100))

    def test_rejections(self):
        rows = cells(lambda f, a: 1.0)
        for data, reason in ((rows[1:], "COVERAGE"), (rows + rows[:1], "COVERAGE"),
                             (rows[1:] + rows[1:2], "DUPLICATE"), (list(rows), "COVERAGE")):
            self.assertEqual(review(data), {"error": reason})
        for item, reason in (((True, "A", 179, 1.0), "FOLD"), ((0, "Z", 179, 1.0), "ARM"),
                             ((0, "A", 178, 1.0), "COUNT"), (list(rows[0]), "SHAPE")):
            self.assertEqual(review((item,) + rows[1:]), {"error": reason})
        for value in (False, 0, "1", float("inf"), float("nan"), -0.1, 37.0):
            self.assertEqual(review(cells(lambda f, a: value)), {"error": "LOSS"})
        for digits in (False, 0, 18, 10**40):
            self.assertEqual(review(rows, digits=digits), {"error": "PRECISION"})
        for value in ("1.0", "00.01", "1e-2", "1." + "0" * 512):
            self.assertEqual(review(cells(lambda f, a: value), digits=2), {"error": "LOSS"})


if __name__ == "__main__":
    unittest.main(testRunner=unittest.TextTestRunner(stream=sys.stdout))

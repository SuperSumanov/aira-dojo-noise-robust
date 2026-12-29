"""Hand-computed arithmetic checks; no external inputs."""

from fractions import Fraction as Q
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paired_fold_review import review


def exact(x):
    return ("exact", x)


def observed(x, error):
    return ("observed", x, error)


FOLDS = ((2, 2), (9, 3), (17, 1))
ROWS = (
    (2, "cyan", 2, exact(4)), (2, "plum", 2, exact(5)), (2, "rust", 2, exact(6)),
    (9, "cyan", 3, exact(1)), (9, "plum", 3, exact(3)), (9, "rust", 3, exact(2)),
    (17, "cyan", 1, exact(3)), (17, "plum", 1, exact(2)), (17, "rust", 1, exact(6)),
)
GATES = (
    ("plum", (">=", exact(Q(7, 6))), (">=", exact(Q(1, 3)))),
    ("rust", (">", exact(Q(3, 2))), (">", exact(1))),
)


def check(rows=ROWS, folds=FOLDS, challenger="cyan", gates=GATES):
    return review(rows, folds=folds, challenger=challenger, gates=gates)


class PairedTests(unittest.TestCase):
    def test_weighted_and_deleted(self):
        result = check(ROWS[::-1])
        self.assertEqual(result["verdict"], "pass")
        panels = result["panels"]
        self.assertEqual([(p["omit"], p["n"]) for p in panels],
                         [(None, 6), (2, 4), (9, 3), (17, 5)])
        # Unweighted fold differences are (1, 2, -1) and (2, 1, 3).
        for name, expected in (
            ("plum", (Q(7, 6), Q(5, 4), Q(1, 3), Q(8, 5))),
            ("rust", (Q(5, 3), Q(3, 2), Q(7, 3), Q(7, 5))),
        ):
            for p, value in zip(panels, expected, strict=True):
                cell = p["comparisons"][name]
                self.assertEqual(cell["delta"], (value, value, value))
                self.assertEqual(cell["verdict"], "pass")

    def test_exact_boundary_per_gate(self):
        name, full, deleted = GATES[0]
        for first, last, index in (
            ((">", full[1]), deleted, 0),
            (full, (">", deleted[1]), 2),
        ):
            result = check(gates=((name, first, last), GATES[1]))
            self.assertEqual(result["verdict"], "fail")
            cell = result["panels"][index]["comparisons"][name]
            self.assertEqual(cell["verdict"], "fail")

    def test_weighted_uncertainty(self):
        rows = ((2, "cyan", 2, observed(4, Q(1, 8))),
                (2, "plum", 2, observed(5, Q(1, 4)))) + ROWS[2:]
        result = check(rows)
        self.assertEqual(result["verdict"], "uncertain")
        cells = [p["comparisons"]["plum"] for p in result["panels"]]
        self.assertEqual(cells[0]["delta"], (Q(7, 6), Q(25, 24), Q(31, 24)))
        self.assertEqual(cells[0]["verdict"], "uncertain")
        self.assertEqual(cells[1]["verdict"], "pass")
        self.assertEqual(cells[2]["verdict"], "uncertain")
        self.assertEqual(cells[3]["verdict"], "pass")

    def test_threshold_touch_and_failure_priority(self):
        first = ("plum", (">=", observed(1, Q(1, 6))), GATES[0][2])
        result = check(gates=(first, GATES[1]))
        full = result["panels"][0]["comparisons"]["plum"]
        self.assertEqual(full["threshold"], (1, Q(5, 6), Q(7, 6)))
        self.assertEqual(result["verdict"], "uncertain")
        second = ("rust", (">", exact(2)), GATES[1][2])
        self.assertEqual(check(gates=(first, second))["verdict"], "fail")

    def test_float_allowance(self):
        err = Q(1, 2**100)
        rows = ((2, "cyan", 2, observed(4.0, err)),) + ROWS[1:]
        result = check(rows)
        full = result["panels"][0]["comparisons"]["plum"]
        gap = (err + Q(1, 2**50)) / 3
        self.assertEqual(full["delta"], (Q(7, 6), Q(7, 6) - gap, Q(7, 6) + gap))
        self.assertEqual(result["verdict"], "uncertain")

    def test_reject_wrong_axes(self):
        for bad in (
            {"folds": ((2, 2),)}, {"folds": ((2, 2), (2, 1))},
            {"folds": ((False, 2), (9, 3), (17, 1))},
            {"folds": ((2, 0), (9, 3), (17, 1))},
            {"challenger": "plum"}, {"challenger": " cyan"},
            {"gates": (GATES[0], GATES[0])}, {"gates": ()},
            {"rows": ROWS[:-1]}, {"rows": ROWS[:-1] + ROWS[:1]},
            {"rows": list(ROWS)},
        ):
            with self.subTest(field=next(iter(bad))):
                with self.assertRaises(ValueError):
                    check(**bad)

    def test_reject_bad_keys_or_quantities(self):
        for row in (
            (4, "cyan", 2, exact(4)), (2.0, "cyan", 2, exact(4)),
            (2, "other", 2, exact(4)), (2, "cyan", 1, exact(4)),
            (2, "cyan", 2.0, exact(4)), (2, "cyan", 2),
        ):
            with self.assertRaises(ValueError):
                check((row,) + ROWS[1:])
        for bad in (
            exact(True), exact(4.0), exact(-1), exact(2**128), exact("4"),
            observed(4, 0), observed(4, -1), observed(4, True),
            observed(float("nan"), 1), observed(float("inf"), 1),
            observed(4, Q(1, 2**128)), ("exact", 4, 0), 4,
        ):
            with self.assertRaises(ValueError):
                check(((2, "cyan", 2, bad),) + ROWS[1:])
        for gate in (("<", exact(1)), (">", observed(float("-inf"), 1)),
                     (">=", exact(False)), (">", 0.0)):
            with self.assertRaises(ValueError):
                check(gates=(("plum", gate, GATES[0][2]), GATES[1]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

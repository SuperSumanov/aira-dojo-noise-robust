"""Hand-built examples only."""
import unittest
from dataclasses import replace
from sys import float_info

from coverage_check import check, Report


class TestCoverage(unittest.TestCase):
    cells = [("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")]
    direction = {"a": True, "b": False}
    a = Report("a", "x", True, 0, "gold", thresholds=(0, 0, 1))
    b = Report("b", "x", True, 1, "silver", thresholds=(2, 1, 0))
    invalid = Report("b", "y", False, None, "none", submitted=True)

    def run_check(self, items, policy="failure"):
        return check(self.cells, items, lower_is_better=self.direction, missing=policy)

    def test_zero_missing_invalid_and_ties(self):
        result = self.run_check([self.b, self.invalid, self.a])
        self.assertEqual(result["by_task"]["a"]["mean"], 0)
        self.assertEqual(result["by_task"]["a"]["median"], 0)
        self.assertEqual(result["missing_keys"], (("a", "y"),))
        self.assertEqual(result["invalid"], 1)
        self.assertFalse(result["issues"])
        self.assertEqual((result["mean_pct"], result["sem_pct"]), (50, 50))

    def test_no_implicit_zero_score(self):
        r = self.run_check([self.invalid])
        self.assertEqual(r["mean_pct"], 0)
        self.assertEqual(r["missing"], 3)
        self.assertTrue(all(x["mean"] is None for x in r["by_task"].values()))

    def test_withhold(self):
        r = self.run_check([self.a], "withhold")
        self.assertTrue(r["withheld"])
        self.assertIsNone(r["mean_pct"])
        self.assertIsNone(r["sem_pct"])
        self.assertEqual(r["medals"], 1)
        full = self.run_check([self.a, self.b, self.invalid, replace(self.a, repeat="y")], "withhold")
        self.assertFalse(full["withheld"])
        self.assertEqual(full["mean_pct"], 75)
        with self.assertRaises(ValueError):
            self.run_check([], "ignore")

    def test_keys(self):
        for rows in ([self.a, self.a], [replace(self.a, task="z")], [replace(self.b, repeat="z")]):
            with self.assertRaises(ValueError):
                self.run_check(rows)
        for cells in ([], self.cells+self.cells[:1], [("a", " x")], [("a", 1)], [("a", "x")]):
            with self.assertRaises(ValueError):
                check(cells, [], lower_is_better=self.direction, missing="failure")

    def test_flags_preserve_reported_numbers(self):
        row = replace(self.a, reported_lower=False, submitted=False, medal="none")
        r = self.run_check([row])
        self.assertEqual(r["issues"][("a", "x")], ("valid_but_absent", "direction", "medal"))
        self.assertEqual((r["valid"],r["medals"]), (1,0))

    def test_invalid_outcomes(self):
        for r in [replace(self.a, score=x) for x in (True, None, "0", float("nan"), float("inf"))] + [
                replace(self.invalid, score=0), replace(self.invalid, medal="gold"),
                replace(self.b, thresholds=(0,1,2)), replace(self.a, submitted=1),
                replace(self.a, valid=1), replace(self.a, medal="other")]:
            with self.assertRaises(ValueError):
                self.run_check([r])

    def test_declared_subset_and_macro_average(self):
        cases = [self.cells[0], self.cells[2], self.cells[3]]
        r = check(cases, [self.a, self.b, self.invalid], lower_is_better=self.direction, missing="failure")
        self.assertEqual(r["expected"], 3)
        self.assertEqual(r["mean_pct"], 50)
        self.assertFalse(r["missing_keys"])

    def test_single_repeat_and_large_median(self):
        r = check([("a","x")], [self.a], lower_is_better={"a":True}, missing="failure")
        self.assertIsNone(r["sem_pct"])
        high = replace(self.a, score=float_info.max, thresholds=None)
        both = self.run_check([high, replace(high, repeat="y")])
        self.assertEqual(both["by_task"]["a"]["median"], float_info.max)


if __name__ == "__main__":
    unittest.main()

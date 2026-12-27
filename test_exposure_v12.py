"""Manufactured inputs only."""
from copy import deepcopy
import unittest

from exposure_v12 import exposure, pair, restore


def ref():
    return dict(run="r", episode="e1", attempt="a2", submission="s2", call="c1",
                prefix="p", tokenizer="tok", template="template", mask_version="v1",
                source="edit", prior=None, positions=list(range(12)),
                ids=list(range(10, 22)), mask=[1, 0, 1] * 4)


def split(k):
    r = ref()
    out = []
    for n in range(k):
        row = dict(r, event="part"+str(n))
        for field in ("positions", "ids", "mask"):
            row[field] = r[field][12*n//k:12*(n+1)//k]
        out.append(row)
    return out


class ExposureTest(unittest.TestCase):
    def test_same_prefix_different_input(self):
        self.assertEqual(pair(True)[:3], pair(False)[:3])
        kept, omitted, unknown = [exposure(pair(x)) for x in (True, False, None)]
        self.assertEqual(kept[2]["first_seen"], omitted[2]["first_seen"])
        self.assertEqual(kept[1]["current"]["detail"], "direct")
        self.assertEqual(kept[2]["current"]["detail"], "summary")
        self.assertEqual(omitted[2]["current"]["detail"], "absent")
        self.assertEqual(unknown[2]["current"]["detail"], "unknown")
        self.assertEqual(kept[2]["parent"], "v2")
        self.assertEqual(kept[2]["derived_from"], "p")
        self.assertEqual(kept[3]["mode"], "default")
        self.assertNotIn("late", kept[3]["first_seen"])
        self.assertEqual(kept[4]["current"], {"detail": "absent", "late": "direct"})
        self.assertEqual(kept[4]["mode"], "unfinished")

    def test_unknown_and_duplicate(self):
        xs = pair(False)
        xs[5]["snapshot"] = None
        self.assertEqual(exposure(xs)[2]["current"]["detail"], "unknown")
        self.assertEqual(exposure(xs), exposure(xs + deepcopy(xs)))
        xs[5]["snapshot"] = dict(call="third", complete=False, direct=[], summaries=[])
        self.assertEqual(exposure(xs)[2]["current"]["detail"], "unknown")

    def test_no_backfill_or_training_input(self):
        for idx, fields in [(0, {"reward": 1}), (2, {"mask": [1]}),
                            (3, {"retained": ["late"]}), (4, {"checkpoint": "tail"}),
                            (5, {"run": "different"}), (5, {"snapshot": pair()[0]["snapshot"]})]:
            with self.subTest(i=idx), self.assertRaises(ValueError):
                rows = pair()
                rows[idx].update(fields)
                exposure(rows)

    def test_split_preserves_exact_positions(self):
        expected = restore([ref()], split(1))
        self.assertEqual(len(expected[0]["effective"]), 8)
        for k in (1, 3, 6):
            rows = split(k)
            self.assertEqual(restore([ref()], rows), expected)
            self.assertEqual(restore([ref()], rows + deepcopy(rows)), expected)

    def test_export_negatives(self):
        for k in ("attempt", "submission", "run", "episode", "prefix", "tokenizer",
                  "source", "template", "prior", "mask_version", "call"):
            with self.subTest(k=k), self.assertRaises(ValueError):
                rows = split(6)
                rows[1][k] = "other"
                restore([ref()], rows)
        for k, value in (("mask", 0), ("ids", 44), ("positions", 1), ("mask", True)):
            with self.subTest(k=k), self.assertRaises(ValueError):
                rows = split(3)
                rows[0][k][0] = value
                restore([ref()], rows)
        parts = split(3)
        for rows in (parts[:-1], parts[::-1], parts + [dict(parts[0], event="new")],
                     parts + [dict(parts[0], attempt="conflict")]):
            with self.assertRaises(ValueError):
                restore([ref()], rows)
        with self.assertRaises(ValueError):
            restore([dict(ref(), source="analysis")], split(1))


if __name__ == "__main__":
    unittest.main()

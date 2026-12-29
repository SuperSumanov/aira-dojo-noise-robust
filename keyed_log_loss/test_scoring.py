"""Hand-constructed examples for the public scoring API."""
import hashlib
import math
import unittest

from scoring import read_scores, render, score


def declared(data, ids, classes):
    return dict(expected_sha256=hashlib.sha256(data).hexdigest(),
                expected_ids=ids, classes=classes)


class TestScoring(unittest.TestCase):
    def test_declared_order_and_reordered_rows(self):
        classes = ("2", "10", "other")
        ids = (9, 3, 7)
        truth = ((3, "10"), (7, "other"), (9, "2"))
        rows = ((0.5, 0.25, 0.25), (0.0, 0.75, 0.25), (0.25, 0.25, 0.5))
        data = render(ids[::-1], classes, rows[::-1])
        kwargs = declared(data, ids, classes)
        self.assertEqual(read_scores(data, **kwargs), rows)
        result = score(data, truth=truth, **kwargs)
        self.assertAlmostEqual(result.loss, math.log(16 / 3) / 3)
        self.assertEqual((result.n, result.hits, result.clipped_true, result.clipped_all),
                         (3, 3, 0, 1))
        moved = ("10", "2", "other")
        reordered = render(ids, moved, tuple((b, a, c) for a, b, c in rows))
        self.assertEqual(score(reordered, truth=truth, **declared(reordered, ids, moved)), result)
        with self.assertRaises(ValueError):
            read_scores(data, **declared(data, ids, moved))

    def test_exact_boundaries_and_first_column_tie(self):
        e = 2.0**-52
        classes = ("b", "a")
        ids = ("02", "2", "3", "4")
        data = render(ids, classes, ((0.0, 1.0), (1.0, 0.0), (0.5, 0.5), (e, 1.0-e)))
        kwargs = declared(data, ids, classes)
        result = score(data, truth=tuple((i, "b") for i in ids), **kwargs)
        self.assertEqual((result.n, result.hits, result.clipped_true, result.clipped_all),
                         (4, 2, 2, 4))
        self.assertAlmostEqual(result.loss, (-2*math.log(e)-math.log(1.0-e)+math.log(2))/4)
        self.assertEqual(read_scores(data, **kwargs)[-1], (e, 1.0-e))

    def test_no_rescaling(self):
        data = render((1,), ("a,b", "c"), ((0.25, 0.7500001),))
        kwargs = declared(data, (1,), ("a,b", "c"))
        result = score(data, truth=((1, "a,b"),), **kwargs)
        self.assertEqual(result.loss, math.log(4.0))
        self.assertEqual(read_scores(data, **kwargs)[0][1], 0.7500001)

    def test_membership_and_identity(self):
        classes = ("z", "y")
        ids = (1, 2)
        data = b"id,z,y\n1,0.25,0.75\n2,0.5,0.5\n"
        kwargs = declared(data, ids, classes)
        with self.assertRaisesRegex(ValueError, "digest"):
            read_scores(data + b"\n", **kwargs)
        for truth in (((1, "z"), (1, "y")), ((1, "z"), (2, "x")),
                      ((True, "z"), (2, "y")), ((1, "z"), (3, "y"))):
            with self.assertRaises(ValueError):
                score(data, truth=truth, **kwargs)
        for bad in (data.rsplit(b"2,", 1)[0], data.replace(b"2,", b"1,"),
                    data + b"3,0.5,0.5\n", data.replace(b"z,y", b"z,z"),
                    data.replace(b"0.25", b"NaN"), data.replace(b"0.25", b"0.2500"),
                    data.replace(b"0.25", b"0.5"), data.replace(b"0.25,0.75", b"-1,2")):
            with self.subTest(size=len(bad)), self.assertRaisesRegex(ValueError, "invalid_csv"):
                read_scores(bad, **declared(bad, ids, classes))

    def test_ambiguous_axes(self):
        for classes in (("id", "x"), ("x", "x"), ("x",), (" ", "x")):
            with self.assertRaises(ValueError):
                render(("k",), classes, ((0.25, 0.75),))
        for ids in ((), (1, 1), (1, "1"), ("",), (True,)):
            with self.assertRaises(ValueError):
                render(ids, ("x", "y"), ((0.25, 0.75),) * len(ids))

    def test_consistent_bytes_cannot_prove_semantic_pairing(self):
        classes = ("left", "right")
        truth = ((1, "left"), (2, "right"))
        rows = ((0.75, 0.25), (0.25, 0.75))
        correct = render((1, 2), classes, rows)
        wrong = render((1, 2), classes, rows[::-1])
        a = score(correct, truth=truth, **declared(correct, (1, 2), classes))
        b = score(wrong, truth=truth, **declared(wrong, (1, 2), classes))
        self.assertAlmostEqual(a.loss, math.log(4/3))
        self.assertAlmostEqual(b.loss, math.log(4))


if __name__ == "__main__":
    unittest.main()

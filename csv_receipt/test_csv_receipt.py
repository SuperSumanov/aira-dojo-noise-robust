"""Handmade tables only. Supply the existing scoring module as the sole argument."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import unittest


def digest(b):
    return hashlib.sha256(b).hexdigest()


def checked(name, file, expected):
    data = file.read_bytes()
    if digest(data) != expected:
        raise RuntimeError("wrong module")
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    exec(compile(data, str(file), "exec", dont_inherit=True), vars(module))
    return module


class Examples(unittest.TestCase):
    keys = ("01", "1")
    labels = ("red", "blue", "green")
    rows = ((0.1, 0.2, 0.7), (0.2, 0.3, 0.5))
    csv = b"\xef\xbb\xbfid,green,red,blue\r\n1,.5,.2,.3\r\n01,7e-1,.1,.2\r\n"

    def ingest(self, raw, **change):
        args = dict(expected_sha256=digest(raw), expected_ids=self.keys,
                    classes=self.labels, scoring=scorer)
        return adapter.canonicalize(raw, **(args | change))

    def test_permutations_and_precision(self):
        with self.assertRaises(ValueError):
            scorer.read_scores(self.csv, expected_sha256=digest(self.csv),
                               expected_ids=self.keys, classes=self.labels)
        rec = self.ingest(self.csv)
        self.assertEqual(rec.raw_sha256, digest(self.csv))
        self.assertNotEqual(rec.raw_sha256, rec.canonical_sha256)
        self.assertEqual(scorer.read_scores(rec.payload, expected_sha256=rec.canonical_sha256,
                                            expected_ids=self.keys, classes=self.labels), self.rows)
        self.assertEqual(rec.payload, scorer.render(self.keys, self.labels, self.rows))

    def test_canonical_and_no_renormalization(self):
        names = ("blue,green", "red")
        raw = scorer.render((2,), names, ((0.3, 0.7000001),))
        rec = self.ingest(raw, expected_ids=(2,), classes=names)
        self.assertEqual(rec.raw_sha256, rec.canonical_sha256)
        self.assertEqual(rec.payload, raw)

    def test_identity_and_encoding(self):
        with self.assertRaises(ValueError):
            self.ingest(self.csv, expected_sha256=digest(b"other"))
        with self.assertRaises(ValueError):
            self.ingest(self.csv, expected_ids=(1, 2))
        for bad in (self.csv[:25], self.csv.replace(b"01,", b"1,"),
                    self.csv.replace(b"01,", b"10,"), self.csv + b"\xff"):
            with self.assertRaises(ValueError):
                self.ingest(bad)

    def test_columns(self):
        for head in (b"id,red,red,green", b"id,red,green,yellow",
                     b"red,id,green,blue", b"id,red,blue", b"id,blue,green,red,extra"):
            with self.assertRaises(ValueError):
                self.ingest(head + b"\n" + self.csv.split(b"\n", 1)[1])

    def test_bad_probabilities(self):
        for bad in (b"nan", b"-inf", b"1.1", b"-0.1", b"", b"0.1"):
            with self.assertRaises(ValueError):
                self.ingest(self.csv.replace(b",.5,", b"," + bad + b","))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Specify the approved scoring module")
    scorer = checked("verified_scorer", Path(sys.argv.pop()).resolve(strict=True),
                     "bb7e7651b29e8e428c5c57f3f7f163b8fc242691b65d9d10d10d680ba9a40ac5")
    adapter = checked("verified_csv", Path(__file__).resolve().with_name("csv_receipt.py"),
                      "fdc7be61642e819b10264f51527051b48685258fe8405ecc7fcf302f39ebe871")
    unittest.main(failfast=True)

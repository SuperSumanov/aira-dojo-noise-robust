"""Pure fixture checks only. Do not import or run the upstream project."""
import hashlib
import importlib.util
from pathlib import Path
import unittest

src = Path(__file__).resolve().with_name("smoke_session.py")
spec = importlib.util.spec_from_file_location("local_session_smoke", src)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class ContractTests(unittest.TestCase):
    def test_fixed_text(self):
        expected = hashlib.sha256(b"sample-action").hexdigest()
        self.assertEqual(smoke._digest("sample-action"), expected)
        self.assertNotEqual(smoke._digest("sample-actIon"), expected)

    def test_bound_field(self):
        head = "91af" * 10
        left = "x" * 26
        expected = hashlib.sha256((left + "<COMMIT>!").encode()).hexdigest()
        for length in (7, 9, 40):
            short = head[:length]
            self.assertTrue(smoke._bound_tag(left + short + "!", short, head, expected))
        short = head[:8]
        for text, value in (
            (left + "<COMMIT>!", short), (left + "<COMMIT>!", "<COMMIT>"),
            (left + "facefeed!", "facefeed"), (left + short + "?", short),
            ("y" + left[1:] + short + "!", short), (left + short * 2 + "!", short),
            (left + head[:6] + "!", head[:6]), (left + short.upper() + "!", short.upper()),
        ):
            self.assertFalse(smoke._bound_tag(text, value, head, expected))

    def test_process(self):
        good = dict(exit_code=0, timed_out=False, truncated_bytes=0, stderr="",
                    stdout="observed:after\n")
        smoke._process(good, True)
        for wrong in (dict(exit_code=1), dict(timed_out=True), dict(truncated_bytes=1),
                      dict(stderr="unexpected"), dict(stdout="observed:before\n")):
            with self.assertRaises(ValueError):
                smoke._process(good | wrong, True)

    def test_receipt(self):
        good = ("slot", "slot", b"proof,after\n", True, 1, 0)
        smoke._receipt(*good)
        for index, bad in ((0, "other"), (2, b"proof,before\n"), (3, False),
                           (4, 0), (4, 2), (5, 1)):
            with self.assertRaises(ValueError):
                smoke._receipt(*good[:index], bad, *good[index+1:])

    def test_feedback(self):
        edit = dict(role="tool", tool_call_id="change", content="edited")
        receipt = dict(role="tool", tool_call_id="send",
                       content="fixture-audited / observed:after")
        smoke._feedback([edit, receipt])
        for old, new in (
            (edit | {"tool_call_id": "stale"}, receipt),
            (edit | {"content": "observed:after"}, receipt),
            (edit, receipt | {"role": "user"}),
            (edit, receipt | {"tool_call_id": "stale"}),
            (edit, receipt | {"content": "fixture-audited"}),
            (edit, receipt | {"content": "observed:after"}),
        ):
            with self.assertRaises(ValueError):
                smoke._feedback([old, new])


if __name__ == "__main__":
    unittest.main()

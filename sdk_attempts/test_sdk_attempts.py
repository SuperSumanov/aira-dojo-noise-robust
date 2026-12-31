"""Synthetic fixtures only. No client library, remote service or request log."""
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("sdk_attempts", Path(__file__).with_name("sdk_attempts.py"))
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)


class APIConnectionError(Exception):
    pass


class APITimeoutError(APIConnectionError):
    pass


class APIStatusError(Exception):
    pass


class Busy(APIStatusError):
    pass


class Tests(unittest.TestCase):
    def test_retry_is_not_a_new_call(self):
        rows, seen = [], []
        ticks = iter([0, 2_999_999, 90_000_000, 91_000_000])
        self.addCleanup(setattr, sdk, "monotonic_ns", sdk.monotonic_ns)
        sdk.monotonic_ns = lambda: next(ticks)
        error = APITimeoutError("omit")
        answer = SimpleNamespace(usage=dict(prompt_tokens=3, completion_tokens=4,
                                            total_tokens=7, extra="omit"), text="omit")

        def call(arg, *, flag):
            seen.append((arg, flag))
            if len(seen) == 1:
                raise error
            return answer

        run = sdk.observe(call, rows.append, seq=5, role="edit")
        with self.assertRaises(APITimeoutError) as caught:
            run("omit", flag=True)
        self.assertIs(caught.exception, error)
        self.assertEqual(run.calls, 1)
        self.assertIs(run("omit", flag=False), answer)
        self.assertEqual(seen, [("omit", True), ("omit", False)])
        self.assertEqual(rows, [
            dict(seq=5, k=1, role="edit", ms=2, kind="timeout", http=None,
                 prompt=None, completion=None, total=None),
            dict(seq=5, k=2, role="edit", ms=1, kind="ok", http=None,
                 prompt=3, completion=4, total=7)])
        self.assertEqual((run.calls, run.report_errors), (2, 0))

    def test_terminal_failures(self):
        for err, kind, code in [(Busy("omit"), "status", 429),
                                (APIConnectionError("omit"), "connect", None),
                                (ValueError("omit"), "other", None),
                                (APIStatusError("omit"), "status", None)]:
            rows = []
            err.status_code = 429 if isinstance(err, Busy) else "omit"

            def call():
                raise err

            run = sdk.observe(call, rows.append, seq=1, role="review")
            with self.assertRaises(type(err)) as caught:
                run()
            self.assertIs(caught.exception, err)
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["kind"], rows[0]["http"]), (kind, code))
            self.assertNotIn("omit", repr(rows))

    def test_missing_is_not_zero(self):
        class Unavailable:
            @property
            def usage(self):
                raise LookupError("omit")

        rows = []
        for seq, value in enumerate([{}, Unavailable(),
                dict(usage=SimpleNamespace(prompt_tokens=0, completion_tokens=True,
                                           total_tokens=-1))], 1):
            run = sdk.observe(lambda: value, rows.append, seq=seq, role="compact")
            self.assertIs(run(), value)
        self.assertEqual([(r["k"], r["prompt"], r["completion"], r["total"]) for r in rows],
                         [(1, None, None, None), (1, None, None, None), (1, 0, None, None)])

    def test_sink_cannot_change_call_outcome(self):
        def reject(row):
            raise OSError("omit")

        err = RuntimeError("omit")

        def fail():
            raise err

        good = sdk.observe(lambda: 42, reject, seq=1, role="edit")
        bad = sdk.observe(fail, reject, seq=2, role="edit")
        self.assertEqual(good(), 42)
        with self.assertRaises(RuntimeError) as caught:
            bad()
        self.assertIs(caught.exception, err)
        for run in (good, bad):
            self.assertEqual((run.calls, run.report_errors), (1, 1))

    def test_no_free_text_dimensions(self):
        for seq, role in [(True, "edit"), (0, "edit"), (1, "omit"), (2, None)]:
            with self.assertRaises(ValueError):
                sdk.observe(self.fail, self.fail, seq=seq, role=role)
        with self.assertRaises(TypeError):
            sdk.observe(None, self.fail, seq=1, role="review")


if __name__ == "__main__":
    unittest.main()

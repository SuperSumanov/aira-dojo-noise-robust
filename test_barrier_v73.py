"""CPU-only checks for the one-shot barrier."""
import os
import threading
import time
import unittest

from barrier_v73 import fan
from controls_v73 import Refused


class Limit:
    def __init__(self, duration=2):
        self.until = time.monotonic() + duration

    def check(self, message):
        left = self.until - time.monotonic()
        if left <= 0:
            raise TimeoutError(message)
        return left

    def seconds(self):
        return self.check("expired")


class BarrierTest(unittest.TestCase):
    def test_concurrent_branches_and_cap(self):
        gate = threading.Barrier(3, timeout=1)
        out = fan(Limit(), {i: gate.wait for i in range(3)})
        self.assertEqual(set(out.values()), {0, 1, 2})
        for n in (0, 7):
            with self.assertRaises(Refused):
                fan(Limit(), {i: lambda: 1 for i in range(n)})

    def test_owned_handle(self):
        r, w = os.pipe()
        try:
            def read_one(fd):
                self.assertNotEqual(fd, r)
                return os.read(fd, 1)
            os.write(w, b"ab")
            self.assertEqual(fan(Limit(), {"read": (read_one, r)}), {"read": b"a"})
            self.assertEqual(os.read(r, 1), b"b")
        finally:
            os.close(r)
            os.close(w)

    def test_failed_peer(self):
        def bad():
            raise ValueError("branch failed")
        with self.assertRaisesRegex(ValueError, "branch failed"):
            fan(Limit(), {"ok": lambda: 1, "err": bad})

    def test_no_join_after_deadline(self):
        release = threading.Event()
        started = threading.Event()
        done = threading.Event()

        def slow():
            started.set()
            release.wait(2)
            done.set()
            return "late"

        try:
            with self.assertRaises(TimeoutError):
                fan(Limit(.3), {"slow": slow})
            self.assertTrue(started.is_set())
            self.assertFalse(done.is_set())
        finally:
            release.set()
        self.assertTrue(done.wait(1))
        self.assertEqual(fan(Limit(), {"fresh": lambda: 2}), {"fresh": 2})

    def test_expired_before_start(self):
        with self.assertRaises(TimeoutError):
            fan(Limit(-1), {"branch": lambda: self.fail("started after deadline")})


if __name__ == "__main__":
    unittest.main()

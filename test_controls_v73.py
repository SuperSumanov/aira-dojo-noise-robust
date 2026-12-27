"""Synthetic, deterministic CPU examples. No installed packages required."""
import unittest
from dataclasses import replace

from controls_v73 import (Stamp, Receipt, Heartbeat, Challenge, Refused,
                          write_ceiling, audit_targets, check_grant)


def t(x):
    return Stamp(x, x)


def sample(start, finish, stage="timer"):
    return Receipt(stage, t(0), t(start), t(finish - 2), t(finish - 1),
                   t(finish), t(180), True, True)


class Review(unittest.TestCase):
    def test_reserve_and_both_margins(self):
        self.assertEqual(sample(100, 125).margins(), (True, 55, 10))
        self.assertEqual(sample(144, 169).margins(), (True, 11, 10))
        for r in [sample(145, 148), sample(100, 126), sample(30, 35),
                  sample(4, 35, "fit"), sample(0, 35, "boot")]:
            with self.subTest(r=r), self.assertRaises(Refused):
                r.margins()

    def test_fresh_answer_does_not_reset_request(self):
        for age in (35, 52):
            with self.assertRaises(Refused):
                sample(40, 40 + age).margins(required=0)
        self.assertTrue(sample(40, 74.999).margins(required=0)[0])

    def test_earlier_clock_or_outer_limit(self):
        r = sample(60, 70)
        for bad in [replace(r, confirmed=Stamp(100, 70)),
                    replace(r, confirmed=Stamp(70, 100)), replace(r, outer=t(95)),
                    replace(r, current=1), replace(r, durable=False)]:
            with self.assertRaises(Refused):
                bad.margins()

    def pair(self):
        a = Heartbeat("left", "right", 1, t(0))
        b = Heartbeat("right", "left", 1, t(0))
        x = a.challenge(t(2), "example-a")
        y = b.challenge(t(2), "example-b")
        a.receive(t(3), y)
        b.receive(t(3), x)
        a.accept(t(4), x)
        b.accept(t(4), y)
        return a, b

    def test_no_pending_still_expires(self):
        for delta in (150, 151):
            a, _ = self.pair()
            self.assertTrue(a.live(t(151.99)))
            with self.assertRaises(Refused):
                a.challenge(t(2 + delta), "example-c")
            with self.assertRaises(Refused):
                a.live(t(152))

    def test_sequence_identity_and_boolean(self):
        for msg in [Challenge("right", "left", 1, 0, "example-b"),
                    Challenge("left", "right", 1, 1, "example-c"),
                    Challenge("right", "left", 2, 1, "example-c"),
                    Challenge("right", "left", 1, True, "example-c")]:
            a, _ = self.pair()
            with self.assertRaises(Refused):
                a.receive(t(5), msg)

    def test_one_direction_insufficient(self):
        a = Heartbeat("left", "right", 1, t(0))
        x = a.challenge(t(1), "sample")
        a.accept(t(2), x)
        self.assertFalse(a.live(t(3)))

    def test_original_slot_retained(self):
        check_grant(4, 4, now=239, expires=500, original_due=240, held=False)
        for now, epoch, held in [(240, 4, False), (243, 4, False),
                                 (239, 5, False), (239, 4, True)]:
            with self.assertRaises(Refused):
                check_grant(4, epoch, now=now, expires=500, original_due=240, held=held)

    def test_reservations(self):
        a = [(1, [("a", 4), ("b", 4)])]
        self.assertEqual(write_ceiling(16, a + [(2, [("c", 8)])]), 16)
        for bad in [(1, [("c", 1)]), (2, [("b", 1)]), (2, [("c", 9)]),
                    (True, [("d", 1)]), (3, [("e", True)])]:
            with self.assertRaises(Refused):
                write_ceiling(16, a + [bad])

    def test_frozen_objects(self):
        self.assertEqual(audit_targets((1, 8), [(4, 8, True)]), (1,))
        self.assertEqual(audit_targets((1, 8), [(4, 9, True), (6, 9, True),
                                                (8, 10, False), (10, None, True)]), (1, 4))
        with self.assertRaises(Refused):
            audit_targets((1, 8), [(1, 9, True)])


if __name__ == "__main__":
    unittest.main()

"""Handwritten examples only."""
from copy import deepcopy
import unittest

from boundary import check_slots, view_indices


def batch():
    calls = [{"id": key, "function": {"name": name, "arguments": "{}"}}
             for key, name in [("a", "look"), ("b", "finish")]]
    return [{"role": "assistant", "tool_calls": calls},
            {"role": "tool", "tool_call_id": "a", "content": "found"},
            {"role": "tool", "tool_call_id": "b", "content": "saved"}]


HEAD = [{"role": "system", "content": "instructions"}, {"role": "user", "content": "start"}]
NOTICE = {"role": "user", "content": "time expired"}


def explicit(rows, head=2):
    return view_indices(rows, head_count=head, feedback=deepcopy(rows[-1]), terminal_tool="finish")


class Views(unittest.TestCase):
    def test_keeps_whole_batch_without_mutation(self):
        rows = HEAD + batch() + batch()
        before = deepcopy(rows)
        self.assertEqual(explicit(rows), (tuple(range(8)), (0, 1, 5, 6, 7)))
        self.assertEqual(rows, before)

    def test_no_removable_messages(self):
        self.assertEqual(*explicit(HEAD + batch()))
        self.assertEqual(*explicit(batch(), 0))

    def test_implicit_requires_confirmed_user_feedback(self):
        rows = HEAD + batch() + [NOTICE]
        self.assertEqual(view_indices(rows, head_count=2, feedback=NOTICE, terminal_tool=None)[1],
                         (0, 1, 5))
        with self.assertRaises(ValueError):
            explicit(rows)
        with self.assertRaises(ValueError):
            view_indices(rows, head_count=2, feedback=HEAD[-1], terminal_tool=None)
        with self.assertRaises(ValueError):
            view_indices(HEAD + batch()[:-1] + [NOTICE], head_count=2,
                         feedback=NOTICE, terminal_tool=None)

    def test_no_orphan_or_unanswered_tools(self):
        a, r, s = batch()
        for tail in ([s], [a, s], [a, s, r], [a, r, r], [a, r, s, s], [s, a, r, s]):
            with self.assertRaises(ValueError):
                explicit(HEAD + tail)

    def test_bad_declarations(self):
        for field in ("duplicate", "early", "not_last", "empty", "bad_type", "response"):
            a, r, s = batch()
            left, right = a["tool_calls"]
            if field == "duplicate":
                right["id"] = s["tool_call_id"] = "a"
            elif field == "early":
                left["function"]["name"] = "finish"
            elif field == "not_last":
                right["function"]["name"] = "look"
            elif field == "empty":
                right["id"] = s["tool_call_id"] = " "
            elif field == "bad_type":
                left["function"] = []
            else:
                s["content"] = ""
            with self.assertRaises(ValueError):
                explicit(HEAD + [a, r, s])

    def test_empty_and_split_batches(self):
        with self.assertRaises(ValueError):
            view_indices([], head_count=0, feedback=NOTICE, terminal_tool=None)
        self.assertEqual(*explicit(HEAD + batch() + batch(), 5))
        for n in [-1, True, 3, 4, 6, 7, 8, 9, 1.0]:
            with self.assertRaises(ValueError):
                explicit(HEAD + batch() + batch(), n)

    def test_feedback_mismatch(self):
        rows = HEAD + batch()
        with self.assertRaises(ValueError):
            view_indices(rows, head_count=2, feedback=dict(rows[-1], content="different"),
                         terminal_tool="finish")


ORDER = ["left", "right"]
START = {"left": 7, "right": 7}
CAP = {"left": 3, "right": 4}
ROWS = [("left", 1, 1, 8), ("left", 2, 2, 9), ("right", 3, 1, 8)]


class Slots(unittest.TestCase):
    def test_prefix_and_siblings(self):
        for rows, counts in [([], (0, 0)), (ROWS[:1], (1, 0)), (ROWS, (2, 1))]:
            self.assertEqual(check_slots(ORDER, START, CAP, rows), dict(zip(ORDER, counts)))
        self.assertEqual(check_slots(ORDER, START, [("left", 0), ("right", 1)],
                                     [("right", 1, 1, 8)]), {"left": 0, "right": 1})

    def test_latest_settled_not_selected(self):
        with self.assertRaises(ValueError):
            check_slots(ORDER, dict(START, right=6), CAP, ROWS)

    def test_bad_tickets_or_stage(self):
        for row in [("left", 1, 2, 9), ("left", 3, 2, 9), ("left", 2, 1, 8),
                    ("right", 2, 2, 9), ("undeclared", 2, 1, 8), ("left", 2, 2),
                    ("left", 2.0, 2, 9), ("left", 2, 2, 9.0), ("right", 2, True, 8)]:
            with self.assertRaises(ValueError):
                check_slots(ORDER, START, CAP, ROWS[:1] + [row])
        with self.assertRaises(ValueError):
            check_slots(ORDER, START, CAP, ROWS + [("left", 4, 3, 10)])
        with self.assertRaises(ValueError):
            check_slots(ORDER, START, dict(CAP, left=1), ROWS)

    def test_invalid_declarations(self):
        for order in ([], "left", ["left", "left"], [[], "right"], ["", "right"]):
            with self.assertRaises(ValueError):
                check_slots(order, START, CAP, [])
        for values in [[("left", 7), ("left", 7), ("right", 7)], [("right", 7)],
                       dict(START, left=-1), dict(START, left=False), dict(START, extra=1)]:
            for starts, caps in [(values, CAP), (START, values)]:
                with self.assertRaises(ValueError):
                    check_slots(ORDER, starts, caps, [])


if __name__ == "__main__":
    unittest.main()

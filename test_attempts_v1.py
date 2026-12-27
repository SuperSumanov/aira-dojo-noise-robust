"""Public synthetic contract tests."""
import copy
import unittest

from attempts_v1 import normalize, sample


def lookup(rows):
    return {x["event_id"]: x for x in rows}


class TestContract(unittest.TestCase):
    def setUp(self):
        self.rows = sample()
        self.items = lookup(normalize(self.rows))

    def reject(self, key, **updates):
        changed = copy.deepcopy(self.rows)
        lookup(changed)[key].update(updates)
        with self.assertRaises(ValueError):
            normalize(changed)

    def test_retry_counters(self):
        items = self.items
        self.assertEqual([items["s"+str(n)]["failure_type"] for n in range(1, 6)],
                         ["execution", "invalid", "none", "none", "timeout"])
        self.assertEqual(items["s2"]["submit_mode"], "default")
        self.assertEqual(items["s3"]["submit_mode"], "explicit")
        self.assertEqual(items["c4"]["submission_id"], 2)
        self.assertIsNone(items["c7"]["attempt_id"])
        self.assertIsNone(items["c7"]["submission_id"])
        self.assertEqual(items["c8"]["attempt_id"], 2)
        self.assertIsNone(items["c8"]["submission_id"])
        self.assertIn("attempt_id", items["c7"]["unknown"])

    def test_ancestry_and_selection(self):
        r = self.items["s5"]
        self.assertEqual([r[n] for n in ("git_parent", "previous_git_snapshot",
                         "derived_from", "previous_submission_id", "previous_passed_id",
                         "incumbent_before")], ["v4", "v4", "v3", 4, 4, "v3"])
        self.assertTrue(self.items["s4"]["passed"])
        self.assertFalse(self.items["s4"]["selected"])
        self.assertNotEqual(self.items["s3"]["derived_from"], self.items["s3"]["git_parent"])
        lookup(self.rows)["s5"]["git_parent"] = "base"
        self.assertEqual(lookup(normalize(self.rows))["s5"]["previous_git_snapshot"], "v4")

    def test_feedback_not_backfilled(self):
        self.assertEqual(self.items["c3"]["visible_submission_ids"], [])
        self.assertEqual(self.items["c4"]["visible_submission_ids"], [1])
        lookup(self.rows)["f1"]["visible_at"] = 7
        out = lookup(normalize(self.rows))
        self.assertEqual(out["c4"]["visible_submission_ids"], [])
        self.assertEqual(out["c5"]["visible_submission_ids"], [1])
        self.reject("f1", visible_at=2)
        self.reject("f1", source_submission_id=2)
        self.reject("f1", run_id="foreign")
        self.reject("r1", source_event_ids=["c5"])

    def test_masks(self):
        self.assertTrue(self.items["c1"]["loss_eligible"])
        self.assertIsNone(self.items["c2"]["loss_eligible"])
        self.assertFalse(self.items["a1"]["loss_eligible"])
        self.reject("c1", loss_len=9)
        self.reject("c2", mask_verified=True)
        self.reject("a1", trainable=True)
        self.reject("a1", loss_len=1)
        self.reject("c1", generated_len=True)
        self.reject("c1", completion_tokens=1)
        self.reject("c1", mask_for_event_id="c2")
        lookup(self.rows)["c1"]["token_domain"] = None
        self.assertIsNone(lookup(normalize(self.rows))["c1"]["loss_eligible"])

    def test_predecessor_interval(self):
        self.reject("c1", attempt_id=2)
        self.reject("c1", attempt_id=1, episode_id=2)
        self.reject("c1", attempt_id=None, episode_id=None, submission_id=4)
        self.reject("s3", scorable=False)
        sparse = [r for r in self.rows if r["event_id"] != "s4"]
        lookup(sparse)["c7"]["submission_id"] = 5
        r = lookup(normalize(sparse))["c7"]
        self.assertIsNone(r["submission_id"])
        self.assertEqual(r["unknown"]["submission_id"], "missing_predecessor")

    def test_conflicts_and_types(self):
        self.reject("s1", passed=True)
        self.reject("s1", selected=True)
        self.reject("s2", submission_id=1)
        self.reject("s2", attempt_id=3)
        self.reject("s2", attempt_id=True)
        self.reject("s2", train_duration_s=-1)
        self.reject("s2", edit_wall_s=float("nan"))
        self.reject("s4", episode_id=1)
        self.reject("c1", submission_id=3)
        self.reject("c4", order=1)
        self.reject("c1", reward=1)
        self.reject("c1", messages=[])
        self.reject("s3", infrastructure_failure=True)

    def test_stable_replay(self):
        original = copy.deepcopy(self.rows)
        self.assertEqual(normalize(self.rows), normalize(list(reversed(self.rows)) + self.rows))
        self.assertEqual(self.rows, original)
        with self.assertRaises(ValueError):
            normalize(self.rows + [dict(self.rows[0], turn_id=7)])
        more = [dict(x, run_id="control") for x in self.rows]
        self.assertEqual(len(normalize(self.rows + more)), 2 * len(self.rows))

    def test_explicit_link_or_gap(self):
        lookup(self.rows)["c7"]["submission_id"] = 5
        self.assertEqual(lookup(normalize(self.rows))["c7"]["attempt_id"], 1)
        sparse = [r for r in self.rows if r["event_id"] != "s4"]
        r = lookup(normalize(sparse))["s5"]
        self.assertFalse(r["complete_prefix"])
        self.assertIsNone(r["previous_submission_id"])
        self.assertIsNone(r["previous_passed_id"])
        self.assertIsNone(r["previous_git_snapshot"])

    def test_unknown_outcome(self):
        s = dict(lookup(self.rows)["s1"], train_exit_code=None, passed=None,
                 valid_submission=None, forced_fallback=None, selected=None)
        out = normalize([s])[0]
        for name in ("exec_ok", "submit_mode", "passed", "failure_type", "selected"):
            self.assertIsNone(out[name])
        s["infrastructure_failure"] = True
        self.assertEqual(normalize([s])[0]["failure_type"], "infrastructure")


if __name__ == "__main__":
    unittest.main()

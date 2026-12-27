"""Only manufactured records, with separate early and late identities."""
from copy import deepcopy
import unittest

from prefix_evidence import late_join, prefix, sample


def future(sid=4, delay=0):
    key = dict(run="demo", episode=1, attempt=2, submission_id=sid)
    return dict(key, decision_id="boundary1", submitted_at=95+delay,
                consumer=dict(key, recorded_at=98+delay, receipt_id="r"+str(sid)))


class PrefixTest(unittest.TestCase):
    def test_future_deletion_replacement_and_delay(self):
        for absent, status in ((False, "available"), (True, "unknown")):
            proof, decision = sample()
            if absent:
                proof = None
            original = deepcopy((proof, decision))
            baseline = prefix(proof, decision)
            self.assertEqual(baseline["status"], status)
            for later in (None, {}, future(), future(99), future(8, 800),
                          dict(future(), consumer=None)):
                report = late_join(prefix(proof, decision), later)
                self.assertEqual(report["prefix"], baseline)
                self.assertIsNone(report["consumed"])
                self.assertEqual((proof, decision), original)
                self.assertEqual(report["submission_id"], (later or {}).get("submission_id"))
            self.assertEqual(late_join(baseline, future(99))["receipt_id"], "r99")
            report = late_join(baseline, future())
            report["prefix"]["status"] = "changed"
            self.assertEqual(baseline["status"], status)

    def test_no_future_fields(self):
        proof, decision = sample()
        for k in ("submission", "submission_id", "submitted_at", "score", "actual_elapsed",
                  "actual_tree", "execution_author", "consumed", "consumer"):
            for side in (0, 1):
                with self.subTest(k=k, side=side), self.assertRaises(ValueError):
                    pair = sample()
                    pair[side][k] = None
                    prefix(*pair)
        with self.assertRaises(ValueError):
            prefix(dict(proof, at=decision["at"]), decision)

    def test_missing_or_incomplete(self):
        proof, decision = sample()
        for key in proof:
            partial = proof.copy()
            del partial[key]
            self.assertEqual(prefix(partial, decision)["status"], "unknown")
        for key in decision.keys() - {"run", "episode", "attempt", "decision_id", "at"}:
            self.assertEqual(prefix(proof, dict(decision, **{key: None}))["status"], "unknown")
        for reason in ("not_run", "interrupted", "file_visible", "edited"):
            self.assertEqual(prefix(dict(proof, result=reason), decision)["status"], "unknown")

    def test_early_identity_and_order(self):
        proof, decision = sample()
        for delta in (dict(run="other"), dict(attempt=1), dict(episode=2), dict(check_id="x"),
                      dict(artifact="other"), dict(checked=90), dict(created=74),
                      dict(observed=90), dict(observed=71), dict(attempt=True), dict(seed=False)):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                prefix(dict(proof, **delta), decision)
        for delta in (dict(delivery_bound=-1), dict(deadline=float("nan")),
                      dict(ready_bound=True), dict(evaluated=0), dict(at=None)):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                prefix(proof, dict(decision, **delta))

    def test_controls_and_strict_bound(self):
        proof, decision = sample()
        self.assertEqual(prefix(proof, decision)["ready_by"], 99)
        for delta in (dict(evaluated=True), dict(retained=False), dict(restorable=False),
                      dict(current_tree="old"), dict(expires=99), dict(deadline=99),
                      dict(seed=4), dict(entry="changed"), dict(cache="other"),
                      dict(dependencies="other"), dict(parameters="new"), dict(environment="x")):
            with self.subTest(delta=delta):
                self.assertEqual(prefix(proof, dict(decision, **delta))["status"], "unavailable")

    def test_late_chain_requires_source_and_chronology(self):
        p = prefix(*sample())
        later = future()
        for delta in (dict(submitted_at=90), dict(decision_id="other"), dict(run="foreign"),
                      dict(submission_id=None), dict(attempt=1), dict(submission_id=True),
                      dict(consumer=dict(later["consumer"], recorded_at=95)),
                      dict(consumer=dict(later["consumer"], submission_id=6))):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                late_join(p, dict(later, **delta))
        partial = dict(later, consumer=dict(later["consumer"], attempt=None))
        self.assertIsNone(late_join(p, partial)["receipt_id"])
        self.assertIsNone(late_join(p, dict(later, decision_id=None, consumer=None))["submission_id"])


if __name__ == "__main__":
    unittest.main()

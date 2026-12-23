"""Real Bash + Git + two CPU submissions. Only disposable generated projects."""
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import unittest
from unittest.mock import patch

from bindings import Backend, Project
from bridge import checked_views, grpo_inputs, opsd_inputs
from delivery57 import MissingFirstSubmission, UnchangedSubmission
from fixture import RuleActor
from ledger import Integrity, encoded, rd
from training import PolynomialFit
from workflow import HERE, run_stage


class TwoWindows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(dir=HERE.parent)
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.paused = cls.folder / "paused"
        cls.done = cls.folder / "done"
        cls.first = run_stage(cls.paused, "start")
        shutil.copytree(cls.paused, cls.done)
        cls.second = run_stage(cls.done, "resume")

    def copy(self, original):
        path = self.folder / self._testMethodName
        return Path(shutil.copytree(original, path))

    def test_pause_and_replay_do_not_reexecute_prefix(self):
        with (patch.object(Backend, "initialize", side_effect=AssertionError("init repeated")),
              patch.object(RuleActor, "generate", side_effect=AssertionError("generation repeated")),
              patch.object(PolynomialFit, "train_eval", side_effect=AssertionError("fit repeated")),
              patch.object(Project, "tool", side_effect=AssertionError("tool repeated"))):
            report = run_stage(self.done, "verify")
        self.assertEqual(report, dict(self.second, stage="verified"))
        self.assertEqual(self.first["fits"], report["fits"][:2])
        self.assertEqual([f["ordinal"] for f in report["fits"]], [0, 1, 2])
        self.assertEqual(len({f["snapshot"] for f in report["fits"]}), 3)
        self.assertTrue(all(f["steps"] > 0 for f in report["fits"]))
        self.assertEqual(report["selected"], max(report["fits"], key=lambda x: x["score"])["ordinal"])
        compact = report["compact"]
        self.assertLess(compact["after"], compact["before"])
        self.assertGreaterEqual(compact["successor"], self.first["operations"])
        self.assertTrue((self.done / "work/.git/refs/workspace/parent").is_file())
        for fit in report["fits"][1:]:
            version = self.done / "snapshots" / fit["snapshot"] / "tree"
            self.assertEqual({p.name for p in version.iterdir()}, {"solution.py", "config.json", "notes.md"})
        self.assertFalse((self.done / "final.json").exists())
        with self.assertRaises(Integrity):
            run_stage(self.done, "resume")

    def test_resume_only_calls_second_fit(self):
        class CountingFit(PolynomialFit):
            calls = []

            def train_eval(self, tree, ticket, seconds):
                self.calls.append(ticket["ordinal"])
                return super().train_eval(tree, ticket, seconds)

        trainer = CountingFit()
        run_stage(self.copy(self.paused), "resume", trainer=trainer)
        self.assertEqual(trainer.calls, [2])

    def test_checked_masks_no_cross_turn_loss(self):
        safe = list(checked_views(self.done))
        self.assertEqual(len(safe), self.second["rows"])
        self.assertTrue(all(not any(v["loss_mask"]) for v in safe))
        views = list(checked_views(self.done, targets=["train_eval", "compact"]))
        self.assertEqual([v["action"] for v in views if any(v["loss_mask"])],
                         ["train_eval", "compact", "train_eval"])
        self.assertEqual({v["segment_id"] for v in views}, {0, 1})
        for v in views:
            self.assertIsNone(v["behavior_logprobs"])
            self.assertFalse(v["training_ready"])
            self.assertFalse(any(v["loss_mask"][:len(v["prompt_ids"])]))
            student = grpo_inputs(v)
            self.assertEqual(len(student["input_ids"]), len(student["loss_mask"]))
            self.assertIsNone(student["advantage"])
            teacher = opsd_inputs(v, teacher_prompt_ids=[7, 8, 9], teacher_response_ids=v["response_ids"])
            self.assertEqual(teacher["student_ids"], student["input_ids"])
            self.assertEqual(teacher["teacher_score_mask"], [0, 0, 0] + v["response_mask"])
        compact = next(v for v in views if v["action"] == "compact")
        self.assertEqual(compact["direct_feedback_event"], self.first["fits"][1]["event"])

    def test_missing_commit_never_reissued(self):
        root = self.copy(self.paused)
        # Move only our disposable test receipt out of the tape; leave its intent.
        f = sorted((root / "tape").rglob("*.commit.json"))[3]
        f.rename(root / "missing")
        with self.assertRaisesRegex(Integrity, "no retry"):
            run_stage(root, "resume")

    def test_modified_draft_blocks_resume(self):
        root = self.copy(self.paused)
        (root / "work/notes.md").write_bytes(b"changed")
        with self.assertRaisesRegex(Integrity, "live state"):
            run_stage(root, "resume")

    def test_git_drift_blocks_resume(self):
        root = self.copy(self.paused)
        (root / "work/.git/HEAD").write_bytes(b"changed")
        with self.assertRaisesRegex(Integrity, "live state"):
            run_stage(root, "resume")

    def test_corrupt_snapshot_blocks_replay(self):
        root = self.copy(self.done)
        tree = root / "snapshots" / self.second["fits"][1]["snapshot"] / "tree"
        (tree / "config.json").write_bytes(b"{}")
        with self.assertRaisesRegex(Integrity, "frozen workspace"):
            run_stage(root, "verify")

    def test_export_tampering_rejected_before_masks(self):
        root = self.copy(self.done)
        row = sorted((root / "export").rglob("*.private.json"))[-1]
        raw = rd(row)
        raw["generation_mask"][0] = 0
        row.write_bytes(encoded(raw))
        with self.assertRaisesRegex(Integrity, "export drift"):
            next(checked_views(root))

    def test_contract_drift_rejected(self):
        cfg = rd(self.paused / "origin.json")["contract"]["config"]
        with self.assertRaisesRegex(Integrity, "contract drift"):
            run_stage(self.paused, "resume", config=dict(cfg, seed=cfg["seed"] + 1))

    def test_no_implicit_submit_at_edit_expiry(self):
        root = self.folder / "expired"
        with patch("search.EDIT", 0), self.assertRaises(MissingFirstSubmission):
            run_stage(root, "start")
        self.assertTrue((root / "fits/0/ticket.json").is_file())
        self.assertFalse((root / "fits/1").exists())
        self.assertFalse((root / "pause.json").exists())

    def test_explicit_but_unchanged_submission_fails(self):
        class NoEdit(RuleActor):
            identity = "test-no-edit"

            def choose(self, role, messages):
                return dict(tool="train_eval", args={})

        root = self.folder / "duplicate"
        with self.assertRaises(UnchangedSubmission):
            run_stage(root, "start", actor=NoEdit())
        self.assertFalse((root / "fits/1").exists())

    def test_unshortened_compact_rejected(self):
        class TooLong(RuleActor):
            identity = "test-long-compact"

            def choose(self, role, messages):
                action = super().choose(role, messages)
                if role == "compact":
                    action["args"]["summary"] += " repeated" * 220
                return action

        root = self.folder / "long"
        with self.assertRaisesRegex(Integrity, "compact did not shorten"):
            run_stage(root, "start", actor=TooLong())
        self.assertFalse((root / "pause.json").exists())


if __name__ == "__main__":
    unittest.main()

"""Offline checks of the review snapshot. No service, real candidates or datasets needed."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "src"))

import article_identity
import common
import core
import engine
import flow
import foundation
import frames
import worker


def synthetic_pool():
    nodes = []
    for i, score in enumerate([0.25, 0.75, 0.75]):
        source = f"def build_messages(query, pool):\n    return [{i}]"
        nodes.append(dict(
            order=i, key=common.canonical(source), source=source,
            source_SHA=common.digest(source), cv=score, subscores=[score] * 32,
            parents=[nodes[0]["key"]] if i else [],
        ))
    return dict(schema=1, origin="synthetic", selection_identity="synthetic",
                nodes=nodes, selected_key=nodes[1]["key"])


class Review(unittest.TestCase):
    def test_parent_links_and_tie_order(self):
        pool = synthetic_pool()
        # Stand in for the three Dojo classes, not for the actual importer.
        class Journal:
            def __init__(self):
                self.nodes = []

            def append(self, n):
                n.step = len(self.nodes)
                self.nodes.append(n)

            @property
            def good_nodes(self):
                return self.nodes

            def get_best_node(self):
                return max(self.nodes, key=lambda n: n.metric)

        modules = {
            "dojo.core.solvers.utils.journal": SimpleNamespace(Journal=Journal, Node=SimpleNamespace),
            "dojo.core.solvers.utils.metric": SimpleNamespace(MetricValue=lambda value, maximize: value),
        }
        with patch.dict(sys.modules, modules):
            journal = foundation.make_journal(pool)
        self.assertIs(journal.nodes[2].parents[0], journal.nodes[0])
        winner, new = foundation.final_choice(journal, {n.id for n in journal.nodes})
        self.assertIs(winner, journal.nodes[1])
        self.assertIsNone(new)
        pool["selected_key"] = pool["nodes"][2]["key"]
        with self.assertRaisesRegex(ValueError, "original_choice_mismatch"):
            foundation.validate_pool(pool)

    def test_integrity_before_import(self):
        for key, value in [("source", "changed"), ("cv", 0.0), ("parents", ["future"])]:
            pool = synthetic_pool()
            pool["nodes"][1][key] = value
            with self.assertRaises(ValueError):
                foundation.validate_pool(pool)

    def test_action_boundary(self):
        # conformance tests the framing adapter against its *legacy* parser.
        legacy = SimpleNamespace(parse=worker.legacy)
        self.assertGreater(frames.conformance(legacy)["ambiguous_rejected"], 0)
        with self.assertRaises(worker.Invalid):
            worker.parse("READ 0\nSTOP", 1)
        self.assertEqual(worker.parse("READ 0", 1)[1], 0)
        body = "<<<<<<< SEARCH\none\n=======\ntwo\n>>>>>>> REPLACE"
        self.assertEqual(worker.materialize("PATCH", "one", body), "two")
        with self.assertRaises(worker.Invalid):
            worker.materialize("PATCH", "one one", body)

    def test_tree_vs_agent_parent_choice(self):
        # Duplicate avoids any evaluator call, but still traverses the parent guard.
        target = SimpleNamespace(step=0, code="x = 1", id=worker.canonical("x = 1"))
        s = object.__new__(worker.Session)
        s.current = SimpleNamespace(step=1, id="incumbent")
        s.client = SimpleNamespace(actor_calls=1)
        s.j = SimpleNamespace(nodes=[target, s.current])
        s.plans = 0
        modules = {
            "dojo.core.solvers.utils.journal": SimpleNamespace(Node=SimpleNamespace),
            "dojo.core.solvers.utils.metric": SimpleNamespace(
                MetricValue=SimpleNamespace, WorstMetricValue=SimpleNamespace),
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, modules), \
                patch.object(common, "put") as save:
            s.dir = Path(tmp)
            s.arm = "tree"
            with self.assertRaises(worker.Invalid):
                s.propose("EVAL", target, target.code, {})
            s.arm = "auto"
            event = {}
            s.propose("EVAL", target, target.code, event)
            self.assertEqual(event["status"], "duplicate")
            self.assertEqual(s.plans, 1)
            save.assert_called_once()

    def test_article_normalization(self):
        q = {"context": "Ａ  paragraph"}
        pool = [{"context": "A\nparagraph"}, {"context": "different"}]
        self.assertEqual(article_identity.eligible_pool(pool, q), pool[1:])

    def test_feedback_timing_in_both_context_sizes(self):
        nodes = [dict(code="example", cv=0.5, hist=[]) for _ in range(2)]
        panel = dict(p=0, h=1, P=[], H=[])
        proposal = dict(code="shared", plan={"default": "ordinary"})
        for size in (100, 53000):
            adapter = SimpleNamespace(tokenize=lambda _: size)
            baseline = None
            for idx, observation in enumerate([{"mean": 0.9}, {"mean": 0.1}, {"error": "mock"}]):
                with tempfile.TemporaryDirectory() as tmp, patch.object(flow, "ROOT", Path(tmp)), \
                        patch.object(flow, "lock", side_effect=lambda path, value: value), \
                        patch.object(flow, "state", return_value={"nodes": nodes, "recent": []}):
                    views = {}
                    for arm in "AB":
                        spec = flow.spec_for(arm, arm, 0, None, 780, 1, panel, proposal,
                                             observation, flow.clock() + 900)
                        messages = engine.branch_prompt(nodes, panel, spec["proposal"],
                                                        spec["disclosure"], adapter)
                        views[arm] = json.loads(messages[-1]["content"])
                    if idx == 0:
                        baseline = views["B"].copy()
                    self.assertEqual(views["B"], baseline)
                    self.assertIsNone(views["B"].pop("X_new_observation"))
                    self.assertEqual(views["A"].pop("X_new_observation"), observation)
                    self.assertEqual(views["A"], views["B"])
        self.assertEqual(core.rng(4, "A", 0), core.rng(4, "B", 0))
        self.assertNotEqual(core.rng(4, "C", 0), core.rng(4, "A", 0))

    def test_root_and_order(self):
        nodes = [dict(cv=.5, parent=None), dict(cv=.8, parent=0), dict(cv=.8, parent=1)]
        self.assertEqual(engine.meta_at_start(nodes, None), (0, 1, True))
        for run in ("run1", "run2"):
            with patch.object(core, "KIND", run):
                orders = [core.ordering(i) for i in range(12)]
            self.assertTrue(all(o.index("X") < min(o.index("A"), o.index("B")) for o in orders))
            for a, b in ("AB", "AC", "BC"):
                self.assertEqual(sum(o.index(a) < o.index(b) for o in orders), 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)

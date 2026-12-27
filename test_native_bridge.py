import unittest

from native_bridge import (audit_tokens, behavior, lineage, linked_context, project,
                           sample, trigger_info, views)
from smoke import smoke


class BridgeTest(unittest.TestCase):
    def test_smoke(self):
        smoke()

    def test_conflicts(self):
        for kind, i, fields in (
            ("calls", 0, {"messages": []}),
            ("submissions", 1, {"test_score": 0}),
            ("calls", 0, {"episode_id": True}),
            ("calls", 3, {"trainable": True}),
            ("calls", 3, {"attempt_id": 1}),
            ("calls", 3, {"completion_tokens": -1}),
            ("calls", 2, {"duration_s": float("nan")}),
            ("submissions", 1, {"attempt_id": 3}),
            ("submissions", 3, {"passed": False}),
            ("submissions", 1, {"forced_fallback": 1}),
            ("sidecar", 0, {"attempt_id": 2}),
            ("sidecar", 0, {"order": 100}),
            ("sidecar", 0, {"run": "foreign"}),
            ("sidecar", 0, {"event": "s1"}),
            ("sidecar", 0, {"order": 2}),
            ("sidecar", 0, {"turn_id": 789}),
        ):
            with self.subTest(kind=kind, field=next(iter(fields))), self.assertRaises(ValueError):
                args = sample(True)
                args[kind][i].update(fields)
                project(**args)

    def test_checkpoint_not_a_join(self):
        data = sample()
        data["state"].update(submission_id=4, episode_id=3, attempt_id=1)
        result = project(**data)
        self.assertEqual(result["counts"]["missing"], 7)
        data["state"]["attempt_id"] = 2
        with self.assertRaises(ValueError):
            project(**data)

    def test_no_row_order_join(self):
        data = sample(True)
        linked = project(**data)
        for k in ("calls", "sidecar"):
            data[k].reverse()
        self.assertEqual(project(**data)["calls"][::-1], linked["calls"])
        data["calls"].append(data["calls"][0])
        with self.assertRaises(ValueError):
            project(**data)

    def test_trigger_bounds(self):
        for flag in (dict(budget=0), dict(budget=1, cache_allowed=False),
                     dict(budget=1, source_proven=False), dict(budget=True)):
            with self.assertRaises(ValueError):
                behavior("lost", recheck=True, **flag)
        for key in ("parameters", "transform", "public_case"):
            files, _ = lineage()
            files["v1"][key] = {}
            with self.assertRaises(ValueError):
                behavior("lost", recheck=True, budget=1, source_files=files["v1"])
        self.assertIsNone(trigger_info("summary", unchanged=False)["recheck_cost"])
        self.assertEqual(behavior("direct", source_proven=False)["input"], {})

    def test_no_hidden_fields(self):
        for state in views():
            result = behavior(state)
            self.assertEqual(set(result), {"input", "spent"})
            self.assertTrue(set(result["input"]) <=
                            {"category", "public_case", "parameters", "transform"})

    def test_native_context_join(self):
        for condition in views():
            self.assertEqual(linked_context(condition, False)["visibility"], "unknown")
            r = linked_context(condition)
            self.assertEqual(r["visibility"], condition)
            self.assertEqual((r["episode"], r["attempt"], r["submission"]), (1, 3, 3))
            self.assertEqual((r["derived_from"], r["git_parent"]), ("v0", "v2"))
            self.assertEqual(r["available"], ["detail"] if condition == "direct" else [])

    def test_synthetic_mask_reference(self):
        x = project(**sample(True))
        action = x["calls"][0]
        ref = dict(run=x["run"], call=action["event"], prefix=action["snapshot"],
                   episode="1", attempt="1", submission="1", source=action["call_type"],
                   prior=None, tokenizer="t", template="p", mask_version="v",
                   positions=list(range(12)), ids=list(range(70, 82)), mask=[0, 1]*6)
        for count in (1, 3, 6):
            parts = []
            for k in range(count):
                s = slice(12*k//count, 12*(k+1)//count)
                row = dict(ref, event="part"+str(k))
                for name in ("positions", "ids", "mask"):
                    row[name] = row[name][s]
                parts.append(row)
            result = audit_tokens(x, [ref], parts)
            self.assertEqual(result["actions"][0]["effective"], [1, 3, 5, 7, 9, 11])
            self.assertIsNone(result["consumed"])
            with self.assertRaises(ValueError):
                audit_tokens(x, [dict(ref, attempt="2")], parts)
            with self.assertRaises(ValueError):
                audit_tokens(project(**sample()), [ref], parts)


if __name__ == "__main__":
    unittest.main()

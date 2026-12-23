"""CPU-only boundary tests. The wire contract test uses an in-memory test double."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace

import action27
from bindings import Service
from bridge import mask_view, opsd_inputs
from durable import Tape
from ledger import Integrity, Rejected, encoded, scan, sha, snapshot
from search import LIMITS
from toolbox import LocalBox, edit
from training import PARENT, PolynomialFit, feature_powers
from workflow import HERE


class Boundaries(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=HERE.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_only_one_complete_action(self):
        good = '{"tool":"train_eval","args":{}}'
        def dispatch(text, stop="stop"):
            return action27.dispatch({"text": text, "stop": stop}, "generate", synthetic=True)[0]

        self.assertEqual(dispatch(good), "train_eval")
        self.assertEqual(dispatch(good, "length"), "invalid")
        for bad in (good+good, "plain "+good, '{"tool":"train_eval","args":{"score":1}}',
                    '{"tool":"train_eval","args":{},"args":{}}',
                    '{"tool":"bash","args":{"command":"ls","other":null}}',
                    '{"tool":"train_eval","args":{"note":"not allowed in long mode"}}',
                    '{"tool":"bash","args":{"command":NaN}}'):
            self.assertEqual(dispatch(bad), "invalid", bad)

    def test_editor_and_shell_boundaries(self):
        for path in ("../elsewhere", "sub/file.py", ".git/config", "nul.txt", "a:b.txt"):
            with self.assertRaises(Rejected):
                edit(self.root, dict(command="create", path=path, file_text="x"))
        edit(self.root, dict(command="create", path="notes.md", file_text="a a"))
        with self.assertRaises(Rejected):
            edit(self.root, dict(command="str_replace", path="notes.md", old_str="a", new_str="b"))
        with self.assertRaises(Rejected):
            LocalBox(self.root).tool("bash", {"command": "git status --short && true"}, 1)

    def test_snapshot_is_not_git_or_static_import_identity(self):
        work = self.root / "work"
        work.mkdir()
        edit(work, dict(command="create", path="solution.py", file_text="import extra\n"))
        edit(work, dict(command="create", path="extra.py", file_text="def f(): return 1\n"))
        key, before = snapshot(self.root, work)
        edit(work, dict(command="create", path="notes.md", file_text="revision"))
        self.assertNotEqual(key, sha(scan(work)))
        self.assertEqual(before["implementation"], scan(work)["implementation"])
        edit(work, dict(command="str_replace", path="extra.py", old_str="1", new_str="2"))
        self.assertNotEqual(before["implementation"], scan(work)["implementation"])
        self.assertEqual(scan(self.root / "snapshots" / key / "tree"), before)

    def test_training_uses_frozen_inputs(self):
        self.assertEqual(feature_powers(PARENT), (0,))
        for source in ("print(1)", PARENT+"print(2)", PARENT.replace("1.0", "x**99")):
            with self.assertRaises(ValueError):
                feature_powers(source)
        edit(self.root, dict(command="create", path="solution.py", file_text=PARENT))
        edit(self.root, dict(command="create", path="config.json", file_text='{"epochs":1,"lr":0.1}'))

        def fit():
            ticket = dict(program=sha(PARENT.encode()), ordinal=0, seed=79, workspace=sha(scan(self.root)))
            return PolynomialFit().train_eval(self.root, ticket, 10)

        short = fit()
        edit(self.root, dict(command="str_replace", path="config.json", old_str=":1,", new_str=":30,"))
        longer = fit()
        self.assertNotEqual(short["artifact"], longer["artifact"])
        self.assertNotEqual(short["units"], longer["units"])
        self.assertEqual(fit(), longer)

    def test_unconfirmed_effect_never_repeated(self):
        clock = SimpleNamespace(read=lambda: dict(boot="test", wall=0, mono=0))
        tape = Tape(self.root, {}, clock)

        def abort(left):
            raise RuntimeError("stopped after intent")

        with self.assertRaises(RuntimeError):
            tape.effect("tool", "a", abort)
        with self.assertRaisesRegex(Integrity, "unknown effect"):
            Tape(self.root, {}, clock).effect("tool", "a", lambda _: self.fail("retried"))

    def test_late_result_is_not_a_score(self):
        now = [0]
        clock = SimpleNamespace(read=lambda: dict(boot="test", wall=now[0], mono=now[0]))
        tape = Tape(self.root, {}, clock)

        def late(left):
            now[0] += left
            return dict(status="ok", units=100, drained=True)

        result = tape.effect("train", {}, late, cap=2)
        self.assertEqual(result["status"], "timeout")
        self.assertNotIn("units", result)

    def test_mask_excludes_failed_or_late_calls(self):
        row = dict(prompt_ids=[1], response_ids=[2], generation_mask=[1], loss_mask=None,
                   teacher_context=None, late=False, stop="stop", trajectory_id="demo", turn_id=0,
                   segment_id=0, ref=1, direct_feedback_event=0, compact_event=None,
                   behavior_logprobs=None, policy={})
        for change in (dict(late=True), dict(stop="length")):
            view = mask_view(dict(row, **change), "train_eval", targets=["train_eval"])
            self.assertEqual(view["loss_mask"], [0, 0])
        view = mask_view(row, "train_eval", targets=["train_eval"], accepted=False)
        self.assertEqual(view["loss_mask"], [0, 0])
        with self.assertRaises(Integrity):
            opsd_inputs(view, teacher_prompt_ids=[5], teacher_response_ids=[3])


class ModelBoundary(unittest.TestCase):
    def test_compact_transport_contract_without_model(self):
        messages = [dict(role="user", content="Synthetic test context")]
        prompt = list(encoded(messages))
        calls = []

        def post(route, body, left):
            calls.append(route)
            if route == "/tokenize":
                self.assertEqual(body["messages"], messages)
                return dict(tokens=prompt, count=len(prompt))
            self.assertIn("structural_tag", body["structured_outputs"])
            self.assertEqual(body["prompt"], prompt)
            text = "</think>" + encoded(dict(tool="compact", args=dict(summary=sha(prompt)))).decode()
            response = list(text.encode())
            return dict(model=body["model"], id="test-double",
                        choices=[dict(text=text, prompt_token_ids=prompt, token_ids=response,
                                      finish_reason="stop")],
                        usage=dict(prompt_tokens=len(prompt), completion_tokens=len(response)))

        transport = SimpleNamespace(model=LIMITS["model"], adapter=None, identity="test-double",
                                    local_only=False, ids_verified=True, medium_verified=True, post=post)
        with self.assertRaises(Integrity):
            Service(transport)
        transport.local_only = True
        service = Service(transport)
        req = dict(settings=dict(LIMITS, seed=17, max_tokens=3072), messages=messages,
                   schema=None, ws27=action27.contract(0, []))
        result = dict(service.generate("compact", req, 10), wire=req)
        self.assertEqual(calls, ["/tokenize", "/v1/completions"])
        self.assertEqual(action27.dispatch(result, "compact")[1]["summary"], sha(prompt))
        result["echo"]["ids"] = [0]
        with self.assertRaises(Integrity):
            action27.dispatch(result, "compact")


if __name__ == "__main__":
    unittest.main()

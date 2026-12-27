"""Read five pinned Git blobs as syntax only. Never import the inspected code."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

PIN = "350e4c2c2fbbedbaff5ccdf0e2a100707867aaa3"
BASE = "src/persistent_agent/"
BLOBS = {
    "src/session.py": "8c1a9b1755065e6aa4e2e69fcaf8e660f493d48b",
    "src/config.py": "96431aa24c07c6901c3c51718d651f6c5ce2f938",
    "src/trace.py": "1a1eee025118a9952d720faab819b054a386c2f2",
    "src/prompts.py": "90332a6c8ac520e927f361a29bc72805c98cf8cb",
    "tests/test_session.py": "e2926f44f546a6c8e4f0e249b46f686e7d7b09e4",
}


class Failure(Exception):
    pass


def require(condition, code):
    if not condition:
        raise Failure(code)


def source(repo, tree=False):
    result = {}
    for name, digest in BLOBS.items():
        if tree:
            path = (repo / BASE / name)
            require(path.resolve() == path and path.stat().st_size < 500000, 11)
            data = path.read_bytes()
        else:
            cp = subprocess.run(["git", "--no-replace-objects", "-C", str(repo),
                                 "cat-file", "blob", PIN + ":" + BASE + name],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
            require(cp.returncode == 0, 10)
            data = cp.stdout
        header = ("blob %d" % len(data)).encode() + bytes(1)
        require(hashlib.sha1(header + data).hexdigest() == digest, 11)
        result[name] = ast.parse(data)
    return result


def nodes(node, typ):
    return sorted((x for x in ast.walk(node) if isinstance(x, typ)), key=lambda x: x.lineno)


def one(items, code=12):
    require(len(items) == 1, code)
    return items[0]


def method(tree, name):
    return one([x for x in nodes(tree, ast.FunctionDef) if x.name == name])


def calls(node, name):
    return [x for x in nodes(node, ast.Call) if ast.unparse(x.func) == name]


def ordered(node, *names):
    lines = [one(calls(node, name), 13).lineno for name in names]
    require(lines == sorted(set(lines)), 13)


def field_names(node):
    return {k.value for k in node.keys if isinstance(k, ast.Constant)}


def inspect_contract(trees):
    session = trees["src/session.py"]
    edit = method(session, "_run_edit_window")
    loop = one(nodes(edit, ast.While))
    labels = {}
    for branch, field, name in zip(loop.body[:3],
            ("self.edit_elapsed_s", "self.edit_wall_s", "episode_turns"),
            ("active_edit", "wall", "turn_limit")):
        require(isinstance(branch, ast.If) and isinstance(branch.test, ast.Compare)
                and ast.unparse(branch.test.left) == field and
                isinstance(branch.test.ops[0], ast.GtE), 14)
        req = one(calls(branch, "_SubmissionRequest"), 14)
        args = {k.arg: k.value for k in req.keywords}
        require(isinstance(branch.body[-1], ast.Return) and branch.body[-1].value is req
                and args["forced_fallback"].value is True
                and isinstance(args["summary"].value, str), 14)
        labels[args["summary"].value] = name
    require(len(labels) == 3, 14)
    budget = method(session, "_current_edit_budget_s")
    cold = one(nodes(budget, ast.If))
    require({ast.unparse(t.left) for t in nodes(cold.test, ast.Compare)}
            == {"self.episode_id", "self.attempt_id"} and
            all(isinstance(t.ops[0], ast.Eq) and t.comparators[0].value == 1
                for t in nodes(cold.test, ast.Compare)), 14)
    explicit = one([x for x in nodes(edit, ast.If) if "_SubmissionRequest" in
                    [ast.unparse(call.func) for call in nodes(x, ast.Call)]
                    and "submit_and_evaluate" in ast.unparse(x.test)], 15)
    args = {k.arg: k.value for k in one(calls(explicit, "_SubmissionRequest")).keywords}
    require(args["forced_fallback"].value is False and "tool_call_id" in args and
            isinstance(explicit.body[-1], ast.Break), 15)
    batch = one([x for x in nodes(edit, ast.For) if ast.unparse(x.iter) == "resp.tool_calls"], 15)
    require(one(calls(batch, "json.loads")).lineno < explicit.lineno <
            one(calls(batch, "self._run_tool")).lineno and
            any(nodes(exc, ast.Continue) for exc in nodes(batch, ast.ExceptHandler)), 15)
    require(loop.body[2].lineno < one(calls(edit, "self._maybe_compact")).lineno <
            one(calls(edit, "self.agent_llm.chat")).lineno <
            one(calls(edit, "self.trace.append_llm_call")).lineno < batch.lineno, 15)
    evaluation = method(session, "_run_episode_evaluation")
    ordered(evaluation, "self.executor.kill_all", "self._snapshot_git_episode",
            "self._read_entry_source", "self.grader.grade", "self.trace.append_episode",
            "self.episodes.append", "self._update_best_episode")
    launch = one([x for x in calls(evaluation, "self.executor.exec")
                  if x.args and ast.unparse(x.args[0]) == "req.entry_command"], 16)
    require(one(calls(evaluation, "self._read_entry_source")).lineno < launch.lineno <
            one(calls(evaluation, "self.grader.grade")).lineno, 16)
    record = one([x for x in nodes(evaluation, ast.Dict)
                  if "agent_summary" in field_names(x)], 16)
    require({"forced_fallback", "submission_id", "attempt_id", "train_timed_out",
             "episode_id", "git_commit", "entry_file", "entry_command", "passed"} <=
            field_names(record), 16)
    require(all(x.lineno > one(calls(evaluation, "self.trace.append_episode")).lineno
                for x in calls(evaluation, "self.messages.append"))
            and len(calls(evaluation, "self.messages.append")) == 2, 16)
    flags = {}
    for f in ("_maybe_compact", "_run_edit_window", "_run_episode_evaluation"):
        call = one(calls(method(session, f), "self.trace.append_llm_call"), 17)
        d = call.args[0]
        fields = {k.value: val for k, val in zip(d.keys, d.values)}
        flags[fields["call_type"].value] = (fields["trainable"].value, "attempt_id" in fields)
    require(flags == {"agent_turn": (True, False), "compact": (True, False),
                      "analysis": (False, True)}, 17)
    best = method(session, "_update_best_episode")
    strict = [x.ops[0] for x in nodes(best, ast.Compare)
              if isinstance(x.left, ast.Name) and x.left.id == "cur"]
    require(len(strict) == 2 and {type(op) for op in strict} == {ast.Lt, ast.Gt}, 17)
    ordered(method(session, "run"), "self._run_edit_window",
            "self._run_episode_evaluation", "self._checkpoint")
    trace = trees["src/trace.py"]
    require(not calls(method(trace, "append_llm_call"), "os.fsync"), 18)
    ordered(method(trace, "append_episode"), "f.flush", "os.fsync")
    ordered(method(trace, "save_state"), "f.flush", "os.fsync", "os.replace")
    config = {ast.unparse(x.target): x.value.value for x in nodes(trees["src/config.py"], ast.AnnAssign)
              if isinstance(x.value, ast.Constant)}
    require([config.get(k) for k in ("cold_start_edit_timeout_s", "episode_edit_timeout_s",
            "edit_wall_timeout_s", "max_turns_per_episode", "max_episodes", "session_timeout_s")]
            == [1800, 1200, 3600, 80, 200, 86400], 19)
    prompt = method(trees["src/prompts.py"], "build_authoritative_state_block")
    require(any(ast.unparse(x) == "episodes[-15:]" for x in nodes(prompt, ast.Subscript)), 19)
    tests = trees["tests/test_session.py"]
    require({"ScriptedLLM", "FakeGrader"} <= {x.name for x in nodes(tests, ast.ClassDef)}
            and any("forced_fallback" in ast.unparse(a.test) for a in nodes(tests, ast.Assert)), 19)
    for symbol, member, fields in (("ScriptedLLM", "chat", {"messages", "max_tokens", "tools"}),
                                   ("FakeGrader", "grade", {"submission_path", "exec_ok",
                                                           "results_output_dir"})):
        owner = one([t for t in nodes(tests, ast.ClassDef) if t.name == symbol], 19)
        sig = method(owner, member).args
        require(fields <= {x.arg for x in sig.args + sig.kwonlyargs}, 19)
    return labels


def main(args):
    require(len(args) == 2 and args[0] in ("--repo", "--tree"), 2)
    trees = source(Path(args[1]).resolve(), args[0] == "--tree")
    labels = inspect_contract(trees)
    return dict(code=0, checked_files=len(trees), distinct_reasons=len(labels))


if __name__ == "__main__":
    try:
        out = main(sys.argv[1:])
    except Failure as exc:
        out = {"code": exc.args[0]}
    except Exception:
        out = {"code": 99}
    print(json.dumps(out))
    raise SystemExit(int(bool(out["code"])))

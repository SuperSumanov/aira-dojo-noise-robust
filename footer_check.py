"""Edit-budget footer at the next request boundary. Synthetic inputs, no service."""
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace as Box

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from isolated_window import Window, Halt, check
    from pinned_functions import suite
except Exception:
    if __name__ != "__main__":
        raise
    print(json.dumps({"code": 3}))
    raise SystemExit(1)


class Probe(Window):
    def __init__(self, labels, code, remaining, file_call):
        super().__init__("tail", False, labels, code)
        self.cfg.cold_start_edit_timeout_s = 1800
        self.cfg.episode_edit_timeout_s = 1200
        self.cfg.edit_wall_timeout_s = 3600
        self.cfg.max_turns_per_episode = 80
        self.cfg.compact_trigger_tokens = 120000
        self.cfg.compact_context_limit_tokens = 160000
        self.episode_id = 2
        self.attempt_id = 1
        self.agent_tools = ("read_file",)
        self.edit_elapsed_s = 1200. - remaining
        self.edit_wall_s = 1350.
        self.session_elapsed_s = 2700.
        self.file_call = file_call
        self.count = self.trace_count = self.saved = self.actions = 0
        self.last_prompt_tokens = 8
        self.outcome = None
        check(self._current_edit_budget_s() == 1200 and
              self._status_footer.__func__.__code__.co_firstlineno == 375 and
              self._run_edit_window.__func__.__code__.co_firstlineno == 442, 601)

    def chat(self, *, messages, max_tokens, tools=None, **kwargs):
        check(tools == self.agent_tools and self.count < 2, 602)
        self.count += 1
        if self.count == 2:
            # Only the most recent new message. Never answer the second request.
            last = messages[-1]
            numbers = re.findall(r"remaining ([0-9]+)s", last["content"])
            check(len(numbers) == 1, 603)
            self.outcome = [last["role"], int(numbers[0]), "[Warning:" in last["content"],
                            self._current_edit_budget_s() - self.edit_elapsed_s]
            raise Halt
        self.elapsed += 1.
        assistant = dict(role="assistant", content="fixed")
        calls = []
        if self.file_call:
            item = Box(name="read_file", arguments=json.dumps({"path": "memory-only"}), id="t")
            calls.append(item)
            assistant["tool_calls"] = [dict(id="t", type="function",
                                             function=dict(name="read_file", arguments=item.arguments))]
        return Box(assistant_message=assistant, tool_calls=calls, content="fixed",
                   reasoning_content=None, prompt_tokens=8, completion_tokens=1,
                   finish_reason="stop", duration_s=1., raw_extra={})

    def append_llm_call(self, row):
        self.trace_count += 1
        self.elapsed += 2.  # identical artificial non-model part of one step

    def save_state(self, state):
        self.saved += 1

    def _run_tool(self, name, args):
        check((name, args) == ("read_file", {"path": "memory-only"}) and self.file_call, 604)
        self.actions += 1
        return "fixed", None


def counts(repo):
    # Require a local worktree or bare repository. No discovery in a parent.
    check(repo.is_dir() and ((repo / ".git").exists() or
          ((repo / "HEAD").is_file() and (repo / "objects").is_dir())), 10)
    labels, code = suite(repo, footer=True)
    rows = []
    for start, file_call, expected in ((181, True, ["tool", 181, False, 179]),
                                       (181, False, ["user", 179, True, 179]),
                                       (183, True, ["tool", 183, False, 181])):
        probe = Probe(labels, code, start, file_call)
        try:
            probe._run_edit_window()
            raise ValueError(607)
        except Halt:
            pass
        check((probe.count, probe.trace_count, probe.saved, probe.actions, probe.compactions)
              == (2, 1, 1, int(file_call), 0), 608)
        check((probe.elapsed, probe.edit_wall_s, probe.session_elapsed_s)
              == (3., 1353., 2703.), 609)
        check(probe.outcome == expected, 610)
        _, shown, warning, remaining = probe.outcome
        rows.append(dict(start_s=start, shown_s=shown, warning=warning, next_s=int(remaining)))
    return dict(code=0, cases=len(rows), rows=rows)


if __name__ == "__main__":
    try:
        check(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
              and __debug__ and len(sys.argv) == 3 and sys.argv[1] == "--repo"
              and sys.argv[2].strip(), 2)
        for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            os.environ.pop(key, None)
        os.environ.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
                          GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never",
                          GIT_OPTIONAL_LOCKS="0")
        result = counts(Path(sys.argv[2]).resolve())
    except Exception as exc:
        result = {"code": exc.args[0] if exc.args and type(exc.args[0]) is int else 99}
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(bool(result["code"])))

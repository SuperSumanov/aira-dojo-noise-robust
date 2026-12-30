"""Fixed-revision synthetic session adapter. Requires an isolated, vetted Linux caller."""

# SHA-256 of H=2488956e session.py constant commands, not arbitrary shell prefixes.
_HARDWARE = "bfdaef3fc9ed4711e4720ac4a5826ee8cb16748f5f19f0ea8f0bb72817971a1c"
_INIT = "b543dba13a39b4f93214460852041033dffa46c86266bb8ba72c3486fc27b9ef"
_FIRST = "e7b6d301f14b8bb9a5ecb5c3b44549751548fc386473df6a6cd73898688b024b"
_ADD = "c942c8c34ef080542c9570c072f220d3db62ce9ecb0fdbd39d3603f3914a83ce"
_SHOW = "f54b48e24d9d1c7f2138306e9b924a413e41581e47f43d645c7ab7ac360efb18"
_SNAPSHOT = "ef528d07df7e487758fcbb5a39063751479b5b144b77f3f1502cff321c3fcafb"
_TAG = "51767046920f562a4ce0ccd02308f38c05ca0c6d43552cf68692bc93fd0f02a5"
_TASK = "d473ab15e2d8232199e4df775a8ca725a736045ac34def5db2e444a4cb3a0226"  # public task identity
_ENTRY = ". ./probe.sh"
_BEFORE = "part=before\nprintf 'observed:%s\\n' \"$part\"\nprintf 'proof,%s\\n' \"$part\" > submission.csv\n"
_OBS = "observed:after"
_PROOF = b"proof,after\n"


def _check(condition):
    if not condition:
        raise ValueError("contract")


def _digest(text):
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bound_tag(command, short, head, expected):
    """Only the verified revision field varies. No command is rebuilt or returned."""
    import re
    if (not re.fullmatch("[0-9a-f]{40}", head) or not re.fullmatch("[0-9a-f]{7,40}", short)
            or not head.startswith(short)):
        return False
    end = 26 + len(short)
    if len(command) != end + 1 or command[26:end] != short:
        return False
    return _digest(command[:26] + "<COMMIT>" + command[end:]) == expected


def _process(result, entry=False):
    _check(result["exit_code"] == 0 and not result["timed_out"])
    _check(not result["truncated_bytes"] and not result["stderr"])
    if entry:
        _check(result["stdout"] == _OBS + "\n")


def _receipt(path, slot, data, exec_ok, submitted, graded):
    _check(exec_ok and submitted == 1 and not graded)
    _check(path == slot and data == _PROOF)


def _feedback(messages):
    import json
    edit_msg, msg = messages[-2:]
    _check(edit_msg["role"] == "tool" and edit_msg["tool_call_id"] == "change")
    _check(msg["role"] == "tool" and msg["tool_call_id"] == "send")
    _check(_OBS in msg["content"] and "fixture-audited" in msg["content"])
    _check(_OBS not in json.dumps(messages[:-1]))


def _read(path):
    import os
    import stat
    info = path.lstat()
    _check(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode))
    _check(info.st_uid == os.getuid() and info.st_nlink == 1)
    return path.read_bytes()


def _head(work):
    import re
    git = work / ".git"
    ref = _read(git / "HEAD").decode("ascii").strip()
    _check(re.fullmatch(r"ref: refs/heads/[A-Za-z0-9_-]+", ref))
    value = _read(git / ref[5:]).decode("ascii").strip()
    _check(re.fullmatch(r"[0-9a-f]{40}", value))
    return value


def _environment(root):
    import os
    import stat
    from pathlib import Path
    env = os.environ
    _check(root.resolve(strict=True) == root and ":" not in str(root))
    _check(root.is_dir() and root.stat().st_uid == os.getuid())
    _check(stat.S_IMODE(root.stat().st_mode) == 0o700 and not any(root.iterdir()))
    _check(env["PATH"] in ("/usr/bin", "/usr/bin:/bin"))
    _check({k: v for k, v in env.items() if k.startswith("GIT_")} ==
           {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
    _check(not any(k.startswith(("BASH_", "LD_")) or
                   k in {"ENV", "SHELLOPTS", "BASHOPTS", "CDPATH"} for k in env))
    for key in ("HOME", "TMPDIR"):
        p = Path(env[key])
        _check(p.is_absolute() and p.is_dir() and not p.resolve().is_relative_to(root))
        _check(p.stat().st_uid == os.getuid() and not (p.stat().st_mode & 0o077))


def run_smoke(cfg, root):
    """Caller owns provenance, clean process environment, limits, teardown and receipt."""
    import logging
    import os
    from pathlib import Path
    stage = "env"

    def mark(name):
        nonlocal stage
        stage = name

    try:
        root = Path(root)
        _environment(root)
        templates = root / "templates"
        templates.mkdir(mode=0o700)
        previous = logging.root.manager.disable
        try:
            logging.disable(logging.CRITICAL)
            os.environ["GIT_CEILING_DIRECTORIES"] = str(root)
            os.environ["GIT_TEMPLATE_DIR"] = str(templates)
            return _session(cfg, root, mark)
        finally:
            os.environ.pop("GIT_TEMPLATE_DIR", None)
            os.environ.pop("GIT_CEILING_DIRECTORIES", None)
            logging.disable(previous)
    except Exception:
        return {"ok": False, "stage": stage}


def _session(cfg, root, mark):
    mark("bind")
    import json
    import os
    from dataclasses import replace
    from persistent_agent.src.evaluation import GradeResult
    from persistent_agent.src.executor import daemon
    from persistent_agent.src.executor.client import ExecutorClient
    from persistent_agent.src.llm_client import LLMResponse, ToolCall
    from persistent_agent.src.session import PersistentSession, _DEFAULT_GITIGNORE

    _check(_digest(cfg.competition_id) == _TASK and cfg.max_episodes >= 2)
    work, output = root / "work", root / "output"
    work.mkdir(mode=0o700)
    output.mkdir(mode=0o700)
    entry, slot = work / "probe.sh", work / "submission.csv"
    with entry.open("x", encoding="ascii") as f:
        f.write(_BEFORE)
    state = daemon.DaemonState(workspace=work, auth_token="")
    edit = {"path": entry.name, "old_str": "part=before", "new_str": "part=after"}
    after = _BEFORE.replace(edit["old_str"], edit["new_str"]).encode()
    submit = {"entry_command": _ENTRY, "entry_file": entry.name,
              "submission_path": slot.name, "summary": "Synthetic receipt only."}
    counters = {"submitted": 0, "graded": 0, "reviewed": 0}
    initial = snapshot = ""
    restoring = answered = edited = False

    class Direct(ExecutorClient):
        def __init__(self):
            pass  # No HTTP opener or endpoint.

        def _request(self, method, route, payload=None, timeout_s=30.0):
            nonlocal edited
            _check(method == "POST")
            if route == "/exec":
                return self._exec(payload)
            _check(not restoring)
            if route == "/kill_all":
                _check(not state._active_pgids)
                return {"killed": state.kill_all()}
            if route == "/edit_file":
                mark("edit")
                _check(not edited and payload == edit and _read(entry) == _BEFORE.encode())
                result = daemon.ROUTES[route](state, payload)
                _check(_read(entry) == after)
                edited = True
                return result
            _check((route == "/list_files" and payload["path"] == ".") or
                   (route == "/read_file" and payload["path"] == entry.name) or
                   (route == "/write_file" and payload == {
                       "path": ".gitignore", "content": _DEFAULT_GITIGNORE}))
            return daemon.ROUTES[route](state, payload)

        def _exec(self, payload):
            nonlocal initial, snapshot
            cmd = payload["command"]
            key = _digest(cmd)
            if key == _HARDWARE:
                return {"stdout": "SYNTHETIC HARDWARE (not measured)"}
            if cmd == _ENTRY:
                mark("exec")
                _check(not restoring and edited and snapshot and not counters["submitted"])
                _check(_read(entry) == after and not os.path.lexists(slot))
                counters["submitted"] += 1
            else:
                mark("git")
                _check(not restoring or key == _INIT)
                _check(key in {_INIT, _FIRST, _ADD, _SHOW, _SNAPSHOT} or
                       (snapshot and _bound_tag(cmd, snapshot, _head(work), _TAG)))
                if key != _INIT or restoring:
                    _check((work / ".git").is_dir() and not (work / ".git").is_symlink())
            result = daemon.handle_exec(state, payload)
            _process(result, cmd == _ENTRY)
            if cmd == _ENTRY:
                _check(_read(slot) == _PROOF)
            elif key == _FIRST:  # Original init commit and show can mask errors.
                initial = _head(work)
            elif key == _SNAPSHOT:
                head = _head(work)
                short = result["stdout"].strip()
                _check(initial and head != initial and len(short) >= 7 and head.startswith(short))
                snapshot = short
            elif key == _SHOW:
                _check(entry.name in result["stdout"])
            return result

    def reply(*calls):
        commands = [ToolCall(i, name, json.dumps(args)) for i, name, args in calls]
        history = [{"type": "function", "id": c.id,
                    "function": {"name": c.name, "arguments": c.arguments}} for c in commands]
        return LLMResponse(content="", reasoning_content=None, tool_calls=commands,
                           finish_reason="tool_calls", prompt_tokens=0, completion_tokens=0,
                           total_tokens=0, duration_s=0.0, assistant_message={
                               "role": "assistant", "content": "", "tool_calls": history})

    class Observed(Exception):
        pass

    class Agent:
        def chat(self, *, messages, **kwargs):
            nonlocal answered
            if restoring:
                mark("feedback")
                _feedback(messages)
                raise Observed
            _check(not answered and _OBS not in json.dumps(messages))
            answered = True
            return reply(("change", "edit_file", edit), ("send", "submit_and_evaluate", submit))

    class Receiver:
        task_description = "Synthetic execution receipt; no competition data or scores."
        lower_is_better = True
        public_data_dir = None

        def grade(self, *, submission_path, results_output_dir, exec_ok):
            mark("grade")
            _receipt(submission_path, slot, _read(slot), exec_ok,
                     counters["submitted"], counters["graded"])
            counters["graded"] += 1
            return GradeResult(valid_submission=True, test_score=None, warmup_score=None,
                               warmup_feedback={}, report={})

    class Reviewer:
        def chat(self, *, messages, **kwargs):
            mark("review")
            _check(counters["graded"] == 1 and not counters["reviewed"])
            _check(not os.path.lexists(slot) and _OBS in messages[-1]["content"])
            counters["reviewed"] += 1
            return reply(("audit", "submit_review", {
                "is_bug": False, "summary": "fixture-audited", "metric": None}))

    def make(config, resume):
        return PersistentSession(cfg=config, executor=Direct(), agent_llm=Agent(),
                                 analysis_llm=Reviewer(), grader=Receiver(),
                                 working_dir=work, output_dir=output, resume=resume)

    mark("init")
    first = make(replace(cfg, max_episodes=1), False)
    records = first.run()
    mark("settle")
    _check(len(records) == 1 and len(first.episodes) == 1 and first.best_episode is None)
    record = records[0]
    _check(record["passed"] and not record["analysis_skipped"] and not record["forced_fallback"])
    _check(record["cv_metric"] is record["warmup_score"] is record["test_score"] is None)
    _check(record["git_commit"] == snapshot and snapshot and not record["git_error"])
    _check(all(x == 1 for x in counters.values()) and not first.compactions)
    _feedback(first.messages)
    mark("git")
    head = _head(work)
    _check(head.startswith(snapshot))
    for tag in ("ep001-a01", "episode-001"):
        _check(_read(work / ".git" / "refs" / "tags" / tag).decode().strip() == head)

    mark("restore")
    checkpoint = first.trace.state_path
    saved = _read(checkpoint)
    restoring = True
    second = make(cfg, True)
    mark("restore")
    _check((second.episode_id, second.attempt_id, second.submission_id) == (2, 1, 1))
    _check(second.episodes == first.episodes and second.best_episode is None)
    _check(second.messages == first.messages and _read(checkpoint) == saved)
    try:
        second.run()
    except Observed:
        pass
    else:
        raise ValueError("missing request")
    mark("close")
    _check(not state._active_pgids and not os.path.lexists(slot))
    _check(not second.compactions and second.turn_id == first.turn_id + 1)
    _check(_head(work) == head and _read(entry) == after and _read(checkpoint) == saved)
    return {"ok": True, "stage": "done", **counters, "restored": True, "best_empty": True}

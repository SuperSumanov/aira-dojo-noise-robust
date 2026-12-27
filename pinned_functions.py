"""Reviewed, pinned control functions only. No project imports, CLI or runtime setup."""
import __future__
import ast
import copy
import json
import re
from types import SimpleNamespace as Box
import pin_check as pin


def selected(tree, first, last):
    """Keep only complete contiguous statements, never a partial parent statement."""
    matches = [n for n in ast.walk(tree) if isinstance(n, ast.stmt) and
               first <= n.lineno <= n.end_lineno <= last]
    out = [n for n in matches if not any(
        p is not n and p.lineno <= n.lineno and n.end_lineno <= p.end_lineno for p in matches)]
    out.sort(key=lambda n: n.lineno)
    pin.require(out and out[0].lineno == first and out[-1].end_lineno == last, 70)
    return out


def suite(repo, wire=False, session_loop=False, *, footer=False):
    pin.require(not (wire and session_loop),70)
    pin.require(not footer or (footer is True and not wire and not session_loop), 70)
    trees = reviewed_trees(repo)
    labels = pin.inspect_contract(trees)
    session = trees["src/session.py"]
    client = trees["src/llm_client.py"]
    methods = []
    for name in ("_run_edit_window", "_current_edit_budget_s", "_trim_messages_for_hard_limit",
                 "_checkpoint", "_update_best_episode"):
        fn = pin.method(session, name)
        pin.require(not fn.decorator_list, 70)
        methods.append(fn)
    edit = methods[0]
    pin.require((edit.lineno, edit.end_lineno) == (442, 582), 70)
    if footer:
        fn = pin.method(session, "_status_footer")
        pin.require((fn.lineno, fn.end_lineno) == (375, 390) and not fn.decorator_list, 70)
        pin.require({ast.unparse(n.func) for n in pin.nodes(fn, ast.Call)}
                    == {"self._current_edit_budget_s", "_estimate_tokens", "int", "max"}, 71)
        methods.append(fn)
    compact = copy.deepcopy(pin.method(session, "_maybe_compact"))
    # No command construction or execution. Supply both display-only variables in memory.
    omit = [s for s in compact.body if s.lineno in (339, 340)]
    pin.require(len(omit) == 2 and all(pin.calls(x, "self.executor.exec") for x in omit), 70)
    compact.body = [s for s in compact.body if s not in omit]
    groups = dict(
        functions=methods+[compact]+selected(client, 21, 23)+[pin.method(client, "_parse_qwen_xml_tool_calls")],
        shape=selected(client, 310, 350),
        receipt=selected(session, 718, 805),
        advance=selected(session, 841, 848),
        restore=selected(session, 216, 230),
    )
    extra_calls = set()
    extra_attributes = set()
    if session_loop:
        loop = pin.method(session, "run")
        pin.require((loop.lineno, loop.end_lineno) == (832,849)
                    and not loop.decorator_list, 70)
        # Only the reviewed loop. Its evaluation hook is always a fixture.
        groups["functions"].append(loop)
        groups["verdict"] = selected(session,715,715)
        extra_attributes.update({"_run_edit_window", "_run_episode_evaluation"})
    if wire:
        # Pure value transformations only. The request path ends before the transport.
        for name, first, last in (("_split_thinking",52,58),
                                  ("_format_qwen_tools_block",114,166),
                                  ("_to_qwen_xml_wire_messages",169,219)):
            fn=pin.method(client,name)
            pin.require((fn.lineno,fn.end_lineno)==(first,last) and not fn.decorator_list,70)
            groups["functions"].append(fn)
        groups["shape"] = selected(client,299,350)
        groups["request"] = selected(client,249,274)
        extra_calls = {"getattr","set","_split_thinking","_format_qwen_tools_block",
                       "_to_qwen_xml_wire_messages"}
        extra_attributes = {"items","insert","split","removeprefix","setdefault"}
    code = {}
    for group, body in groups.items():
        module = ast.Module(body=body, type_ignores=[])
        pin.require(not any(isinstance(n, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal,
                                          ast.ClassDef, ast.With, ast.AsyncWith))
                            for n in ast.walk(module)), 71)
        for item in pin.nodes(module, ast.Call):
            call = item.func
            if isinstance(call, ast.Name):
                pin.require(call.id in {"list", "float", "bool", "dict", "int", "str", "max", "min",
                            "len", "round", "range", "isinstance", "_SubmissionRequest", "ToolCall",
                            "_parse_qwen_xml_tool_calls", "_estimate_tokens", "clean_and_truncate",
                            "build_authoritative_state_block"} | extra_calls, 71)
            elif isinstance(call, ast.Attribute):
                pin.require(call.attr in {"get", "append", "extend", "pop", "strip", "group", "startswith",
                            "endswith", "info", "loads", "dumps", "compile", "finditer", "search", "join",
                            "save_state", "uuid4", "monotonic", "chat", "append_llm_call", "append_episode",
                            "_checkpoint", "_run_tool", "_status_footer", "_maybe_compact",
                            "_update_best_episode", "_current_edit_budget_s", "_trim_messages_for_hard_limit"}
                            | extra_attributes, 71)
            else:
                raise pin.Failure(71)
        code[group] = compile(module, "<reviewed-"+group+">", "exec",
                              flags=__future__.annotations.compiler_flag, dont_inherit=True)
    return labels, code


def reviewed_trees(repo):
    saved = pin.BLOBS
    pin.BLOBS = {**saved, "src/llm_client.py": "a4565c10b9db15ad0bce5c4fb2fbb100efa22ec8"}
    try:
        return pin.source(repo)
    finally:
        pin.BLOBS = saved


def bind(session, code, json_boundary):
    safe = {fn.__name__: fn for fn in (str, float, int, bool, list, dict, max, min, round,
                                      range, len, isinstance)}
    if "request" in code:
        safe.update(set=set, getattr=getattr)
    env = dict(__builtins__=safe, self=session, time=session.clock, log=Box(info=lambda *_: None),
               json=json_boundary, re=re, uuid=Box(uuid4=session.fresh_id), ToolCall=Box,
               git_status="", recent_commits="", build_authoritative_state_block=lambda **_: "fixed-state",
               COMPACT_USER_PROMPT="compact", clean_and_truncate=lambda *_a, **_kw: "",
               _estimate_tokens=lambda _: 8,
               _SubmissionRequest=lambda **kw: Box(**dict({"tool_call_id": None}, **kw)))
    # Only pinned functions are compiled, with inert host interfaces.
    exec(code["functions"], env)
    if "_status_footer" in env:
        session._status_footer = env["_status_footer"].__get__(session)
    for key in ("_run_edit_window", "_current_edit_budget_s", "_trim_messages_for_hard_limit",
                "_checkpoint", "_maybe_compact", "_update_best_episode"):
        setattr(session, key, env[key].__get__(session))
    if "verdict" in code:
        session.control_loop = env["run"].__get__(session)
    def part(name, **local):
        scope = {**env, **local}
        exec(code[name], scope)
        return scope
    return part

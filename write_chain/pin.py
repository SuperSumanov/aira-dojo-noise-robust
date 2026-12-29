"""Pin the four reviewed objects and construct a closed in-memory method table."""
import __future__
import ast
from dataclasses import dataclass, field
import hashlib
import json
import re
import sys
import textwrap
from types import ModuleType
from typing import Any

COMMIT = "2488956ea6f3d1725d3a2638d8ef216d7787f2a0"
PREFIX = "src/persistent_agent/src/"
FILES = (
    ("llm_client.py", 15417, "39029403028829dcdfeca9183f5596c52cf840e4",
     "3eff14369f548135efb78d499f90388c2fee6fcaa93fd6a37cb53c89179710df", (
        (21, 23, "85ac4e80375d476fcbd54931319a1ccd82656e7a7671d9ca83b392f3251f7d07"),
        (26, 44, "2ee1907510dd14fbfc3ef6a5da2c2ff3c6f3da374ffc3de558752caebc1946dd"),
        (52, 111, "1e5eb5e97b9827f4a9cd8570317ad2067e1c58783c3dd80d38d3504e7cc83522"),
        (169, 219, "3df7158a522ace1133c4b2ce706309ed3afabc2090d470ebb80085bdc2d4c884"),
        (238, 381, "00c5d1254fbac61eb256170a69c2043aa2b99409b5e89899b3d59385e14ec9c8"),
    )),
    ("session.py", 35232, "bc9e6609f9d3c2b5e9141d127eeea211ffa6b296",
     "acf500d8c2362a712388c33e9e76d88ef8891424846755c452563f6764a703fe", (
        (390, 438, "1500bd864865fb783ac82e4a59384b6b2043e4fb8772f66e729674dea7941582"),
        (440, 501, "9f55d2cd70fc8629be3d6ebf33efeed7c2b7eaf4ef2bdab6b33a91a6c8303517"),
        (516, 562, "07558354c5fa18b9d86a5d3ce8099c309d0ffac50354af0fb636af3deb85819c"),
        (606, 695, "1bfbbffeef3a0558795c1f85e41c5ed09d2cdf0534247e6684c4b462d3e173e6"),
        (698, 827, "d8aecc72579f8a5869cb58054e6925f77ef8deef07ab6ef535a0571c66ca732b"),
    )),
    ("executor/daemon.py", 19277, "27e4c3e9308bf929bcbed83405d6a3f30d9171d3",
     "aef248c9c2697a8b52845d5acac83040a593c559357bf8ea0d000b690b498574", (
        (243, 269, "0291ff4d8a88bcceec66082d47073c73f5b955221d04b8fcad359ea3441243ba"),
        (479, 480, "3ca8baec9fc6516bac44355496b7876ed41d269b73c652dcc1a8692b6962516c"),
    )),
    ("executor/client.py", 4014, "f6e77eacfc68a325dbb8747521991d23d14f2a0e",
     "a4da06e845f0afd3802c6570e718002a14bb5eb0ee3c11343f9658f9bd544d94", (
        (43, 51, "e174ead10cb0b0f1d80e748f4ee5fbabb17e89c81bc627473ae285177c0b2dfa"),
    )),
)
# CPython 3.12.7 AST structure anchors include the two stop-only branches.
SHAPES = (
    "43269159d56e9d8fc6f5330bd3aec1fca29aa96253d97416c8cc80f052c9a1e4",
    "bd643b1e30bc2d4279dcb88a41770fd42a54087e4415e2eb96ca435bc6af4e05",
    "db290ad7063850326a1b30fdee84c54b0138e1bcc5b7b4ca538b1f502148e4c5",
    "6c80dafd434c822130b15eba76bf4b2921c5dd5795d161bfc4817724179e8cb6",
    "ba0afea3e9c05c6b6caeec1505e408af558c92c113fea40648023f0ad7ff3fc9",
    "8443f01d98ce50af5ef64d666b61aff541e9d34b7e89ebc0a4d6211f023e320d",
    "a42f88c460aaee60f0a6e8f7d35cbbe7b803cf42d6e9e61b40ed46699409f984",
    "d4c05eaf3010cb583729f89b0114cb2b61d63a3344fe13d718b80f7798af538a",
    "5ac4f7f0fb74d2d417446589c23f27fd9c8d233c308f90b13527b93c7c53b812",
)
CALLS = (
    "re.compile",
    "field",
    "Call.strip ToolCall _QWEN_FN_RE.search _QWEN_PARAM_RE.finditer _TOOL_CALL_RE.finditer "
    "after.strip before.removeprefix calls.append fn_match.group isinstance json.dumps json.loads "
    "match.group obj.get pm.group text.split uuid.uuid4 val_raw.endswith val_raw.startswith val_raw.strip",
    "BinOp.strip Constant.join Subscript.startswith _format_qwen_tools_block blocks.append "
    "isinstance json.dumps json.loads msg.get param_xml.append parsed_args.items str tools_block.strip "
    "wire.append wire.insert",
    "LLMResponse ToolCall _parse_qwen_xml_tool_calls _split_thinking _to_qwen_xml_wire_messages "
    "choice.logprobs.model_dump ctk.setdefault dict extra_body.get getattr int len log.warning min "
    "msg.model_extra.get range raw_tool_calls.append round self._client.chat.completions.create "
    "time.monotonic time.sleep tool_calls.append",
    "args.get clean_and_truncate float format_exec_observation int max min self._current_edit_budget_s "
    "self.executor.edit_file self.executor.exec self.executor.read_file self.executor.read_image "
    "self.executor.write_file",
    "OutOfScope _SubmissionRequest args.get json.loads list log.info pending_vision.append "
    "self._checkpoint self._current_edit_budget_s self._maybe_compact self._run_tool self._status_footer "
    "self.agent_llm.chat self.messages.append self.messages.extend self.trace.append_llm_call "
    "str time.monotonic",
    "AnalysisResult BinOp.resolve Constant.join OutOfScope bool clean_and_truncate feedback_lines.append "
    "float format_exec_observation int json.dumps log.info results.append round run_readonly_analysis "
    "self._checkpoint self._read_entry_source self._run_edit_window self._run_episode_evaluation "
    "self._snapshot_git_episode self._update_best_episode self.best_episode.get self.episodes.append "
    "self.executor.exec self.executor.kill_all self.executor.read_file self.grader.grade "
    "self.messages.append self.trace.append_episode self.trace.append_llm_call sub_path.exists "
    "sub_path.is_relative_to sub_path.unlink time.monotonic",
    "FileNotFoundError PermissionError ValueError _display_path _is_under_readonly_data "
    "_resolve_workspace_path isinstance len path.is_file path.read_text path.write_text payload.get "
    "text.count text.replace updated.encode updated.splitlines",
)
FIXTURES = frozenset("""uuid time log _format_qwen_tools_block APIConnectionError APIStatusError
APITimeoutError ExecutorError _SubmissionRequest AnalysisResult _display_path _is_under_readonly_data
_resolve_workspace_path format_exec_observation clean_and_truncate run_readonly_analysis""".split())


class OutOfScope(BaseException):
    pass


def need(ok, reason):
    if not ok:
        raise OutOfScope(reason)


def sources(stream):
    raw = stream.read(73941)
    need(len(raw) == 73940 and stream.read(1) == b"", "length")
    fragments = {}
    pos = 0
    for i, (_, n, oid, expected, spans) in enumerate(FILES):
        blob = raw[pos:pos+n]
        pos += n
        need(hashlib.sha256(blob).hexdigest() == expected, "source")
        need(hashlib.sha1(b"blob "+str(n).encode("ascii")+b"\0"+blob).hexdigest() == oid, "object")
        lines = blob.splitlines(keepends=True)
        for lo, hi, sha in spans:
            data = b"".join(lines[lo-1:hi])
            need(hashlib.sha256(data).hexdigest() == sha, "fragment")
            if i < 2 or (i == 2 and lo == 243):
                fragments[i,lo] = data.decode("utf8")
    need(pos == len(raw) and len(fragments) == 11, "scope")
    texts = [fragments[0,n] for n in (21,26,52,169,238)]
    texts += [fragments[1,390],
              fragments[1,440]+"                raise OutOfScope()\n"+fragments[1,516],
              fragments[1,606]+"        if passed:\n            raise OutOfScope()\n"+fragments[1,698],
              fragments[2,243]]
    return tuple(textwrap.dedent(t) for t in texts)


def target(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return target(node.value)+"."+node.attr
    return type(node).__name__


def validate(index, text):
    tree = ast.parse(text, filename="<reviewed>")
    need(hashlib.sha256(ast.dump(tree).encode()).hexdigest() == SHAPES[index], "shape")
    found = set()
    for node in ast.walk(tree):
        need(not isinstance(node, (ast.Import, ast.ImportFrom, ast.Lambda, ast.Starred,
                                  ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.With)), "syntax")
        if isinstance(node, ast.Attribute):
            need(not node.attr.startswith("__"), "attribute")
        if isinstance(node, ast.Call):
            name = target(node.func)
            found.add(name)
            for kw in node.keywords:
                if kw.arg is None:
                    need(index == 4 and name == "self._client.chat.completions.create"
                         and target(kw.value) == "kwargs", "expansion")
            if name == "getattr":
                need(len(node.args) == 3 and isinstance(node.args[1], ast.Constant)
                     and node.args[1].value in ("reasoning_content","status_code"), "lookup")
    need(found == set(CALLS[index].split()), "call")
    return tree


def load(stream, fixtures):
    need(sys.version_info[:3] == (3,12,7) and set(fixtures) == FIXTURES, "version")
    blocks = sources(stream)
    trees = [validate(i, text) for i,text in enumerate(blocks)]
    need(len(trees) == 9 and "_write_boundary" not in sys.modules, "assembly")
    module = ModuleType("_write_boundary")
    scope = vars(module)
    sys.modules[module.__name__] = module  # dataclasses must see their own namespace
    allowed = dict(__build_class__=__build_class__, bool=bool, dict=dict, int=int, str=str,
                   float=float, list=list, tuple=tuple, isinstance=isinstance, len=len, range=range,
                   getattr=getattr, min=min, max=max, round=round, Exception=Exception,
                   ValueError=ValueError, TypeError=TypeError, KeyError=KeyError,
                   FileNotFoundError=FileNotFoundError, PermissionError=PermissionError)
    scope.update(__builtins__=allowed, Any=Any, re=re, json=json, dataclass=dataclass,
                 field=field, OutOfScope=OutOfScope, **fixtures)
    for tree in trees:
        exec(compile(tree, "<reviewed>", "exec", flags=__future__.annotations.compiler_flag,
                     dont_inherit=True), scope)
    return module

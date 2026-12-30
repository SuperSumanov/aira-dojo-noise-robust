"""Measure text fidelity and edit rejection stage, without a live transport."""
import hashlib
import json
import sys
from types import SimpleNamespace

PIN = "7eee3e70b5f51c619fbe56e10ef7af1aeb856a372ab9c1bb1e3197e86cf5a236"
# Name, initial file, old/new fields, intended file (or rejection), expected stage.
CASES = (
    ("scalar", "limit=7", "7", "8", "limit=8", "write"),
    ("context", "limit=7", "limit=7", "limit=8", "limit=8", "write"),
    ("json_text", "limit=7", "7", "8", "limit=8", "write"),
    ("new_scalar", "limit=7", "limit=7", "8", "8", "write"),
    ("list", "x=[7]", "[7]", "[8]", "x=[8]", "write"),
    ("boolean", "x=true", "true", "false", "x=false", "write"),
    ("null", "x=null", "null", "none", "x=none", "write"),
    ("spaces", "  k=7  \n", "  k=7  ", "  k=8  ", "  k=8  \n", "write"),
    ("empty", "item", "", "other", None, "before_read"),
    ("missing", "item", "absent", "other", None, "after_read"),
    ("repeated", "item item", "item", "other", None, "after_read"),
    ("json_number", "item", "item", 8, None, "before_read"),
)


def _need(ok):
    if not ok:
        raise RuntimeError("incomplete fixture")


def _wire(name, fields):
    if name.startswith("json_"):
        inner = json.dumps({"name": "edit_file", "arguments": fields})
    else:
        params = (f"<parameter={k}>\n{v}\n</parameter>" for k, v in fields.items())
        inner = "<function=edit_file>\n" + "\n".join(params) + "\n</function>"
    return "<tool_call>\n" + inner + "\n</tool_call>"


class Text:
    def __init__(self, initial):
        self.body = initial
        self.checked = self.reads = self.writes = 0

    def is_file(self):
        self.checked += 1
        return True

    def read_text(self, *, encoding):
        _need(encoding == "utf-8")
        self.reads += 1
        return self.body

    def write_text(self, value, *, encoding):
        _need(encoding == "utf-8" and type(value) is str)
        self.writes += 1
        self.body = value


def _field(actual, wanted):
    if type(actual) is not type(wanted):
        return "type"
    return "same" if actual == wanted else "value"


def _observe(parse, edit, name, initial, old, new, expected, wanted):
    fields = {"path": "virtual", "old_str": old, "new_str": new}
    call, = parse(_wire(name, fields))
    _need(call.name == "edit_file")
    args = json.loads(call.arguments)
    _need(type(args) is dict and args.keys() == fields.keys() and args["path"] == "virtual")
    changes = [_field(args[k], fields[k]) for k in ("old_str", "new_str")]
    text = Text(initial)
    try:
        edit(text, args)
    except ValueError:
        _need(text.writes == 0 and text.body == initial and text.reads in (0, 1))
        stage = "after_read" if text.reads else "before_read"
    else:
        _need(text.reads == text.writes == 1)
        stage = "write"
    _need(text.checked == 1)
    ok = (changes == ["same", "same"] and stage == wanted and
          text.body == (initial if expected is None else expected))
    return {"old": changes[0], "new": changes[1], "stage": stage, "ok": ok}


def diagnose(parse, edit):
    """Trusted callbacks only. Incomplete evidence never yields a verdict."""
    rows = {}
    for case in CASES:
        try:
            rows[case[0]] = _observe(parse, edit, *case)
        except Exception:
            return {"complete": False, "contract_met": None, "cases": rows}
    return {"complete": True, "contract_met": all(r["ok"] for r in rows.values()), "cases": rows}


def pinned(pin_bytes, stream):
    """Optional offline integration: caller owns authorization, provenance and limits."""
    _need(sys.version_info[:3] == (3, 12, 7) and sys.flags.isolated and
          sys.flags.no_site and sys.dont_write_bytecode)
    _need(type(pin_bytes) is bytes and hashlib.sha256(pin_bytes).hexdigest() == PIN)
    # The only loader accepted is the existing, unmodified sibling component.
    scope = {"__name__": "_reviewed_loader"}
    exec(compile(pin_bytes, "<reviewed-loader>", "exec", dont_inherit=True), scope)

    def unused(*args, **kwargs):
        raise RuntimeError("unexpected integration path")

    def resolve(state, path):
        _need(type(state) is Text and path == "virtual")
        return state

    serial = iter(range(1, len(CASES) + 1))
    fixtures = dict.fromkeys(scope["FIXTURES"], unused)
    fixtures.update(
        uuid=SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=f"{next(serial):03d}" + "0"*29)),
        _resolve_workspace_path=resolve,
        _display_path=lambda state, path: "virtual",
        _is_under_readonly_data=lambda state, path: False,
    )
    lib = scope["load"](stream, fixtures)
    return diagnose(lib._parse_qwen_xml_tool_calls, lib.handle_edit_file)

"""Contract tests with invented callbacks. No loader, repository or service needed."""
import importlib.util
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest

spec = importlib.util.spec_from_file_location("checker", Path(__file__).with_name("edit_text.py"))
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def parser(change=None):
    def parse(text):
        body = text.splitlines()[1]
        if body.startswith("{"):
            args = json.loads(body)["arguments"]
        else:
            args = dict(re.findall(r"<parameter=(\w+)>\n([^\n]*)\n</parameter>", text))
            if change:
                change(args)
        return [SimpleNamespace(name="edit_file", arguments=json.dumps(args))]
    return parse


def editor(file, fields):
    assert file.is_file()
    old, new = fields["old_str"], fields["new_str"]
    if type(old) is not str or not old or type(new) is not str:
        raise ValueError
    left, found, right = file.read_text(encoding="utf-8").partition(old)
    if not found or old in right:
        raise ValueError
    file.write_text(left + new + right, encoding="utf-8")


class Tests(unittest.TestCase):
    def test_preserving(self):
        r = checker.diagnose(parser(), editor)
        self.assertTrue(r["complete"] and r["contract_met"])
        self.assertEqual(len(r["cases"]), 12)
        for key in ("empty", "json_number"):
            self.assertEqual(r["cases"][key]["stage"], "before_read")
        for key in ("missing", "repeated"):
            self.assertEqual(r["cases"][key]["stage"], "after_read")

    def test_changed_types_are_not_the_target(self):
        def coerce(d):
            table = {"7": 7, "8": 8, "true": True, "false": False, "null": None, "[7]": [7]}
            for key in ("old_str", "new_str"):
                d[key] = table.get(d[key], d[key])
        r = checker.diagnose(parser(coerce), editor)
        self.assertTrue(r["complete"])
        self.assertIs(r["contract_met"], False)
        for key in ("scalar", "new_scalar", "boolean", "null", "list"):
            self.assertEqual(r["cases"][key]["stage"], "before_read")
            self.assertFalse(r["cases"][key]["ok"])
        self.assertEqual(r["cases"]["new_scalar"]["old"], "same")
        self.assertEqual(r["cases"]["new_scalar"]["new"], "type")
        self.assertTrue(r["cases"]["context"]["ok"] and r["cases"]["json_text"]["ok"])

    def test_whitespace_even_when_write_succeeds(self):
        def strip(d):
            d.update(old_str=d["old_str"].strip(), new_str=d["new_str"].strip())
        r = checker.diagnose(parser(strip), editor)
        self.assertTrue(r["complete"])
        self.assertIs(r["contract_met"], False)
        self.assertEqual(r["cases"]["spaces"]["stage"], "write")
        self.assertEqual(r["cases"]["spaces"]["old"], "value")

    def test_wrong_stage(self):
        def reject(file, fields):
            if fields["old_str"] == "item":
                file.is_file()
                raise ValueError
            editor(file, fields)
        r = checker.diagnose(parser(), reject)
        self.assertTrue(r["complete"])
        self.assertFalse(r["cases"]["repeated"]["ok"])

    def test_missing_evidence(self):
        for r in (checker.diagnose(lambda text: [], editor),
                  checker.diagnose(parser(), lambda file, fields: None)):
            self.assertFalse(r["complete"])
            self.assertIsNone(r["contract_met"])


if __name__ == "__main__":
    unittest.main()

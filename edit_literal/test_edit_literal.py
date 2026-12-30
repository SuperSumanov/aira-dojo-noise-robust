"""Local examples, independent of the application, parser and diagnostic."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("literal_only", Path(__file__).with_name("edit_literal.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def read(raw, key="old_str", tool="edit_file"):
    return module.edit_literal(tool, key, f"<parameter={key}>{raw}</parameter>")


class LiteralTests(unittest.TestCase):
    def test_scope(self):
        for tool, key in (("read_file", "start_line"), ("edit_file", "path"),
                          ("write_file", "content"), ("submit_review", "metric"),
                          ("another_tool", "old_str")):
            self.assertIsNone(read("7", key, tool))

    def test_scalars(self):
        for key in ("old_str", "new_str"):
            for value in ("7", "-2.5e3", "true", "false", "null", "[7]", "{}", '"7"', " 7 "):
                self.assertEqual(read("\n" + value + "\n", key), value)
                self.assertEqual(read(value, key), value)

    def test_spacing_and_empty(self):
        for value in ("", " ", "\n", "\n\n", "\tkey = 7  ", "\n  first\n\tsecond\n", "葉"):
            self.assertEqual(read("\n" + value + "\n", "new_str"), value)
        self.assertEqual(read("", "new_str"), "")

    def test_unpaired(self):
        for raw in ("\n", "\r\n", "\nonly", "only\n", "\r\nvalue\n", "end\r"):
            self.assertEqual(read(raw), raw)

    def test_lf_preserves_trailing_cr(self):
        self.assertEqual(read("\nvalue\r\n"), "value\r")

    def test_crlf_extension(self):
        for value in ("", "\tfirst\r\n second ", "\r\n", "suffix\r"):
            self.assertEqual(read("\r\n" + value + "\r\n"), value)

    def test_bad_block(self):
        for block in ("text", "<parameter=old_str>x", "<parameter=new_str>x</parameter>",
                      "<parameter=old_str>x</parameter>extra</parameter>"):
            with self.assertRaises(ValueError):
                module.edit_literal("edit_file", "old_str", block)


if __name__ == "__main__":
    unittest.main()

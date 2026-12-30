# Literal text in edit parameters

A small pure helper for a tool protocol that carries values between parameter tags.
It handles **only** the old and new text of a literal file edit. It does not parse XML, apply edits, load a model, or change a repository.

## Integration

Keep native structured tool calls and the JSON-object parser unchanged. Only in the parameter loop of the XML-style fallback, after determining the tool and field name but **before** type guessing or trimming, pass the **entire matched parameter block**, including both tags. A capture group that has already discarded surrounding spaces cannot be repaired later.

```python
text = edit_literal(tool_name, field_name, match.group(0))
if text is not None:
    arguments[field_name] = text
    continue
```

Fall through to the existing decoder for every other field. Check against `None`, not truthiness: an empty replacement means deletion. Keep the editor's validation for an empty search string, invalid argument types, no matches and multiple matches. Do not coerce already decoded JSON numbers to strings. Pass text directly in XML. Extra JSON quotation marks become literal characters in the search or replacement text.

The reference writer uses one LF on each side of a value. Remove **one** non-overlapping pair. The opening edge controls the width, so a final CR inside LF framing survives. A paired CRLF frame is an explicit compatibility extension. This is a framing convention, not universal recovery: an unframed value with two outer newlines is ambiguous. Mixed endings, truncated tags, embedded delimiter text and disk newline conversion are outside the guarantee. A literal digit can match inside a longer number; include enough context to identify the intended edit.

## Local tests

Use a clean, read-only copy and check SHA-256 before loading:

- `edit_literal.py`: `e0ca84f85c991c21af183b9c34987cbf70e3e48257d47dc1076caf06a96f99df`
- `test_edit_literal.py`: `bb74652384e62554e0aa36c83c812f0ffb1bfea998f3fa621d60250600f12989`

Run `python -I -B -S test_edit_literal.py` with CPython 3.12.7 and the standard library. A trusted parent may limit execution to one process on one core, 128 MiB and ten seconds including shutdown. Require seven passing tests, no skips, clean exit and unchanged files. Cases are handmade. Passing these tests does not certify integration, JSON precedence, a live service, or correctness of an intended program change.

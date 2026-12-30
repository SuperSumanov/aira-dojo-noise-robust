# Text fields at the edit boundary

This standard-library diagnostic separates **observation completeness** from **text fidelity**. Each case starts with fresh in-memory text. The observer checks the two parsed values and types, whether the handler read the file before rejecting, whether it wrote once, and the exact final text. It never counts matches on an unvalidated parser result.

The intended contract is to keep XML text parameters as text, including numeric-looking strings, lists, booleans, null-like text and surrounding spaces. The contextual and JSON-string cases should work too. The single-field control isolates a numeric-looking replacement. An empty search string or an actual JSON number in a string field should be rejected before reading. A missing or repeated match should be rejected after reading. A write with lost whitespace is still a failure even if the final text happens to match.

- `complete=false` means missing or inconsistent evidence. The verdict is null. Loader failure or an uncaught error also invalidates the run.
- `complete=true` requires twelve observed cases. Only `contract_met=true` means every field and effect meets the contract. A completed diagnostic can expose a defect. Never require an observed defect to persist.

## Fixture checks

Verify the original SHA-256 values in a clean directory:

| File | SHA-256 |
|---|---|
| edit_text.py | `595b4186b47ba86c208948cc2eb59b42b44858a4337dc8f34b7d77a9e4f1e9bd` |
| test_edit_text.py | `09c1e0dc037c1a1b5e580088d4779fadf5a0e8b75d3f197e6b8c0523b82f79af` |

Run `python -I -B -S test_edit_text.py` with CPython 3.12.7, a single CPU and process, 128 MiB and an external ten-second limit including shutdown. Require five passing tests, no skips and clean exit. These tests use invented callbacks only. They never import the other checker, execute upstream code or start a client.

## Separately authorized integration only

The optional `pinned(pin_bytes, stream)` function executes a specific reviewed loader and its restricted source fragments. Use only in a fresh offline process with the same limits, a trusted caller and permission for the exact revision. Never pass arbitrary source. The required loader is the unchanged `write_chain/pin.py`, SHA-256 `7eee3e70b5f51c619fbe56e10ef7af1aeb856a372ab9c1bb1e3197e86cf5a236`. The caller supplies those original bytes and the four verified local Git blobs at revision `2488956ea6f3d1725d3a2638d8ef216d7787f2a0` in the order and binary format documented in the sibling write_chain README. Missing material or identity drift means stop. No network retrieval or source modification.

Only the parser and edit handler are exercised, with a virtual file and synthetic identifiers. This does not establish SDK behavior, live response formats, traffic frequency or training impact. For another revision, review and pin the source separately before using the callback interface `diagnose(parse, edit)`; the historical loader is not a cross-version verifier.

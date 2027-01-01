# Handoff boundaries

Two independent, in-memory checks for a host that already owns the messages and
the reservation log. Python 3.10+ with the standard library. No model, file access,
network calls or persistence in the module. Invalid input raises `ValueError`.

## Keep a complete exchange

```python
from boundary import view_indices

messages = [
    {"role": "user", "content": "Start"},
    {"role": "assistant", "content": "Working"},
    {"role": "assistant", "tool_calls": [
        {"id": "a", "function": {"name": "look"}},
        {"id": "b", "function": {"name": "finish"}},
    ]},
    {"role": "tool", "tool_call_id": "a", "content": "Found"},
    {"role": "tool", "tool_call_id": "b", "content": "Saved"},
]
receipt = {"role": "tool", "tool_call_id": "b", "content": "Saved"}
full, short = view_indices(messages, head_count=1, feedback=receipt, terminal_tool="finish")
assert full == (0, 1, 2, 3, 4) and short == (0, 2, 3, 4)
```

Pass a nonempty list or tuple of plain message dictionaries. Use system, user,
assistant and tool roles. A declared batch requires a list or tuple of calls with
unique nonblank string IDs within that batch, each with a function name, followed
by one string reply per ID in order. Every batch is checked, including earlier
ones. The final call must be the only occurrence of the terminal tool in its batch.
For an implicit submission pass `terminal_tool=None` and the independently
confirmed final user message. Only this user message forms the tail in that case.
The host must establish that this is a real receipt with nonblank text.
The last message must equal the supplied feedback dictionary.

The zero-based tuples select the entire input and the first `head_count` messages
plus the final exchange. A head may be empty but cannot overlap the tail or split
a batch. Equal tuples mean no removal. Copy the selected messages before editing.
The host still checks final serialization, receipt visibility, budget and
truncation. Different indices do not establish an information difference.

## Check reservations

```python
from boundary import check_slots

starts = {"left": 7, "right": 7}
limits = {"left": 3, "right": 4}
rows = [("left", 1, 1, 8), ("left", 2, 2, 9), ("right", 3, 1, 8)]
assert check_slots(["left", "right"], starts, limits, rows) == {"left": 2, "right": 1}
```

Use lists or tuples for the nonempty ordered stage names and for the observed
rows (which can be empty). Names are unique nonblank strings. Supply starts and
limits for exactly those stages, as plain dictionaries or sequences of name/value
pairs. Use pairs to detect duplicate input keys before building a dictionary.
Values are nonnegative integers. Booleans and floats are rejected.

Each row gives (stage, global ticket, local attempt, native number). Tickets
start at one and are consecutive across the whole input. Stages can end early
or have no rows but cannot be revisited. Local attempts restart at one per
stage and count failures and defaults. Native numbers equal the stage start
plus the local attempt. Use the latest settled number at the boundary, including
failed attempts. An older selected result can have a different number. Sibling
stages may share native numbers. The host must supply trusted starts and enforce
the stage boundaries.

The counts describe the supplied prefix only. A valid prefix cannot establish
completeness, settlement, parentage, delivery or a score. Check those separately.

## Test

Run `python -I -B -S -m unittest discover -s . -p test_boundary.py` in this
directory. All fixtures are synthetic.

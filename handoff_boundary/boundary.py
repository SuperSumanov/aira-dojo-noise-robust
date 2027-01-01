"""Pure checks for chat handoffs and attempt numbers. No storage or client dependencies."""


def _require(condition):
    if not condition:
        raise ValueError("invalid handoff or attempt sequence")


def _sequence(x):
    return type(x) in (list, tuple)


def _label(x):
    return type(x) is str and bool(x.strip())


def view_indices(messages, *, head_count, feedback, terminal_tool):
    """Return indices for the full view and the shared head plus the final exchange."""
    _require(_sequence(messages) and type(head_count) is int and 0 <= head_count < len(messages))
    _require(all(type(m) is dict for m in messages))
    _require(type(feedback) is dict and messages[-1] == feedback and _label(feedback.get("content")))
    implicit = terminal_tool is None
    _require(implicit or _label(terminal_tool))
    _require(feedback.get("role") == ("user" if implicit else "tool"))

    i = 0
    while i < len(messages):
        start = i
        msg = messages[i]
        role = msg.get("role")
        _require(role in ("system", "user", "assistant") and "tool_call_id" not in msg)
        i += 1
        if role != "assistant":
            _require("tool_calls" not in msg)
            continue

        calls = msg.get("tool_calls", ())
        _require(_sequence(calls))
        ids = set()
        names = []
        for call in calls:
            _require(type(call) is dict and type(call.get("function")) is dict)
            key = call.get("id")
            name = call["function"].get("name")
            _require(_label(name) and _label(key) and key not in ids and i < len(messages))
            ids.add(key)
            names.append(name)
            reply = messages[i]
            _require(reply.get("role") == "tool" and reply.get("tool_call_id") == key)
            _require("tool_calls" not in reply and type(reply.get("content")) is str)
            i += 1
        _require(not start < head_count < i)
        if i == len(messages):
            _require(not implicit and names and names[-1] == terminal_tool)
            _require(terminal_tool not in names[:-1])

    _require(head_count <= start)
    return tuple(range(len(messages))), tuple(range(head_count)) + tuple(range(start, len(messages)))


def _mapping(pairs, order):
    if type(pairs) is dict:
        pairs = tuple(pairs.items())
    _require(_sequence(pairs))
    result = {}
    for pair in pairs:
        _require(_sequence(pair) and len(pair) == 2)
        name, value = pair
        _require(_label(name) and name not in result and type(value) is int and value >= 0)
        result[name] = value
    _require(set(result) == set(order))
    return result


def check_slots(order, starts, limits, rows):
    """Check a reservation prefix. Return counts including zero for unseen stages."""
    _require(_sequence(order) and order and all(_label(k) for k in order))
    _require(len(set(order)) == len(order) and _sequence(rows))
    base = _mapping(starts, order)
    caps = _mapping(limits, order)
    rank = {name: i for i, name in enumerate(order)}
    counts = dict.fromkeys(order, 0)
    last = -1
    for expected, row in enumerate(rows, 1):
        _require(_sequence(row) and len(row) == 4)
        name, ticket, local, native = row
        _require(_label(name) and name in rank and rank[name] >= last)
        _require(all(type(x) is int for x in (ticket, local, native)))
        _require(ticket == expected and local == counts[name] + 1 and local <= caps[name])
        _require(native == base[name] + local)
        counts[name] = local
        last = rank[name]
    return counts

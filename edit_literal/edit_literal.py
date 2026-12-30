"""Literal edit parameters from a complete XML-style parameter match."""


def edit_literal(tool, key, block):
    """Return text (possibly empty), or None to use the existing decoder."""
    if tool != "edit_file" or key not in ("old_str", "new_str"):
        return None
    start, stop = f"<parameter={key}>", "</parameter>"
    if not block.startswith(start) or not block.endswith(stop):
        raise ValueError("expected a complete parameter block")
    raw = block[len(start):-len(stop)]
    if stop in raw:
        raise ValueError("ambiguous delimiter")
    # Choose the width at the opening edge. A payload may itself end with CR.
    edge = "\r\n" if raw.startswith("\r\n") else "\n"
    if len(raw) >= 2 * len(edge) and raw.startswith(edge) and raw.endswith(edge):
        return raw[len(edge):-len(edge)]
    return raw

"""Read every explicitly buggy journal node with its own completion and execution output."""

import json
import re

TASKS = (
    "chaii-hindi-and-tamil-question-answering", "tgs-salt-identification-challenge",
    "dog-breed-identification", "tensorflow2-question-answering",
)


ANSI = re.compile(r"\x1b\[[0-9;]*m")
EXCEPTION = re.compile(r"(?:^|ERROR:|Error:)([A-Za-z_][\w.]*(?:Error|Exception)|SystemExit):\s*(.*)")


def error_lines(output):
    """Retain actual exception messages, deduplicating repeated notebook tracebacks."""
    found = []
    for line in ANSI.sub("", output).splitlines():
        match = EXCEPTION.search(line.strip())
        if not match:
            continue
        kind, message = match.groups()
        message = message.split("Execution time:", 1)[0].strip()
        # Worker wrappers have the underlying exception elsewhere in the traceback.
        if re.match(r"Caught \w+ in DataLoader worker process", message):
            continue
        text = f"{kind}: {message}"
        if text not in found:
            found.append(text)
    return found


def discover(batch, tasks=TASKS):
    if not batch.is_dir():
        raise NotADirectoryError(batch)
    for path in sorted(batch.rglob("JOURNAL.jsonl")):
        relative = path.relative_to(batch)
        matches = [task for task in tasks
                   if re.fullmatch(re.escape(task) + r"(?:-\d+)?", relative.parts[0])]
        if len(matches) == 1:
            task = matches[0]
            variant = relative.parts[0]
            yield path, {"task": task, "batch": batch.name, "variant": variant}


def read_nodes(path):
    nodes = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"{path}:{line_number}: {error}") from error
            node = entry.get("data", entry)
            nodes.append({**node, "journal_line": line_number})
    return nodes


def extract_journal(path, group):
    """Select is_buggy=True nodes, including terminal failures with no children."""
    nodes = read_nodes(path)
    journal = str(path.resolve())
    buggy_nodes = []
    seen_ids = set()
    for node in nodes:
        node_id = node["id"]
        if node_id in seen_ids:
            raise ValueError(f"Repeated node id {node_id} in {path}; inspect journal before counting")
        seen_ids.add(node_id)
        # Journals mark the empty initial placeholder as buggy too.
        if node.get("is_buggy") is not True or not node.get("operators_used"):
            continue
        output = node.get("term_out") or "".join(node.get("_term_out") or [])
        calls = node.get("operators_metrics") or []
        buggy_nodes.append({
            **group, "journal": journal, "node_id": node_id,
            "step": node["step"], "line": node["journal_line"],
            "operation": node["operators_used"][0],
            "completion_text": calls[0].get("completion_text") if calls else None,
            "code": node.get("code"), "errors": error_lines(output),
            "execution_observed": bool(output.strip()), "execution_output": output,
        })
    return {**group, "journal": journal, "node_count": len(nodes), "buggy_nodes": buggy_nodes}


def read_batch(batch, tasks=TASKS):
    """Read task directories directly inside the explicitly selected batch."""
    runs = [extract_journal(path, group) for path, group in discover(batch, tasks)]
    if not runs:
        raise ValueError(f"No matching journals in batch {batch}")
    return runs

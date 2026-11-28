"""Read journal topology and retain root drafts plus their descendant debug evidence."""

import hashlib
import json
import re
from pathlib import Path

from ..chaii_test.evaluation import split_message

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
            variant = next(p for p in relative.parts if re.fullmatch(re.escape(task) + r"(?:-\d+)?", p))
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


def terminal(node):
    return node.get("term_out") or "".join(node.get("_term_out") or [])


def completion(node):
    calls = node.get("operators_metrics") or []
    return calls[0] if calls else {}


def extract_journal(path, group, mode="thinking"):
    """Resolve ancestry in journal order, before later records can reuse a step.

    Debug events include descendants through improve operations as well as pure
    debug chains. Direct draft failures are separately marked for counting.
    """
    nodes = read_nodes(path)
    journal = str(path.resolve())
    config_path = path.parent.parent / "dojo_config.json"
    config = json.loads(config_path.read_text()) if config_path.exists() else {}
    llm = config.get("solver", {}).get("operators", {}).get("draft", {}).get("llm", {})
    seed = re.search(r"_seed_(\d+)", path.parent.parent.name)
    common = {
        **group, "journal": journal, "run": path.parent.parent.name,
        "seed": int(seed.group(1)) if seed else None,
        "run_group": path.parent.parent.parent.name,
        "model_id": llm.get("client", {}).get("model_id"),
        "generation_kwargs": llm.get("generation_kwargs"),
    }
    by_step = {}
    roots_by_step = {}
    drafts = []
    events = []
    duplicates = []
    unresolved = []
    seen_ids = set()
    for node in nodes:
        step = node["step"]
        node_id = node["id"]
        parents = node.get("parents") or []
        operation = (node.get("operators_used") or [None])[0]
        if step in by_step:
            duplicates.append({"step": step, "line": node["journal_line"],
                               "previous_id": by_step[step]["id"], "node_id": node_id})
        if node_id in seen_ids:
            raise ValueError(f"Repeated node id {node_id} in {path}; inspect journal before counting")
        seen_ids.add(node_id)
        ancestors = set()
        for parent in parents:
            if parent not in by_step:
                unresolved.append({"step": step, "parent_step": parent})
            ancestors.update(roots_by_step.get(parent, set()))
        if parents == [0] and operation == "draft":
            ancestors = {node_id}
            call = completion(node)
            text = call.get("completion_text")
            prompt = call.get("prompt_messages")
            output = terminal(node)
            drafts.append({
                **common, "node_id": node_id, "step": step, "line": node["journal_line"],
                "completion_text": text, "code": node.get("code"), "errors": error_lines(output),
                "execution_observed": bool(output.strip()), "exit_code": node.get("exit_code"),
                "is_buggy": node.get("is_buggy"), "usage": call.get("usage") or {},
                "prompt_sha256": hashlib.sha256(json.dumps(prompt, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if prompt else None,
            })
        elif operation == "debug" and ancestors:
            text = completion(node).get("completion_text") or ""
            reasoning, answer, _, _ = split_message({"content": text}, mode)
            for parent_step in parents:
                parent = by_step.get(parent_step)
                if parent is None:
                    continue
                output = terminal(parent)
                events.append({
                    **common, "debug_id": node_id, "debug_step": step, "debug_line": node["journal_line"],
                    "parent_id": parent["id"], "parent_step": parent_step,
                    "parent_line": parent["journal_line"], "draft_ids": sorted(roots_by_step.get(parent_step, set())),
                    "direct_draft": (parent.get("operators_used") or [None])[0] == "draft"
                    and parent.get("parents") == [0],
                    "errors": error_lines(output), "debug_reasoning": reasoning or answer,
                    "execution_excerpt": output[-1800:],
                })
        by_step[step] = node
        roots_by_step[step] = ancestors
    return {**common, "drafts": drafts, "debug_events": events,
            "node_count": len(nodes), "duplicate_steps": duplicates, "unresolved_parents": unresolved}


def read_batch(batch, tasks=TASKS, mode="thinking"):
    """Read only task directories directly inside the explicitly selected batch."""
    runs = [extract_journal(path, group, mode) for path, group in discover(batch, tasks)]
    if not runs:
        raise ValueError(f"No matching journals in batch {batch}")
    return runs

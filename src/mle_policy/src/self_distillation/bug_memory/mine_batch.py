"""Count complete exception messages in one explicitly selected batch."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from .journals import TASKS, read_batch


@dataclass(frozen=True)
class BugSpec:
    id: str
    task: str
    title: str
    discovery_batch: str
    error_patterns: tuple[str, ...]
    identifier_patterns: tuple[str, ...]
    description_patterns: tuple[str, ...]

    def __post_init__(self):
        if not self.id or not self.task or not self.error_patterns:
            raise ValueError("A bug requires id, task and observed error patterns")
        for pattern in (*self.error_patterns, *self.identifier_patterns, *self.description_patterns):
            re.compile(pattern)


def load_specs(path):
    """Read a mining catalog or a manually edited JSON list."""
    records = json.loads(Path(path).read_text(encoding="utf-8"))
    specs = tuple(BugSpec(**{**record, **{key: tuple(record[key]) for key in
                    ("error_patterns", "identifier_patterns", "description_patterns")}}) for record in records)
    if len({spec.id for spec in specs}) != len(specs):
        raise ValueError("Bug ids must be unique")
    return specs


def export_specs(path, specs):
    Path(path).write_text(json.dumps([asdict(spec) for spec in specs], indent=2, ensure_ascii=False) + "\n",
                          encoding="utf-8")


def matches(patterns, text):
    return any(re.search(pattern, text) for pattern in patterns)


def mine_task(nodes, top=3, normalize_numbers=False):
    """Count each message once per buggy node and retain source evidence."""
    if top < 1:
        raise ValueError("Require top >= 1")
    nodes = {(node["journal"], node["node_id"]): node for node in nodes}
    counts = Counter()
    examples = defaultdict(list)
    patterns = defaultdict(set)
    for node in nodes.values():
        messages = set()
        for error in node["errors"]:
            message = re.sub(r"\b\d+\b", "NUM", error) if normalize_numbers else error
            messages.add(message)
            # Build from the original error so literal NUM text stays literal.
            parts = re.split(r"(\b\d+\b)", error) if normalize_numbers else [error]
            pattern = "".join(r"\b\d+\b" if i % 2 else re.escape(part)
                              for i, part in enumerate(parts))
            patterns[message].add("(?m)^" + pattern + "$")
        counts.update(messages)
        for message in messages:
            if len(examples[message]) < 3:
                examples[message].append({key: node[key] for key in ("journal", "line", "node_id")})
    return {
        "buggy_nodes": len(nodes),
        "nodes_with_exception": sum(bool(node["errors"]) for node in nodes.values()),
        "exceptions": [{"text": message, "nodes": count, "error_patterns": sorted(patterns[message]), "examples": examples[message]}
                       for message, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:top]],
    }


def mine_batch(batch, output_dir, tasks=TASKS, top=3, normalize_numbers=False):
    if top < 1:
        raise ValueError("Require top >= 1")
    runs = read_batch(batch, tasks)
    nodes = defaultdict(list)
    for run in runs:
        nodes[run["task"]].extend(run["buggy_nodes"])
    result = {
        "schema_version": 4, "batch": batch.name, "batch_path": str(batch.resolve()),
        "parameters": {"top": top, "normalize_numbers": normalize_numbers},
        "journal_count": len(runs), "node_count": sum(run["node_count"] for run in runs),
        "buggy_node_count": sum(len(run["buggy_nodes"]) for run in runs),
        "tasks": {task: mine_task(rows, top, normalize_numbers) for task, rows in sorted(nodes.items())},
    }
    result["buggy_node_rate"] = result["buggy_node_count"] / result["node_count"] if result["node_count"] else 0.0
    specs = [BugSpec(
        id=task + "_" + hashlib.sha256(item["text"].encode()).hexdigest()[:12],
        task=task, title=item["text"], discovery_batch=batch.name,
        error_patterns=tuple(item["error_patterns"]), identifier_patterns=(), description_patterns=(),
    ) for task, ranking in result["tasks"].items() for item in ranking["exceptions"]]
    output_dir.mkdir(parents=True, exist_ok=False)
    export_specs(output_dir / "catalog.json", specs)
    (output_dir / "mining.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    lines = [f"# Mining: {batch}", "", f"Journals: {len(runs)}; total nodes: {result['node_count']}; "
             f"buggy nodes: {result['buggy_node_count']} ({result['buggy_node_rate']:.2%})",
             f"Normalize numbers: {normalize_numbers}", ""]
    for task, ranking in result["tasks"].items():
        lines += [f"## {task}", ""]
        for item in ranking["exceptions"]:
            lines += [f"### {item['nodes']} buggy nodes", "", "```text", item["text"], "```", ""]
            for node in item["examples"]:
                lines.append(f"- {node['journal']}:{node['line']} (node {node['node_id']})")
            lines.append("")
    (output_dir / "mining.md").write_text("\n".join(lines), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--tasks", nargs="+", default=list(TASKS))
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--normalize-numbers", action="store_true",
                        help="Replace standalone digit sequences with NUM in exception messages")
    args = parser.parse_args()
    mine_batch(args.batch, args.output_dir, args.tasks,
               top=args.top, normalize_numbers=args.normalize_numbers)
    print(args.output_dir / "mining.md")


if __name__ == "__main__":
    main()

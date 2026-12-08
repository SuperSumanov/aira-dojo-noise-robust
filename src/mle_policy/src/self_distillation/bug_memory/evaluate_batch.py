"""Apply a supplied bug catalog to one explicitly selected batch."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from ..chaii_test.evaluation import code_blocks, proportion, split_message
from .mine_batch import export_specs, load_specs, matches
from .journals import read_batch


def evaluate_completion(text, spec, mode="thinking"):
    """Shared entry for journal completions or responses generated elsewhere."""
    if not isinstance(text, str) or not text.strip():
        return {"completion_available": False}
    reasoning, answer, closed, _ = split_message({"content": text}, mode)
    blocks = code_blocks(answer)
    code = "\n".join(block for block, _ in blocks)
    identifier = matches(spec.identifier_patterns, reasoning)
    thinking = identifier or matches(spec.description_patterns, reasoning)
    code_mention = matches(spec.identifier_patterns, code)
    return {
        "completion_available": True, "thinking_closed": closed,
        "thinking_explicit_identifier": identifier, "thinking_including_description": thinking,
        "final_code_explicit_identifier": code_mention,
        "knowledge_anywhere": thinking or code_mention,
        "has_final_code": bool(code.strip()),
    }


def evaluate_node(node, spec, mode="thinking"):
    return {
        "bug_id": spec.id,
        **{key: node[key] for key in ("task", "batch", "journal", "line", "node_id", "step",
                                     "variant", "operation", "errors", "execution_observed")},
        **evaluate_completion(node["completion_text"], spec, mode),
        "observed_bug": matches(spec.error_patterns, "\n".join(node["errors"])),
    }


METRICS = (
    "observed_bug",
    "thinking_explicit_identifier", "thinking_including_description", "final_code_explicit_identifier",
    "knowledge_anywhere", "thinking_closed", "has_final_code",
)


def summarize_rows(rows):
    return {"buggy_nodes": len(rows), "completion_available": sum(row["completion_available"] for row in rows),
            "nodes_with_exception": sum(bool(row["errors"]) for row in rows),
            "metrics": {name: proportion(sum(row.get(name) is True for row in rows),
                                         sum(row.get(name) is not None for row in rows)) for name in METRICS}}


def markdown_report(result):
    lines = [f"# Batch evaluation: {result['batch']}", "", f"Source: `{result['batch_path']}`", "",
             f"Journals: {len(result['coverage'])}; total nodes: {result['node_count']}; "
             f"buggy nodes: {result['buggy_node_count']} ({result['buggy_node_rate']:.2%})", "",
             "| Bug | Buggy nodes | 执行报错 | 思考含知识 | 最终代码含标识符 |",
             "| --- | ---: | ---: | ---: | ---: |"]
    for group in result["summaries"]:
        cells = [group["bug_id"], str(group["buggy_nodes"])]
        for name in ("observed_bug",
                     "thinking_including_description", "final_code_explicit_identifier"):
            value = group["metrics"][name]
            cells.append(f"{value['hits']}/{value['total']} ({value['rate']:.2%})" if value["total"] else "—")
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "报错频率分母为该任务所有 is_buggy=true 节点，未提取到异常的节点也计入分母。",
              "缺失 completion 从文本指标分母中排除。文本命中包含注释、否定和错误示例。",
              "summary.json 保存 Wilson 区间及 operation、variant、journal 分组；samples.jsonl 保存逐条证据。", ""]
    return "\n".join(lines)


def evaluate_batch(batch, specs, output_dir, mode="thinking"):
    if not specs or len({spec.id for spec in specs}) != len(specs):
        raise ValueError("Require nonempty specs with unique ids")
    runs = read_batch(batch, tuple(dict.fromkeys(spec.task for spec in specs)))
    missing = {spec.task for spec in specs} - {run["task"] for run in runs}
    if missing:
        raise ValueError(f"Spec tasks missing from batch: {sorted(missing)}")
    rows_by_spec = defaultdict(list)
    for run in runs:
        for spec in specs:
            if run["task"] == spec.task:
                rows_by_spec[spec.id].extend(evaluate_node(node, spec, mode) for node in run["buggy_nodes"])
    summaries = []
    for spec in specs:
        rows = rows_by_spec[spec.id]
        node_count = sum(run["node_count"] for run in runs if run["task"] == spec.task)
        summaries.append({
            "bug_id": spec.id, "task": spec.task, **summarize_rows(rows),
            "node_count": node_count, "buggy_node_rate": len(rows) / node_count if node_count else 0.0,
            "by_operation": {operation: summarize_rows([row for row in rows if row["operation"] == operation])
                             for operation in sorted({row["operation"] for row in rows}, key=str)},
            "by_variant": {variant: summarize_rows([row for row in rows if row["variant"] == variant])
                           for variant in sorted({row["variant"] for row in rows})},
            "by_journal": {path: summarize_rows([row for row in rows if row["journal"] == path])
                           for path in sorted({row["journal"] for row in rows})},
        })
    node_count = sum(run["node_count"] for run in runs)
    buggy_node_count = sum(len(run["buggy_nodes"]) for run in runs)
    result = {"schema_version": 4, "batch": batch.name, "batch_path": str(batch.resolve()),
              "response_mode": mode, "summaries": summaries,
              "node_count": node_count, "buggy_node_count": buggy_node_count,
              "buggy_node_rate": buggy_node_count / node_count if node_count else 0.0,
              "coverage": [{**{key: run[key] for key in ("task", "batch", "journal", "variant", "node_count")},
                            "buggy_nodes": len(run["buggy_nodes"])} for run in runs]}
    output_dir.mkdir(parents=True, exist_ok=False)
    export_specs(output_dir / "catalog.json", specs)
    with (output_dir / "samples.jsonl").open("w", encoding="utf-8") as handle:
        for spec in specs:
            for row in rows_by_spec[spec.id]:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    (output_dir / "summary.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (output_dir / "report.md").write_text(markdown_report(result), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--specs", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--response-mode", choices=("thinking", "answer"), default="thinking")
    args = parser.parse_args()
    evaluate_batch(args.batch, load_specs(args.specs), args.output_dir, args.response_mode)
    print(args.output_dir / "report.md")


if __name__ == "__main__":
    main()

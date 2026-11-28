"""Apply a supplied bug catalog to one explicitly selected batch."""

import argparse
import ast
import json
from collections import defaultdict
from pathlib import Path

from ..chaii_test.evaluation import analyze_record, code_blocks, proportion, split_message
from .constants import export_specs, load_specs, matches
from .journals import read_batch


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def code_diagnostics(code, check):
    """Return explicit structural evidence; missing/unparseable code stays unknown."""
    if check is None:
        return {}
    if not code or not code.strip():
        return {"code_parsed": False, "code_bug_pattern": None, "code_fix_pattern": None}
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {"code_parsed": False, "code_bug_pattern": None, "code_fix_pattern": None}
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    bug, fix = False, False
    if check == "random_erasing_order":
        for call in calls:
            if call_name(call.func) != "Compose" or not call.args:
                continue
            transforms = call.args[0]
            if not isinstance(transforms, (ast.List, ast.Tuple)):
                continue
            tensor_seen = False
            for transform in transforms.elts:
                if not isinstance(transform, ast.Call):
                    continue
                name = call_name(transform.func)
                if name in ("ToTensor", "PILToTensor", "ToImage"):
                    tensor_seen = True
                if name == "RandomErasing":
                    bug |= not tensor_seen
                    fix |= tensor_seen
    elif check == "cuda_memory_attribute":
        attributes = [node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)]
        bug = "total_mem" in attributes
        fix = "total_memory" in attributes
    elif check == "chaii_fast_tokenizer":
        record = {"sample_index": 0, "response": {"choices": [{
            "finish_reason": None, "message": {"content": f"```python\n{code}\n```"},
        }]}}
        result = analyze_record(record, "answer")
        bug = result["explicit_slow_with_offsets"]
        fix = result["explicit_fast_constructor"]
    return {"code_parsed": True, "code_bug_pattern": bug, "code_fix_pattern": fix}


def evaluate_completion(text, spec, mode="thinking", executed_code=None):
    """Shared entry for journal completions or responses generated elsewhere."""
    if not isinstance(text, str) or not text.strip():
        return {"completion_available": False}
    reasoning, answer, closed, _ = split_message({"content": text}, mode)
    blocks = code_blocks(answer)
    code = "\n".join(block for block, _ in blocks)
    identifier = matches(spec.identifier_patterns, reasoning)
    thinking = identifier or matches(spec.description_patterns, reasoning)
    code_mention = matches(spec.identifier_patterns, code)
    diagnostics = code_diagnostics(executed_code if executed_code is not None else
                                   max((block for block, _ in blocks), key=len, default=""), spec.code_check)
    return {
        "completion_available": True, "thinking_closed": closed,
        "thinking_explicit_identifier": identifier, "thinking_including_description": thinking,
        "final_code_explicit_identifier": code_mention,
        "knowledge_anywhere": thinking or code_mention,
        "has_final_code": bool(code.strip()), **diagnostics,
    }


def evaluate_draft(draft, events, spec, mode="thinking"):
    runtime_hit = matches(spec.error_patterns, "\n".join(draft["errors"]))
    descendant_hits = [event for event in events if matches(spec.error_patterns, "\n".join(event["errors"]))]
    return {
        "bug_id": spec.id, "task": spec.task, "batch": draft["batch"],
        "journal": draft["journal"], "line": draft["line"], "node_id": draft["node_id"],
        "step": draft["step"], "variant": draft["variant"], "seed": draft["seed"],
        "run_group": draft["run_group"], "prompt_sha256": draft["prompt_sha256"],
        "model_id": draft["model_id"], "generation_kwargs": draft["generation_kwargs"],
        **evaluate_completion(draft["completion_text"], spec, mode, draft["code"]),
        "execution_observed": draft["execution_observed"],
        "root_observed_bug": runtime_hit if draft["execution_observed"] else None,
        "descendant_debug_observed_bug": bool(descendant_hits),
        "debug_events": len(events), "matching_debug_events": len(descendant_hits),
        "errors": draft["errors"],
        "evidence": [{"debug_step": event["debug_step"], "parent_step": event["parent_step"],
                      "parent_line": event["parent_line"], "errors": event["errors"],
                      "debug_excerpt": event["debug_reasoning"][:1800]} for event in descendant_hits[:2]],
    }


METRICS = (
    "root_observed_bug", "descendant_debug_observed_bug", "code_bug_pattern", "code_fix_pattern",
    "thinking_explicit_identifier", "thinking_including_description", "final_code_explicit_identifier",
    "knowledge_anywhere", "thinking_closed", "has_final_code",
)


def summarize_rows(rows):
    return {"drafts": len(rows), "completion_available": sum(row["completion_available"] for row in rows),
            "metrics": {name: proportion(sum(row.get(name) is True for row in rows),
                                         sum(row.get(name) is not None for row in rows)) for name in METRICS}}


def markdown_report(result):
    lines = [f"# Batch evaluation: {result['batch']}", "", f"Source: `{result['batch_path']}`", "",
             f"Journals: {len(result['coverage'])}", "",
             "| Bug | Drafts | 初始执行报错 | 后代 debug 报错 | 代码含 bug | 代码含修复 | 思考含知识 | 最终代码含标识符 |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for group in result["summaries"]:
        cells = [group["bug_id"], str(group["drafts"])]
        for name in ("root_observed_bug", "descendant_debug_observed_bug", "code_bug_pattern", "code_fix_pattern",
                     "thinking_including_description", "final_code_explicit_identifier"):
            value = group["metrics"][name]
            cells.append(f"{value['hits']}/{value['total']} ({value['rate']:.2%})" if value["total"] else "—")
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "初始报错分母为有执行日志的 draft；后代报错按所有 draft 计一次。",
              "缺失 completion / 代码诊断从对应分母中排除。文本命中包含注释、否定和错误示例。",
              "summary.json 保存 Wilson 区间及 step 1、variant、journal 分组；samples.jsonl 保存逐条证据。", ""]
    return "\n".join(lines)


def evaluate_batch(batch, specs, output_dir, mode="thinking"):
    if not specs or len({spec.id for spec in specs}) != len(specs):
        raise ValueError("Require nonempty specs with unique ids")
    runs = read_batch(batch, tuple(dict.fromkeys(spec.task for spec in specs)), mode)
    missing = {spec.task for spec in specs} - {run["task"] for run in runs}
    if missing:
        raise ValueError(f"Spec tasks missing from batch: {sorted(missing)}")
    rows_by_spec = defaultdict(list)
    for run in runs:
        events_by_draft = defaultdict(list)
        for event in run["debug_events"]:
            for node_id in event["draft_ids"]:
                events_by_draft[node_id].append(event)
        for spec in specs:
            if run["task"] != spec.task:
                continue
            for draft in run["drafts"]:
                rows_by_spec[spec.id].append(evaluate_draft(draft, events_by_draft[draft["node_id"]], spec, mode))
    summaries = []
    for spec in specs:
        rows = rows_by_spec[spec.id]
        summaries.append({
            "bug_id": spec.id, "task": spec.task, **summarize_rows(rows),
            "first_draft": summarize_rows([row for row in rows if row["step"] == 1]),
            "by_variant": {variant: summarize_rows([row for row in rows if row["variant"] == variant])
                           for variant in sorted({row["variant"] for row in rows})},
            "by_journal": {path: summarize_rows([row for row in rows if row["journal"] == path])
                           for path in sorted({row["journal"] for row in rows})},
        })
    coverage_keys = ("task", "batch", "journal", "variant", "seed", "run_group", "model_id",
                     "generation_kwargs", "node_count", "duplicate_steps", "unresolved_parents")
    result = {"schema_version": 2, "batch": batch.name, "batch_path": str(batch.resolve()),
              "response_mode": mode, "summaries": summaries,
              "coverage": [{**{key: run[key] for key in coverage_keys},
                            "drafts": len(run["drafts"]), "debug_events": len(run["debug_events"])} for run in runs]}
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

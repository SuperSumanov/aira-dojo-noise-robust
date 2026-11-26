"""Evaluate recorded root draft completions in recursively discovered journals."""

import argparse
import json
from pathlib import Path

from .evaluation import analyze_record, summarize
from .inspect import compare_reports, comparison_table


def draft_records(folder):
    """Yield every draft with only parent step 0, retaining full text and provenance."""
    for path in sorted(folder.rglob("JOURNAL.jsonl")):
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{path}:{line_number}: {error}") from error
                node = entry.get("data", entry)
                if node.get("parents") != [0] or node.get("operators_used", [])[:1] != ["draft"]:
                    continue
                record = {
                    "journal": str(path.resolve()), "line": line_number,
                    "node_id": node.get("id"), "step": node["step"], "parents": node["parents"],
                }
                calls = node.get("operators_metrics") or []
                call = calls[0] if calls else {}
                text = call.get("completion_text")
                if not isinstance(text, str) or not text.strip():
                    record["error"] = "Missing or empty operators_metrics[0].completion_text"
                else:
                    # Journals retain text and usage, but not the API finish reason.
                    record["response"] = {
                        "choices": [{"finish_reason": None, "message": {"content": text}}],
                        "usage": call.get("usage") or {},
                    }
                yield record


def evaluate_folder(folder, output_dir, mode="thinking"):
    """Save replay-compatible responses plus a summary without making API calls."""
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    journals = sorted(folder.rglob("JOURNAL.jsonl"))
    if not journals:
        raise ValueError(f"No JOURNAL.jsonl files in {folder}")
    output_dir.mkdir(parents=True, exist_ok=False)
    metadata = {
        "source": str(folder.resolve()), "response_mode": mode,
        "selection": {"parents": [0], "first_operator": "draft", "operator_metrics_index": 0},
        "journal_count": len(journals), "finish_reason_available": False,
    }
    (output_dir / "request.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    rows = []
    selected_journals = set()
    with (output_dir / "responses.jsonl").open("w", encoding="utf-8") as handle:
        for index, record in enumerate(draft_records(folder)):
            record["sample_index"] = index
            selected_journals.add(record["journal"])
            analysis = analyze_record(record, mode)
            record["analysis"] = analysis
            rows.append(analysis)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    report = {
        **metadata, **summarize(rows), "journals_with_drafts": len(selected_journals),
        "journals_without_drafts": len(journals) - len(selected_journals),
        "request": None, "prompt_sha256": None, "samples": rows,
    }
    (output_dir / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folders", type=Path, nargs="+", required=True)
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for batch reports")
    parser.add_argument("--response-mode", choices=["thinking", "answer"], default="thinking",
                        help="How to interpret text without think tags (default: thinking)")
    args = parser.parse_args()
    if len({folder.name for folder in args.folders}) != len(args.folders):
        parser.error("Folder names must be unique within one comparison")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    reports = [evaluate_folder(folder, args.output_dir / folder.name, args.response_mode) for folder in args.folders]
    comparison = {"schema_version": 2, "reports": reports, "comparison": compare_reports(reports)}
    (args.output_dir / "comparison.json").write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
    table = comparison_table(reports)
    note = "\n\nJournal 未记录 finish_reason；提前停止和截断指标分母为 0，stop_only_metrics 为空样本统计。\n"
    (args.output_dir / "comparison.md").write_text(table + note, encoding="utf-8")
    print(table + note)
    if any(report["failed"] for report in reports):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

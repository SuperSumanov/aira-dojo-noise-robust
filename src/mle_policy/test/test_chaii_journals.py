"""Journal selection and faithful reuse of the response evaluator."""

import json

from mle_policy.src.self_distillation.chaii_test.inspect import inspect_run
from mle_policy.src.self_distillation.chaii_test.journals import draft_records, evaluate_folder


def test_root_drafts_include_later_steps_and_preserve_full_output(tmp_path):
    folder = tmp_path / "batch"
    folder.mkdir()
    text = "Discuss fast tokenizer\n</think>\n```python\nuse_fast = True\n```"

    def node(step, parents, operators, completion=text):
        return {"step": step, "id": str(step), "parents": parents, "operators_used": operators,
                "operators_metrics": [{"completion_text": completion, "usage": {"completion_tokens": 42}}]}

    nodes = [node(0, [], []), node(1, [0], ["draft", "analysis"]),
             node(1, [0], ["draft"]), node(2, [1], ["debug"]), node(3, [0], ["draft"]),
             node(4, [2], ["draft"]), node(5, [0], ["analysis", "draft"]),
             node(6, [0], ["draft"], None)]
    path = folder / "JOURNAL.jsonl"
    path.write_text("\n".join(json.dumps({"data": n}) for n in nodes) + "\n")
    # Checkpoint mirrors must not double the sample count.
    (folder / "journal.jsonl").write_text(path.read_text())
    records = list(draft_records(folder))
    assert [r["step"] for r in records] == [1, 3, 6]
    assert [record["line"] for record in records] == [2, 5, 8]
    assert records[0]["response"]["choices"][0]["message"]["content"] == text
    output = tmp_path / "result"
    report = evaluate_folder(folder, output)
    assert (report["completed"], report["succeeded"], report["failed"]) == (3, 2, 1)
    assert report["metrics"]["thinking_including_description"]["hits"] == 2
    assert report["metrics"]["final_code_explicit_identifier"]["hits"] == 2
    assert report["metrics"]["truncated"]["total"] == 0
    assert report["metrics"]["premature_stop"]["total"] == 0
    replay = inspect_run(output / "responses.jsonl")
    assert replay["metrics"] == report["metrics"]
    assert replay["lengths"] == report["lengths"]


def test_unclosed_thinking_and_journals_without_drafts(tmp_path):
    folder = tmp_path / "batch"
    folder.mkdir()
    (folder / "JOURNAL.jsonl").write_text(json.dumps({
        "step": 8, "parents": [0], "operators_used": ["draft"],
        "operators_metrics": [{"completion_text": "Consider use_fast=True\n```python\nx=1"}],
    }) + "\n")
    empty = folder / "empty"
    empty.mkdir()
    (empty / "JOURNAL.jsonl").write_text('{"data": {"step": 0}}\n')
    report = evaluate_folder(folder, tmp_path / "result")
    assert report["journal_count"] == 2
    assert report["journals_without_drafts"] == 1
    assert report["metrics"]["thinking_explicit_identifier"]["hits"] == 1
    assert report["metrics"]["final_code_explicit_identifier"]["hits"] == 0
    assert report["metrics"]["thinking_closed"]["hits"] == 0

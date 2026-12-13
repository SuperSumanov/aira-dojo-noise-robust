"""All-buggy-node discovery, reusable rules and single-batch workflow tests."""

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from mle_policy.src.self_distillation.bug_memory.mine_batch import export_specs, load_specs
from mle_policy.src.self_distillation.bug_memory.evaluate_batch import evaluate_completion
from mle_policy.src.self_distillation.bug_memory.journals import discover, error_lines, extract_journal
from mle_policy.src.self_distillation.bug_memory.mine_batch import mine_batch, mine_task
from mle_policy.src.self_distillation.bug_memory.evaluate_batch import evaluate_batch
from mle_policy.src.self_distillation.chaii_test.evaluation import analyze_record


EXAMPLE_SPECS = load_specs(Path(__file__).parents[1] / "src/self_distillation/bug_memory/example_specs.json")

def write_journal(path, nodes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps({"data": node}) for node in nodes) + "\n", encoding="utf-8")


def node(step, operator=None, parents=(), text="answer", output="ok", code="x = 1", buggy=True):
    return {"id": f"id-{step}", "step": step, "parents": list(parents),
            "operators_used": [operator] if operator else [],
            "operators_metrics": [{"completion_text": text}], "term_out": output, "code": code, "is_buggy": buggy}


def test_reads_all_buggy_operations_including_orphans_and_terminal_failures(tmp_path):
    nodes = [node(0), node(1, "draft", [0]),
             node(2, "debug", [1], buggy=False), node(3, "improve", [999]),
             node(4, "debug", [3], text=None, output=""),
             node(5, "other", [0], buggy=None)]
    path = tmp_path / "batch" / "dog-breed-identification-1" / "run" / "json" / "JOURNAL.jsonl"
    write_journal(path, nodes)
    (path.parent / "journal.jsonl").write_text("{}")
    discovered = list(discover(tmp_path / "batch"))
    assert len(discovered) == 1
    _, group = discovered[0]
    run = extract_journal(path, group)
    assert run["node_count"] == 6
    assert [n["node_id"] for n in run["buggy_nodes"]] == ["id-1", "id-3", "id-4"]
    assert [n["operation"] for n in run["buggy_nodes"]] == ["draft", "improve", "debug"]
    assert run["buggy_nodes"][-1]["completion_text"] is None
    assert run["buggy_nodes"][-1]["execution_observed"] is False


def test_first_step_wins_but_duplicate_ids_across_steps_fail(tmp_path):
    first = node(1, "debug")
    second = {**first, "id": "another"}
    path = tmp_path / "JOURNAL.jsonl"
    group = {"task": "dog-breed-identification", "batch": "source", "variant": "dog"}
    write_journal(path, [first, second])
    assert [item["node_id"] for item in extract_journal(path, group)["buggy_nodes"]] == [first["id"]]
    write_journal(path, [first, {**first, "step": 2}])
    with pytest.raises(ValueError, match="Repeated node id"):
        extract_journal(path, group)


def test_mining_counts_unique_buggy_nodes_and_excludes_source_lines():
    text = "\x1b[31mERROR:ERROR:AttributeError: 'Image' object has no attribute 'shape'\x1b[0m\n"
    text += "AttributeError: 'Image' object has no attribute 'shape'Execution time: 5 seconds\n"
    text += "    711 except TypeError:\nValueError: Caught ValueError in DataLoader worker process 0.\n"
    assert error_lines(text) == ["AttributeError: 'Image' object has no attribute 'shape'"]
    errors = error_lines(text)
    nodes = [{"journal": "a", "node_id": "same", "line": 1, "errors": errors}] * 4
    nodes += [{"journal": "b", "node_id": "same", "line": 1, "errors": errors},
              {"journal": "b", "node_id": "timeout", "line": 2, "errors": ["TimeoutError: limit"]},
              {"journal": "b", "node_id": "no-exception", "line": 3, "errors": []}]
    mined = mine_task(nodes)
    assert mined["buggy_nodes"] == 4
    assert mined["nodes_with_exception"] == 3
    assert mined["exceptions"][0]["nodes"] == 2
    assert mined["exceptions"][0]["text"] == errors[0]
    assert mined["exceptions"][0]["examples"][0] == {"journal": "a", "line": 1, "node_id": "same"}
    assert any(row["text"] == "TimeoutError: limit" for row in mined["exceptions"])


@pytest.mark.parametrize("text, mode", [
    ("Consider use_fast=False and fast tokenizer\n</think>\n```python\nuse_fast=True\n```", "thinking"),
    ("Discuss XLMRobertaTokenizerFast but not closed", "thinking"),
    ("```python\nuse_fast=False\n```", "answer"),
])
def test_chaii_knowledge_indicators_match_existing_evaluator(text, mode):
    spec = EXAMPLE_SPECS[0]
    current = evaluate_completion(text, spec, mode)
    old = analyze_record({"sample_index": 0, "response": {"choices": [{
        "finish_reason": None, "message": {"content": text}}]}}, mode)
    for key in ("thinking_explicit_identifier", "thinking_including_description", "final_code_explicit_identifier"):
        assert current[key] == old[key]


def test_spec_roundtrip_and_invalid_regex(tmp_path):
    path = tmp_path / "catalog.json"
    export_specs(path, EXAMPLE_SPECS)
    assert load_specs(path) == EXAMPLE_SPECS
    with pytest.raises(re.error):
        replace(EXAMPLE_SPECS[0], error_patterns=("[",))


def test_independent_batch_workflow_does_not_require_source_batch_for_evaluation(tmp_path):
    task = "tensorflow2-question-answering"
    error = "AttributeError: 'torch._C._CudaDeviceProperties' object has no attribute 'total_mem'"
    source = tmp_path / "z-source"
    target = tmp_path / "a-target"
    for batch, output in [(source, error), (target, "ok")]:
        write_journal(batch / task / "run" / "json" / "JOURNAL.jsonl", [
            node(0), node(1, "draft", [0], output=output, code="x.total_mem"),
            node(2, "debug", [1], text="Use total_memory"),
        ])
    mining = mine_batch(source, tmp_path / "mining", [task])
    assert mining["batch"] == "z-source"
    assert {p.name for p in (tmp_path / "mining").iterdir()} == {"mining.json", "mining.md", "catalog.json"}
    assert mining["tasks"][task]["buggy_nodes"] == 2
    catalog = load_specs(tmp_path / "mining" / "catalog.json")
    result = evaluate_batch(target, catalog, tmp_path / "evaluation")
    assert result["batch"] == "a-target"
    assert result["summaries"][0]["metrics"]["observed_bug"]["rate"] == 0
    assert result["summaries"][0]["buggy_nodes"] == 2
    assert "discovery" not in result and "trends" not in result
    assert (tmp_path / "evaluation" / "report.md").exists()
    assert len((tmp_path / "evaluation" / "samples.jsonl").read_text().splitlines()) == 2
    assert list(discover(tmp_path, [task])) == []


def test_exception_message_ties_have_deterministic_order():
    errors = ["ValueError: beta failure", "ValueError: alpha failure"]
    event = {"journal": "a", "node_id": "a", "line": 1, "errors": errors}
    first = mine_task([event])
    second = mine_task([{**event, "errors": list(reversed(errors))}])
    assert [(row["text"], row["nodes"]) for row in first["exceptions"]] == [
        (row["text"], row["nodes"]) for row in second["exceptions"]]
    assert first["exceptions"][0]["text"] == "ValueError: alpha failure"


def test_number_normalization_merges_only_when_enabled():
    events = [{"journal": "a", "node_id": str(i), "line": i + 1, "errors": [
        f"RuntimeError: expected input to have {expected} channels but got {actual} channels instead"
    ]} for i, (expected, actual) in enumerate([(3, 1), (64, 32)])]
    events[0]["errors"] *= 2
    exact = mine_task(events)
    normalized = mine_task(events, normalize_numbers=True)
    assert len(exact["exceptions"]) == 2
    assert all(row["nodes"] == 1 for row in exact["exceptions"])
    assert len(normalized["exceptions"]) == 1
    assert normalized["exceptions"][0]["nodes"] == 2
    assert exact["exceptions"][0]["text"] == events[0]["errors"][0]
    assert normalized["exceptions"][0]["text"] == (
        "RuntimeError: expected input to have NUM channels but got NUM channels instead")


@pytest.mark.parametrize("normalize_numbers", [False, True])
def test_evaluation_matches_original_errors_with_either_mining_number_setting(tmp_path, normalize_numbers):
    spec = next(spec for spec in EXAMPLE_SPECS if spec.id == "tgs_channel_mismatch")
    batch = tmp_path / "source"
    error = "RuntimeError: expected input to have 3 channels, but got 1 channels instead"
    write_journal(batch / spec.task / "run" / "json" / "JOURNAL.jsonl", [
        node(0), node(1, "draft", [0], output=error), node(2, "debug", [1]),
    ])
    # The selected bug is outside the displayed top entry but still in the source journal.
    for step in (3, 4):
        with (batch / spec.task / "run" / "json" / "JOURNAL.jsonl").open("a") as handle:
            handle.write(json.dumps({"data": node(step, "draft" if step == 3 else "debug",
                                                   [0] if step == 3 else [3],
                                                   output="AttributeError: common error")}) + "\n")
    mine_batch(batch, tmp_path / "mining", [spec.task], top=1, normalize_numbers=normalize_numbers)
    manifest = json.loads((tmp_path / "mining" / "mining.json").read_text())
    assert manifest["parameters"]["normalize_numbers"] is normalize_numbers
    assert len(manifest["tasks"][spec.task]["exceptions"]) == 1
    assert manifest["tasks"][spec.task]["exceptions"][0]["text"] == "AttributeError: common error"
    result = evaluate_batch(batch, [spec], tmp_path / "evaluation")
    assert result["summaries"][0]["metrics"]["observed_bug"]["hits"] == 1


def test_successful_and_unlabelled_nodes_are_excluded_and_empty_buggy_nodes_count(tmp_path):
    spec = next(spec for spec in EXAMPLE_SPECS if spec.id == "tfqa_cuda_total_mem")
    error = "AttributeError: 'torch._C._CudaDeviceProperties' object has no attribute 'total_mem'"
    batch = tmp_path / "source"
    write_journal(batch / spec.task / "run" / "json" / "JOURNAL.jsonl", [
        node(1, "improve", [999], output=error),
        node(2, "debug", [1], output="", text=None),
        node(3, "draft", [0], output=error, buggy=False),
        node(4, "debug", [1], output=error, buggy=None),
    ])
    result = evaluate_batch(batch, [spec], tmp_path / "evaluation")
    summary = result["summaries"][0]
    assert summary["buggy_nodes"] == 2
    assert summary["nodes_with_exception"] == 1
    assert summary["metrics"]["observed_bug"]["hits"] == 1
    assert summary["metrics"]["observed_bug"]["total"] == 2
    assert summary["completion_available"] == 1
    assert set(summary["by_operation"]) == {"improve", "debug"}
    empty = tmp_path / "empty"
    write_journal(empty / spec.task / "run" / "json" / "JOURNAL.jsonl", [node(1, buggy=False)])
    result = evaluate_batch(empty, [spec], tmp_path / "empty-evaluation")
    assert result["summaries"][0]["metrics"]["observed_bug"]["total"] == 0


def test_custom_spec_drives_text_matching_without_code_parsing():
    spec = replace(EXAMPLE_SPECS[0], id="custom_bug", identifier_patterns=(r"\bcustom_api\b",),
                   description_patterns=(r"(?i)custom failure",))
    result = evaluate_completion("custom failure\n</think>\n```python\ncustom_api(\n```", spec)
    assert result["thinking_including_description"] is True
    assert result["thinking_explicit_identifier"] is False
    assert result["final_code_explicit_identifier"] is True
    assert result["has_final_code"] is True


@pytest.mark.parametrize("normalize_numbers", [False, True])
def test_generated_catalog_matches_ranked_errors(tmp_path, normalize_numbers):
    task = "tgs-salt-identification-challenge"
    batch = tmp_path / "source"
    errors = ["ValueError: shape [3, 1] (NUM)", "ValueError: shape [64, 32] (NUM)",
              "ValueError: shape [NUM, NUM] (NUM)", "ValueError: fourth", "ValueError: fifth"]
    write_journal(batch / task / "run/json/JOURNAL.jsonl", [
        node(i + 1, "draft", output=error) for i, error in enumerate(errors)])
    mining = mine_batch(batch, tmp_path / "mining", [task], normalize_numbers=normalize_numbers)
    specs = load_specs(tmp_path / "mining/catalog.json")
    assert mining["parameters"]["top"] == 3
    assert len(specs) == 3
    assert len({spec.id for spec in specs}) == 3
    assert all(not spec.identifier_patterns and not spec.description_patterns for spec in specs)
    result = evaluate_batch(batch, specs, tmp_path / "evaluation")
    for item, spec, summary in zip(mining["tasks"][task]["exceptions"], specs, result["summaries"]):
        assert spec.title == item["text"]
        assert summary["metrics"]["observed_bug"]["hits"] == item["nodes"]
    if normalize_numbers:
        assert result["summaries"][0]["metrics"]["observed_bug"]["hits"] == 3


def test_mining_without_exceptions_writes_empty_catalog(tmp_path):
    task = "dog-breed-identification"
    batch = tmp_path / "source"
    write_journal(batch / task / "run/json/JOURNAL.jsonl", [node(1, "draft")])
    mine_batch(batch, tmp_path / "mining", [task])
    assert load_specs(tmp_path / "mining/catalog.json") == ()


def test_batch_counts_include_all_nodes_once_across_specs(tmp_path):
    spec = EXAMPLE_SPECS[0]
    batch = tmp_path / 'source'
    write_journal(batch / spec.task / 'run/json/JOURNAL.jsonl', [
        node(0), node(1, 'draft', output='ValueError: failure'),
        node(2, 'debug', buggy=False), node(3, 'improve', buggy=None),
    ])
    mining = mine_batch(batch, tmp_path / 'mining', [spec.task])
    evaluation = evaluate_batch(batch, [spec, replace(spec, id='another_bug')], tmp_path / 'evaluation')
    for result in (mining, evaluation):
        assert result['node_count'] == 4
        assert result['buggy_node_count'] == 1
        assert result['buggy_node_rate'] == 0.25
    for summary in evaluation['summaries']:
        assert summary['node_count'] == 4
        assert summary['buggy_nodes'] == 1
        assert summary['buggy_node_rate'] == 0.25
    assert '25.00%' in (tmp_path / 'evaluation/report.md').read_text()

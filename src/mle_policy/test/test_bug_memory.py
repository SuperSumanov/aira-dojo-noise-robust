"""Offline discovery, ancestry, reusable rules and single-batch workflow tests."""

import json
import re
from dataclasses import replace

import pytest

from mle_policy.src.self_distillation.bug_memory.constants import BUG_SPECS, export_specs, load_specs
from mle_policy.src.self_distillation.bug_memory.evaluate_batch import code_diagnostics, evaluate_completion
from mle_policy.src.self_distillation.bug_memory.journals import discover, error_lines, extract_journal
from mle_policy.src.self_distillation.bug_memory.mine_batch import mine_batch, mine_task
from mle_policy.src.self_distillation.bug_memory.make_specs import make_specs
from mle_policy.src.self_distillation.bug_memory.evaluate_batch import evaluate_batch
from mle_policy.src.self_distillation.chaii_test.evaluation import analyze_record


def write_journal(path, nodes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps({"data": node}) for node in nodes) + "\n", encoding="utf-8")


def node(step, operator=None, parents=(), text="answer", output="ok", code="x = 1"):
    return {"id": f"id-{step}", "step": step, "parents": list(parents),
            "operators_used": [operator] if operator else [],
            "operators_metrics": [{"completion_text": text}], "term_out": output, "code": code}


def test_ancestry_uses_parent_edges_not_step_order_and_keeps_all_drafts(tmp_path):
    error = "AttributeError: 'Image' object has no attribute 'shape'"
    nodes = [node(0), node(1, "draft", [0], output=error), node(2, "draft", [0]),
             node(3, "debug", [1]), node(4, "improve", [3], output=error),
             node(5, "debug", [4]), node(6, "debug", [2])]
    path = tmp_path / "1115" / "dog-breed-identification-1" / "run" / "json" / "JOURNAL.jsonl"
    write_journal(path, nodes)
    (path.parent / "journal.jsonl").write_text("{}")
    discovered = list(discover(tmp_path / "1115"))
    assert len(discovered) == 1
    _, group = discovered[0]
    run = extract_journal(path, group)
    assert [d["step"] for d in run["drafts"]] == [1, 2]
    events = run["debug_events"]
    assert events[0]["draft_ids"] == events[1]["draft_ids"] == ["id-1"]
    assert events[2]["draft_ids"] == ["id-2"]
    assert [event["direct_draft"] for event in events] == [True, False, True]
    assert not run["unresolved_parents"]


def test_missing_completion_and_reused_step_do_not_erase_earlier_draft(tmp_path):
    nodes = [node(0), node(1, "draft", [0], text=None, output=""), node(2, "debug", [1])]
    replacement = node(1)
    replacement["id"] = "later-root"
    nodes.append(replacement)
    path = tmp_path / "JOURNAL.jsonl"
    write_journal(path, nodes)
    run = extract_journal(path, {"task": "dog-breed-identification", "batch": "1115", "variant": "dog"})
    assert len(run["drafts"]) == 1
    assert run["drafts"][0]["completion_text"] is None
    assert run["drafts"][0]["execution_observed"] is False
    assert run["debug_events"][0]["parent_id"] == "id-1"
    assert run["duplicate_steps"][0]["node_id"] == "later-root"


def test_mining_counts_unique_failing_parents_and_excludes_source_lines():
    text = "\x1b[31mERROR:ERROR:AttributeError: 'Image' object has no attribute 'shape'\x1b[0m\n"
    text += "AttributeError: 'Image' object has no attribute 'shape'Execution time: 5 seconds\n"
    text += "    711 except TypeError:\nValueError: Caught ValueError in DataLoader worker process 0.\n"
    assert error_lines(text) == ["AttributeError: 'Image' object has no attribute 'shape'"]
    errors = error_lines(text)
    events = [{"journal": "a", "parent_id": "same", "errors": errors}] * 4
    events += [{"journal": "b", "parent_id": "other", "errors": errors},
               {"journal": "b", "parent_id": "timeout", "errors": ["TimeoutError: limit"]}]
    mined = mine_task(events)
    assert mined["unique_debugged_parents"] == 3
    assert mined["exceptions"][0]["parents"] == 2
    assert mined["exceptions"][0]["text"] == errors[0]
    assert mined["exceptions"][0]["examples"][0]["journal"] == "a"
    assert any(row["text"] == "TimeoutError: limit" for row in mined["exceptions"])


@pytest.mark.parametrize("text, mode", [
    ("Consider use_fast=False and fast tokenizer\n</think>\n```python\nuse_fast=True\n```", "thinking"),
    ("Discuss XLMRobertaTokenizerFast but not closed", "thinking"),
    ("```python\nuse_fast=False\n```", "answer"),
])
def test_chaii_knowledge_indicators_match_existing_evaluator(text, mode):
    spec = BUG_SPECS[0]
    current = evaluate_completion(text, spec, mode)
    old = analyze_record({"sample_index": 0, "response": {"choices": [{
        "finish_reason": None, "message": {"content": text}}]}}, mode)
    for key in ("thinking_explicit_identifier", "thinking_including_description", "final_code_explicit_identifier"):
        assert current[key] == old[key]


@pytest.mark.parametrize("check, code, bug, fix", [
    ("random_erasing_order", "t.Compose([t.RandomErasing(), t.ToTensor()])", True, False),
    ("random_erasing_order", "t.Compose([t.ToTensor(), t.RandomErasing()])", False, True),
    ("random_erasing_order", "t.Compose([t.ToTensor(), t.Normalize([], [])])", False, False),
    ("cuda_memory_attribute", "# x.total_mem\nx.total_memory", False, True),
    ("cuda_memory_attribute", "x.total_mem", True, False),
    ("cuda_memory_attribute", "x.total_memory_used", False, False),
])
def test_code_diagnostics_are_structural(check, code, bug, fix):
    result = code_diagnostics(code, check)
    assert result["code_bug_pattern"] is bug
    assert result["code_fix_pattern"] is fix


def test_missing_or_unparseable_code_is_unknown():
    assert code_diagnostics("x =", "cuda_memory_attribute")["code_bug_pattern"] is None
    assert code_diagnostics("", "random_erasing_order")["code_fix_pattern"] is None


def test_spec_roundtrip_and_invalid_regex(tmp_path):
    path = tmp_path / "catalog.json"
    export_specs(path)
    assert load_specs(path) == BUG_SPECS
    with pytest.raises(re.error):
        replace(BUG_SPECS[0], error_patterns=("[",))


def test_independent_batch_workflow_does_not_require_source_batch_for_evaluation(tmp_path):
    task = "tensorflow2-question-answering"
    spec = next(spec for spec in BUG_SPECS if spec.task == task)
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
    assert mining["tasks"][task]["unique_debugged_parents"] == 1
    catalog = make_specs(tmp_path / "mining", [spec], tmp_path / "specs")
    assert catalog[0].discovery_batch == "z-source"
    assert load_specs(tmp_path / "specs" / "catalog.json") == catalog
    result = evaluate_batch(target, catalog, tmp_path / "evaluation")
    assert result["batch"] == "a-target"
    assert result["summaries"][0]["metrics"]["root_observed_bug"]["rate"] == 0
    assert "discovery" not in result and "trends" not in result
    assert (tmp_path / "evaluation" / "report.md").exists()
    assert len((tmp_path / "evaluation" / "samples.jsonl").read_text().splitlines()) == 1
    assert list(discover(tmp_path, [task])) == []


def test_spec_creation_rejects_unsupported_rules(tmp_path):
    task = "tensorflow2-question-answering"
    spec = next(spec for spec in BUG_SPECS if spec.task == task)
    batch = tmp_path / "source"
    write_journal(batch / task / "run" / "json" / "JOURNAL.jsonl", [
        node(0), node(1, "draft", [0]), node(2, "debug", [1]),
    ])
    mine_batch(batch, tmp_path / "mining", [task])
    with pytest.raises(ValueError, match="must match mining evidence"):
        make_specs(tmp_path / "mining", [spec], tmp_path / "specs")
    assert not (tmp_path / "specs").exists()


def test_exception_message_ties_have_deterministic_order():
    errors = ["ValueError: beta failure", "ValueError: alpha failure"]
    event = {"journal": "a", "parent_id": "a", "errors": errors}
    first = mine_task([event])
    second = mine_task([{**event, "errors": list(reversed(errors))}])
    assert [(row["text"], row["parents"]) for row in first["exceptions"]] == [
        (row["text"], row["parents"]) for row in second["exceptions"]]
    assert first["exceptions"][0]["text"] == "ValueError: alpha failure"


def test_number_normalization_merges_only_when_enabled():
    events = [{"journal": "a", "parent_id": str(i), "errors": [
        f"RuntimeError: expected input to have {expected} channels but got {actual} channels instead"
    ]} for i, (expected, actual) in enumerate([(3, 1), (64, 32)])]
    events[0]["errors"] *= 2
    exact = mine_task(events)
    normalized = mine_task(events, normalize_numbers=True)
    assert len(exact["exceptions"]) == 2
    assert all(row["parents"] == 1 for row in exact["exceptions"])
    assert len(normalized["exceptions"]) == 1
    assert normalized["exceptions"][0]["parents"] == 2
    assert exact["exceptions"][0]["text"] == events[0]["errors"][0]
    assert normalized["exceptions"][0]["text"] == (
        "RuntimeError: expected input to have NUM channels but got NUM channels instead")


@pytest.mark.parametrize("normalize_numbers", [False, True])
def test_spec_validation_matches_original_errors_with_either_number_setting(tmp_path, normalize_numbers):
    spec = next(spec for spec in BUG_SPECS if spec.id == "tgs_channel_mismatch")
    batch = tmp_path / "source"
    error = "RuntimeError: expected input to have 3 channels, but got 1 channels instead"
    write_journal(batch / spec.task / "run" / "json" / "JOURNAL.jsonl", [
        node(0), node(1, "draft", [0], output=error), node(2, "debug", [1]),
    ])
    # The selected bug is outside the displayed top entry but still in the corpus.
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
    catalog = make_specs(tmp_path / "mining", [spec], tmp_path / "specs")
    assert catalog[0].error_patterns == spec.error_patterns

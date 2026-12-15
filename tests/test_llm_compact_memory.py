import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from hydra import compose, initialize_config_dir
from hydra.utils import instantiate

from dojo.core.solvers.llm_helpers.generic_llm import GenericLLM
from dojo.core.solvers.operators.draft import draft_op
from dojo.core.solvers.operators.improve import improve_op
from dojo.core.solvers.operators.memory import create_solution_memory_op
from dojo.core.solvers.utils.journal import Journal, Node


def test_compact_memory_round_trip(monkeypatch):
    config_dir = Path(__file__).parents[1] / "src/dojo/configs"
    with initialize_config_dir(config_dir=str(config_dir), version_base=None):
        config = compose(config_name="default_runner", overrides=[
            "+_exp=mlebench/aira_mcts_qwen_medium_lora",
            "solver=mlebench/warmup_mcts",
            "solver/memory=llm_compact_memory",
            *(f"solver/client@solver.operators.{name}.llm.client=litellm_qwen3.8-27b"
              for name in ("memory", "draft", "improve", "analyze", "debug")),
        ])
    cfg = SimpleNamespace(
        memory=instantiate(config.solver.memory),
        operators=instantiate(config.solver.operators, _convert_="object"),
        available_packages=[], execution_timeout=600, step_limit=10, data_preview=False,
    )
    client = SimpleNamespace(client_content_key="content", query=AsyncMock(side_effect=[
        ("draft", {}), ("<think>hidden</think>summary one", {}),
        ("improve", {}), ("summary two", {}), ("draft", {}),
    ]))
    monkeypatch.setattr("dojo.core.solvers.llm_helpers.generic_llm.get_client", lambda cfg: client)
    task = "Maximize Jaccard"
    memory = create_solution_memory_op(cfg, task)
    draft = GenericLLM(cfg.operators["draft"])
    improve = GenericLLM(cfg.operators["improve"])
    journal = Journal()
    journal.append(Node(code=""))
    _, metrics = asyncio.run(draft_op(draft, cfg, memory, task, journal, 0, 600))
    assert client.query.await_count == 1
    assert "memory_metrics" not in metrics
    for operation, plan, analysis in [("draft", "baseline", "crash"), ("debug", "fix1", "still broken"),
                                      ("debug", "fix2", "worked")]:
        journal.append(Node(code="private_code", plan=plan, analysis=analysis, parents=[journal[-1]],
                            operators_used=[operation], operators_metrics=[metrics], is_buggy=plan != "fix2"))
    journal[-1].metric = SimpleNamespace(value=0.713)
    _, metrics = asyncio.run(improve_op(improve, cfg, memory, task, journal, journal[-1], 3, 600))
    prompt = client.query.await_args_list[1].args[0][1]["content"]
    assert prompt.index("baseline") < prompt.index("fix1") < prompt.index("fix2")
    assert all(text in prompt for text in [task, "crash", "still broken", "worked", "0.713"])
    assert "private_code" not in prompt
    journal.append(Node(code="new_code", plan="ensemble", analysis="failed", is_buggy=True,
                        operators_used=["improve"], operators_metrics=[metrics], parents=[journal[-1]]))
    assert journal[-1].operators_used == ["improve", "memory"]
    record = journal[-1].operators_metrics[1]
    assert record["prompt_messages"][1]["content"] == prompt
    assert record["completion_text"] == "<think>hidden</think>summary one"
    assert record["usage"]["cumulative_num_llm_calls"] == 1
    _, metrics = asyncio.run(draft_op(draft, cfg, memory, task, journal, 4, 600))
    prompt = client.query.await_args_list[3].args[0][1]["content"]
    assert "summary one" in prompt and "ensemble" in prompt
    assert all(text not in prompt for text in ["fix1", "hidden", "private_code"])
    assert "summary two" in metrics["prompt_messages"][1]["content"]
    node = Node(code="draft", plan="next", operators_used=["draft"], operators_metrics=[metrics])
    assert node.operators_used == ["draft", "memory"]
    assert node.operators_metrics[1]["completion_text"] == "summary two"
    assert "max_tokens" not in client.query.await_args_list[1].kwargs
    assert cfg.memory.memory_op_kwargs["max_length"] == 60000
    cfg.memory.memory_op_kwargs["max_length"] = 8
    raw = "<think>" + "reasoning" * 20000 + "</think>best=0.9 extra"
    client.query.side_effect = [(raw, {}), ("<think>unfinished", {}), ("<think>done</think>", {})]
    summary, record = asyncio.run(memory(journal))
    assert summary == "best=0.9"
    assert record["completion_text"] == raw
    summary, _ = asyncio.run(memory(journal))
    assert summary == "<think>u"
    summary, _ = asyncio.run(memory(journal))
    assert summary == ""
    saved = Journal()
    saved.append(node)
    restored = Journal.from_export_data(saved.export_data())
    assert restored[0].operators_used == ["draft", "memory"]
    assert restored[0].operators_metrics == node.operators_metrics

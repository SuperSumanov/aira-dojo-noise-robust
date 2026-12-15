# LLM Compact Memory：给下一轮搜索保留方案和得分

这项实验是为将来接入 mini-swe-agent 做准备。我们先借用 AIRA-dojo 的搜索和执行环境，测试训练算法和数据处理流程如何处理经过模型压缩的历史。目标不是改进 AIRA-dojo 的搜索流程。对训练来说，关键是能分清模型做决策时看到了什么，以及这段记忆是怎么生成的。

## 记忆怎样更新

1. 第一次 draft 使用 `(No memory available.)`，跳过总结调用。之后每次 draft 或 improve 前，按当前搜索的 journal 写入顺序往回找最近一次 draft 或 improve，从它的用户 prompt 中取出当时的记忆。这里看的是搜索时间顺序，因此即使 MCTS 换了分支，也能带上刚试过的方案。
2. 把旧记忆、任务描述、上一次 draft 或 improve 和此后所有 debug 的记录交给总结模型。每次尝试包含步骤和父节点编号、计划、执行分析、是否出错以及有效得分。debug 自己生成代码时仍使用原来的祖先节点记忆。
3. 总结模型按方案合并记录，先列最佳可比结果，再保留各方案的关键差异、评估条件和准确得分。debug 只留反复出现的问题、影响复现的修复和未解决的障碍。长历史的目标是 5K–10K tokens，短历史按需总结。结果写入本轮 draft 或 improve 的用户 prompt，供下一轮继续更新。

生成长度交给 vLLM 控制。对 `parse_thinking_tags` 的返回文本只做长度裁剪，按 `solver.memory.memory_op_kwargs.max_length` 默认保留前 60,000 个字符。解析结果为空或含未闭合的 `<think>` 时也按相同规则处理。节点记录中的 `completion_text` 保留原始回复。

例如，`draft → debug → debug → improve` 中，前两次尝试都因慢分词器缺少字符偏移而失败，换用快速分词器后验证集 Jaccard 为 0.713。送给 improve 的记忆只需保留“XLM-R，使用快速分词器获取字符偏移，验证集 Jaccard 0.713”。

## `memory_metrics` 怎样进入 `operators_metrics`

以 MCTS 的一次 improve 为例。`metrics` 是一次调用返回的字典，`operators_metrics` 是一个节点保存的调用记录列表。`memory_metrics` 只在创建节点之前临时放在 improve 的字典里。

1. `core/solvers/operators/memory.py` 的 `llm_compact_memory` 返回两份数据：供策略阅读的总结文本，以及总结模型的调用记录。`improve.py` 把文本放进 `improve_data["memory"]`，再把两次调用的记录一起传回 solver。这样 `execute_op_plan_code` 仍然只需返回 `plan, code, metrics`。`draft.py` 同理。

```python
memory, memory_metrics = await memory_op(journal, input_node)
improve_data["memory"] = memory
output, metrics = await improve_llm(query_data=improve_data)
if memory_metrics is not None:
    metrics["memory_metrics"] = memory_metrics
return output, metrics
```

2. `solvers/mcts/mcts.py` 用 `operators_used=["improve"], operators_metrics=[metrics]` 创建 `MCTSNode`。这时 `metrics` 就是列表第 0 项。构造节点时，`core/solvers/utils/journal.py` 的 `Node.__post_init__` 自动执行下面这段代码：

```python
if self.operators_metrics and "memory_metrics" in self.operators_metrics[0]:
    self.operators_used.append("memory")
    self.operators_metrics.append(self.operators_metrics[0].pop("memory_metrics"))
```

3. `pop` 从 improve 记录中移除临时字段，`append` 把取出的整份记录放到第 1 项。之后 solver 再追加 analysis。Journal 导出时直接保存这两个列表；恢复时第 0 项已经没有临时字段，所以不会重复追加 memory。

| 下标 | `operators_used` | `operators_metrics` 中对应的内容 |
| --- | --- | --- |
| 0 | `improve` | 生成方案的 prompt、回复和用量，prompt 里包含总结文本 |
| 1 | `memory` | 生成这份总结的 prompt、回复和用量 |
| 2 | `analysis` | 分析执行结果的 prompt、回复和用量 |

保留第 0 项的原因可以看 `src/mle_policy/src/data/journal.py` 和 `src/mle_policy/src/data/hindsight/regenerate.py`：前者用首项判断操作类型，后者从首项取出生成方案时的原始 prompt。

## 节点里能读到什么

调用总结模型后，使用这份记忆的节点会单独记录 `memory`。例如 improve 节点完成分析后，`operators_used` 为 `["improve", "memory", "analysis"]`，`operators_metrics` 与之逐项对应。为了兼容按首项读取方案的代码，主操作仍排第一，实际执行顺序是先压缩再生成方案。首次 draft、普通记忆和 debug 没有总结调用，也就没有 `memory` 条目。

- 要还原策略当时看到的记忆，读该节点的 `operators_metrics[0]["prompt_messages"][1]["content"]`。draft 的记忆标题是 `PREVIOUSLY EXPLORED IDEAS`，improve 的是 `PREVIOUSLY EXPLORED IMPROVEMENT IDEAS`。
- 要把压缩本身作为训练样本，按 `operators_used` 中 `memory` 的位置取对应的 `operators_metrics`。其中 `prompt_messages` 是总结输入，`completion_text` 是原始回复，`usage` 是用量。下游方案 prompt 使用去掉思考部分的总结。

实现见 `src/dojo/core/solvers/operators/memory.py`，总结提示词和生成参数见 `src/dojo/configs/solver/operators/mlebench/memory_operators/llm_compact_memory.yaml`。节点写入和导出分别见 `src/dojo/solvers/mcts/mcts.py` 和 `src/dojo/core/solvers/utils/journal.py`。

## chaii 并行搜索示例

在仓库根目录、`aira-dojo` 环境中运行。`srun_pool` 最多并行 6 个任务，每个任务使用 1 张 GPU 和 6 个 CPU 核。单次代码执行限时 2 小时，每个搜索任务限时 24 小时。模型服务的本地转发需要在实际执行任务的计算节点上可用。

```bash
python -m dojo.main_runner_job_array \
  +_exp=mlebench/aira_mcts_qwen_medium_lora \
  benchmark=mlebench/warmup \
  benchmark.warmup_root="$PWD/data/mlebench_warmup" \
  benchmark.warmup_version=v1 \
  'benchmark.tasks=[chaii-hindi-and-tamil-question-answering]' \
  solver=mlebench/warmup_mcts \
  solver/memory=llm_compact_memory \
  'solver/client@solver.operators.memory.llm.client=litellm_qwen3.8-27b' \
  'solver/client@solver.operators.analyze.llm.client=litellm_qwen3.8-27b' \
  'solver/client@solver.operators.debug.llm.client=litellm_qwen3.8-27b' \
  'solver/client@solver.operators.draft.llm.client=litellm_qwen3.8-27b' \
  'solver/client@solver.operators.improve.llm.client=litellm_qwen3.8-27b' \
  metadata.git_issue_id=chaii-hindi-and-tamil-question-answering-8seeds-llm-compact-memory \
  solver.execution_timeout=7200 \
  solver.time_limit_secs=86400 \
  solver.num_children=2 \
  launcher=srun_pool \
  launcher.debug=false \
  launcher.max_parallel=6 \
  launcher.cpus_per_step=6 \
  launcher.gpus_per_step=1 \
  logger.use_wandb=false
```

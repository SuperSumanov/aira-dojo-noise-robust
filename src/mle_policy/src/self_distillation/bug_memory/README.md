# 单 batch 的 buggy node 分析

两个入口分别挖掘异常并自动生成 specification JSON、用该 JSON 评测一个 batch。范围统一为所有有 operation 且 `is_buggy == true` 的节点。
空初始占位节点也可能被标记为 buggy，通过空 `operators_used` 排除。
每个节点读取自身的执行输出和完整 `operators_metrics[0].completion_text`，包含 draft、debug、improve 及其他 operation。
失败后没有继续 debug 的末尾节点也计入统计。

## 准备

从仓库根目录运行，Python >= 3.10，依赖标准库：

```bash
source /auxstore/cse/d10/data/s1155173938/miniconda3/bin/activate aira-dojo
export PYTHONPATH="$PWD/src:$PWD"
```

## 1. Mining：统计完整异常消息

```bash
python -m mle_policy.src.self_distillation.bug_memory.mine_batch \
  --batch data/augmented_mle_critic/raw_journal/wh/1113 \
  --tasks tgs-salt-identification-challenge \
  --output-dir tmp/exp/buggy_nodes/mining_1113
```

`--batch` 明确指定一个批次，如 `data/augmented_mle_critic/raw_journal/wh/1113`。
其直接子目录为任务或变体，如 `tgs-salt-identification-challenge-1`。
只扫描大写 `JOURNAL.jsonl`；节点按 journal 路径和 node id 标识，同一 journal 重复 id 报错。
相同 step 的不同节点分别保留。成功节点及缺少 buggy 标签的节点跳过。

`--tasks` 默认包含 CHAIi、TGS Salt、Dog Breed、TFQA，也支持自定义任务目录名。
从 buggy node 自身的执行输出提取异常类型和完整消息，去掉 ANSI、重复 traceback 和 DataLoader 外层包装。
同一节点对同一消息只计一次，按命中节点数降序排列。
默认保留数字、大小写和标点；`--normalize-numbers` 将独立数字序列替换成 `NUM`，用于合并排名，生成的报错正则也匹配相应数字。

产物：

- `catalog.json`：每个任务前 `--top` 个异常的 specification，可直接传给评测入口。
- `mining.md`：前 `--top` 条异常消息、节点数、最多三个来源示例。
- `mining.json`：总节点数、buggy node 数、提取到异常的节点数和异常排名。

评测入口的 `--specs` 读取上述 `catalog.json`；`mining.json` 用于查看挖掘统计。
异常示例只保存原始 journal 路径、行号和 node id；代码、思考和执行输出直接查看源 journal。

默认每个任务取前三个异常，`--top 5` 可改为前五个。
生成的 `title` 为异常消息，`discovery_batch` 为当前 batch；id 由任务名和消息摘要组成，跨 batch 的相同消息使用相同 id。
`error_patterns` 自动转义并按整行匹配，默认保留数字、大小写和标点。
开启 `--normalize-numbers` 时，数字位置使用数字正则，原本的字面文本 `NUM` 保留。
没有提取到异常时输出空 catalog。

## 可选：补充知识匹配规则

生成的 `identifier_patterns` 和 `description_patterns` 均为 `[]`，可直接统计报错频率。
如需统计模型是否提及相关知识，在 `catalog.json` 中手动补充这两个字段，
或让 LLM 结合对应源节点的代码、思考和异常消息编写，再审阅结果。
[example_specs.json](example_specs.json) 保存 CHAIi、TGS Salt、Dog Breed、TFQA 的人工规则示例。

三个 patterns 都是 Python 正则列表，列表中任意一条匹配即命中：

| 字段 | 匹配对象 | 用途 |
| --- | --- | --- |
| `error_patterns` | 节点执行输出中提取的异常消息 | 判断该节点是否出现目标 bug，即 `observed_bug` |
| `identifier_patterns` | completion 的思考部分及最终答案代码块，分别匹配 | 检测 use_fast、squeeze 等标识符或代码片段 |
| `description_patterns` | completion 的思考部分 | 检测 fast tokenizer、shape mismatch 等文字描述；与思考中的 identifier 命中合并为 `thinking_including_description` |

文本规则判断内容提及，包含否定、错误示例和无关用法。
空知识规则产生的文本命中 0 没有知识评测含义；只统计异常时看 `observed_bug`。
需要合并不同形状或措辞时，也可根据源节点证据修改 `error_patterns`。

## 2. 应用 spec：统计一个 batch

```bash
python -m mle_policy.src.self_distillation.bug_memory.evaluate_batch \
  --batch data/augmented_mle_critic/raw_journal/wh/1120 \
  --specs tmp/exp/buggy_nodes/mining_1113/catalog.json \
  --output-dir tmp/exp/buggy_nodes/evaluation_1120
```

`--batch` 指定本次要评测的目标批次；`--specs` 指定 mining 生成的 `catalog.json`，也可使用手动补充过知识规则的版本。
跨 batch 比较时，将同一份 catalog 应用于各 batch，保持跟踪的异常一致。

Mining 和 evaluation 的 JSON 与 Markdown 均包含当前所选任务的总节点数、buggy 节点数和 buggy 占比
（`node_count`、`buggy_node_count`、`buggy_node_rate`）。总节点数包含 journal 中的初始占位节点、成功及未标注节点；
buggy 节点沿用有 operation 且 `is_buggy == true` 的口径，占比为二者之比。evaluation 按任务的 summary 也包含总节点数和占比，多个 bug 共用同一任务分母。

`observed_bug` 的分母为对应任务的全部 buggy node，分子为自身执行异常命中规则的节点数。
无执行输出、无可提取异常的 buggy node 也保留在分母，并通过 `nodes_with_exception` 和逐样本 `execution_observed` 显示覆盖。
因此这是各类错误在失败节点中的占比；运行成功率需要另看全体节点的成功/失败比例。

新增 bug 只需修改 specification JSON 中的正则。所有 bug 匹配均由这三组正则驱动。
其余指标复用 CHAIi 的 think / code 解析与 Wilson 比例区间，统计该 buggy node 自身输出的知识提及和最终代码中的文本命中。
`--response-mode` 默认 `thinking`，纯答案数据选 `answer`；缺失 completion 从文本指标分母排除。

产物为 `summary.json`、`samples.jsonl`、规则快照 `catalog.json` 和 `report.md`。
summary 包含按 operation、variant、journal 分组的数据；只有一个 batch，跨 batch 比较由调用者明确选择。
无 buggy node 的任务输出零分母；catalog 指定的任务目录缺失时报错。

## 代码与验证

两个入口各自包含本环节逻辑，也提供同名 Python 函数；共用读取在 `journals.py`，规则定义及 JSON 读写在 `mine_batch.py`。
产物 schema v4，按节点统计。输出目录要求新目录；历史产物保留，使用上述入口重新生成。

```bash
PYTHONPATH="$PWD/src:$PWD" pytest -q src/mle_policy/test/test_bug_memory.py \
  src/mle_policy/test/test_chaii_test.py src/mle_policy/test/test_chaii_inspect.py \
  src/mle_policy/test/test_chaii_journals.py
```

# 路径 OPSD：按终点质量分配经验条数

学生只读起始决策的原始 prompt，教师额外读一段 hindsight context。终点代码用来提炼经验。**终点奖励决定一份实现值得学多少次，节点价值决定从哪些决策开始学。**

## 1. 先定配额，再选择起点

[`experience.py`](../../../../src/data/path_opsd/experience.py) 从 `groups.jsonl` 读路径，从 `samples.jsonl` 索引每次调用。一个 episode 包含一次提案及其后续修复；内部节点只要有可打分的实现，也可以是一条路径的终点。GRPO 与 OPSD 共用[路径奖励和价值计算](../../path/README.md)：R 是当前实现的指数奖励，V 是自身与后代奖励按距离衰减后的加权平均。下文均比较标准化前的 V。

1. **分配终点配额。** 只保留 `V > V(parent)` 的终点。将各任务组内均值为 1 的 R 汇总，按 `目标行数 × R / 所有合格终点的 R 之和` 分配。先向下取整，余下的行按小数部分从大到小补齐，同余量用 seed 随机打破平局。每个终点在所有路径上共用一个配额。
2. **扫描每条路径。** 对每个起点 i，若 `V(i) > V(parent)`，加入单 episode 候选 `i → i`，即使一次就运行成功也可入选。再从下一步开始，取第一个 `V(j) > max(V(i), V(parent))` 的终点，加入跨 episode 候选 `i → j`。第一步的 parent 是虚拟根。即使 i 自身退步，也可以用后续更好的解指导它。
3. **按路径终点 R 加权抽取。** 每轮无放回。路径内从末尾向根依次处理起点，优先把有限的终点配额给较晚的决策。每段经验仍按时间正序提炼。同一段在不同路径上只用一次。耗尽当轮可用组合后才允许重复，每次都重新提炼。`--max-path-draws` 限制每条路径累计有效抽取次数；若无法配满，在调用模型前报错。

例如 `A(1.2) → B(0.7) → C(1.0) → D(1.5)`，括号内是 V。B 没有自身样本，C 虽然比 B 好，仍低于 B 开始前的 A，所以跨段取 B → D。C → C、C → D 也有资格。B → D、C → D 和 D → D 共享 D 的配额。

## 2. 从实际轨迹生成经验

[`build_dataset.py`](../../../../src/data/path_opsd/build_dataset.py) 先排定全部行，再按 `source_journal` 读取原始 journal。单段和跨段都用 `improve` 客户端，从起始 prompt、区间内依次出现的 plan、执行输出、analysis、bug 状态和最后一个 episode 的终点代码提炼。超过 20 步时复用 `regenerate.summarize_trajectory`，每 10 步总结一次，再合并笔记。所有请求共享 `--concurrency` 并发上限。最终提炼遇到结构化输出无效或正文为空时关闭 thinking 重试。

提示词假设 agent 只看到起始 prompt，要求 `hint` 写清四件事：

- **决策**：推荐哪种符合起始约束的实现。
- **证据和失败尝试**：引用观察到的结果。证据不足时标为 hindsight 建议，避免把一组修改的收益归因给其中某一步。
- **详细实现指南**：写到无需看到终点代码就能实现，包括相关 API、数据形状、配置和验证步骤。
- **潜在 bug 和预防**：按条件说明触发方式、症状、修复和检查。例如“若需要字符偏移，使用 fast tokenizer 并先检查 offset mapping”，而非“你的 tokenizer 已经报错”。

## 3. 分步运行和检查产物

### 生成 `pairs.jsonl`

在仓库根目录的 `aira-dojo` 环境中运行。假设 `LOG` 指向本次日志目录，`LOG/dataset` 已有根组产物，原始 journal 可读，模型服务已经在本机监听且客户端凭据已配置。单独运行这个入口不会启动或关闭模型服务：

```bash
PYTHONPATH=src python -m mle_policy.src.data.path_opsd.build_dataset \
  --path-dataset "$LOG/dataset" --output "$LOG/path_opsd_data/pairs.jsonl" \
  --target-rows 425 --beta 1 --seed 0 --concurrency 32 \
  --base-url http://127.0.0.1:8000/v1 --model-id qwen3.8-27b
```

`--target-rows` 是过滤前的行数预算。全流程入口取离线 GRPO 训练行数的一半，向下取整；例如 850 行对应 425 行。`pairs.jsonl` 在整轮生成完成后写出。提前中断时，日志里的已完成计数不代表有可用的 JSONL。每行是一条经验与一个原 prompt 的配对，例如（ID 和内容缩写）：

```json
{"draw_index":7,"path":["e1","e2","e3","e4"],"experience_kind":"cross","span":["e1","e2","e3"],"operator":"draft","node_step":12,"source_sample_id":"s12","source_journal":"/data/run/journal.jsonl","hint_id":"h7-123","sample_id":"row-42","hint_model":"qwen3.8-27b","prompt":[{"role":"user","content":"原始任务输入"}],"hindsight_context":"构建数据集前先检查 tokenizer 是否支持所需偏移。"}
```

`path` 是抽中的整条路径，`span` 是实际使用的 episode ID 序列。`single` 表示一个 episode，`cross` 表示跨 episode。`source_sample_id` 指回起始调用。`pairs.sampling.json` 中 `endpoint_quotas` 和 `endpoint_rows` 分别记录配额与实际条数（未出现即零）；`start_rows` 按实际起点统计，`root_rows` 按路径首个 episode 统计。`distinct_spans` 统计不同区间，`distinct_hints` 只统计生成记录 ID。`paths` 记录每条路径有效抽取次数和贡献行数。

### 过滤 `pairs.jsonl`，得到 `train.jsonl`

在训练容器内执行；`LOG` 和 `MODEL_PATH` 必须是容器可见的路径。`MODEL_PATH` 指向与训练一致的底模 tokenizer：

```bash
cd /workspace/verl
python -m my_recipes.mle_opsd.filter_dataset \
  --input "$LOG/path_opsd_data/pairs.jsonl" \
  --output "$LOG/path_opsd_data/train.jsonl" --model-path "$MODEL_PATH" \
  --max-prompt-length 24566 --teacher-max-prompt-length 24566 \
  --max-response-length 32768 --max-length 57334 \
  --enable-thinking true --reasoning-effort medium
```

[`filter_dataset.py`](../../../../../verl/my_recipes/mle_opsd/filter_dataset.py) 对学生的原 prompt 和教师的带经验 prompt 分别套用训练的 chat template 后数 token。任一 prompt 超过 24,566，或加上预留响应长度 32,768 后超过 57,334，就删除整行；保留的行内容不变。`train.report.json` 记录输入与保留行数、各类超限计数和被删样本的 ID。比如 850 行过滤后余 810 行，训练就以 810 行为输入；全删则报错。**不补抽、不重生成，也不为了对齐 GRPO 行数截取合格数据。**

### 接入训练和归档

[`root_path/pipeline.sh`](../../../../scripts/workflow/grpo_opsd/root_path/pipeline.sh) 读取 `LOG/parquet/train.parquet` 计算半量预算，并调用 [`common.sh`](../../../../scripts/workflow/grpo_opsd/common.sh)：`generate_hindsight()` 启动本机 vLLM、执行一次生成、关闭服务；`train_opsd_and_package()` 执行一次流程级过滤，读取 `train.jsonl` 的实际行数，加载 `OUT/basic/lora_adapter` 启动 OPSD。默认 batch 为 64，例如 425 行全保留对应 6 个完整 batch。训练 recipe 在启动 Ray 前还会按最终 Hydra 配置对输入做长度复核；这一步不调用经验生成。训练完成后导出 `OUT/opsd/lora_adapter` 和部署用压缩包。

完整命令、训练超参和每轮归档约定见[Path 流程简版](../../../skills/cc_s1155173938/path_grpo_opsd.md)。已有 GRPO adapter 时，`START_STAGE=hindsight` 跳过 GRPO，从头生成本次经验；用新目录做独立对照时，将原先的 `dataset/`、`parquet/` 和 `basic/` 作为起点，不复制旧经验产物。

## 4. 历史对照：1214 倒序扫描前的离线抽样核对

使用 `logs/mle_policy/bf16_pipeline/1214/dataset`，β=4、λ=0.25、seed=0、目标 320 行。255 个终点中 125 个合格，单个终点最多 4 行。计划包含 183 条单段和 137 条跨段，共 226 个不同区间。首个 episode 为 `216457d06c4a515ff3e8b9ee2d3c3d67` 的路径合计 16 行，最大路径家族 19 行。这里只统计生成前的计划，未执行模型提炼和长度过滤。

## 5. 历史对照：Chaii 1209 旧版半量样本统计

这次以 β=2、seed=0 从 113 条正权重路径中有放回抽样，不设单路径抽样上限。共抽 64 次，涉及 36 条不同路径；提炼调用完成 685 次，按生成预算导出 425 行。长度过滤后全部保留，包括 312 行 `improve` 和 113 行 `debug`。最终训练集来自其中 44 次抽样、29 条路径。原始统计见 `logs/mle_policy/bf16_pipeline/1209/path_opsd_data/pairs.sampling.json` 和 `train.report.json`。

| 统计对象 | 不同项数 | 最大单项占比 | 前 5 项占比 | 前 10 项占比 |
|---|---:|---:|---:|---:|
| 抽中路径（以 64 次抽样为分母） | 36 | 9.4%（6 次） | 35.9% | 51.6% |
| 贡献训练行的路径（以下以 425 行为分母） | 29 | 10.8%（46 行） | 42.6% | 70.6% |
| 原始样本 ID | 89 | 6.8%（29 行） | 25.2% | 39.8% |
| 经验文本（去首尾空白） | 425 | 0.2%（1 行） | 1.2% | 2.4% |

425 个训练行 ID、经验 ID 和 `(原始样本 ID, 经验文本)` 对均唯一。文本精确不重复不等于经验语义不同，同一个起点仍可被多个区间反复使用。前 10 条路径贡献了 70.6% 的训练行，而按抽中次数排序的前 10 条路径占 51.6% 的抽样；长路径一次可贡献更多区间，末批又只取到行数预算为止，所以两列各自排序，不能拿差值直接归因于抽样权重。没有单条路径占据大多数行，本轮保留无上限设置；评估覆盖时同时看路径和原始样本 ID，而不只看经验文本去重。

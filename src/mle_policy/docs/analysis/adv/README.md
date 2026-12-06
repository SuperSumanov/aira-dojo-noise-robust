# Advantage 分析

## 为什么做这个分析

一个任务连续几轮训练后，评测分数没有明显上涨。先看已有搜索数据：高分方案有多少，组内算出来的正 advantage（鼓励模型重复该尝试的权重）落在哪些方案上，以及用验证分数分配权重时，正式评测分数是否也更高。这些对照用来判断：在这个任务上，GRPO 的组内相对比较能否给出我们想要的训练方向。

这也是一个离线模拟器：固定同一批搜索记录，换一种 advantage 算法，再比较权重落到了哪些方案上。整条路径求和就是第一个对照，比较它和单步 advantage 对高分方案的倾向，无需先跑一轮训练。

## 运行分析

从仓库根目录运行。输入是批次目录（例如 `batches/thinking`），其中每个批次的 `groups.jsonl` 按比较组记录 episode。一次运行同时输出水位、单步 advantage 和路径和的统计，按任务分开，输出到 stdout。

默认同时模拟用目标分数和用验证分数计算 advantage，水位档位是 100%、75%、50%、20%、10%。可以用 `--task` 选任务、`--top-percent 100 75 50 20 10 5` 改分位；用 `--operators draft,improve`、`--reward-clip -3 3`、`--no-norm-adv-by-std` 或 `--unresolved-reward -4` 模拟不同训练配置。这些选项中只有 `--task` 和 `--top-percent` 影响原始水位。

### 旧数据重建

路径统计依赖每个 `groups.jsonl` 成员的 `parent_episode_id`。例如 `draft → debug → improve` 中，`improve` 指向 `draft` 所属的 episode；没有 LLM 调用的初始化根节点用 `null` 表示。链接只在同一个 batch、同一次 run 内使用。

旧批次文件没有 `parent_episode_id`，需要从原始 journal 重新构建每个批次；只重新聚合旧批次补不出父链接。从仓库根目录运行：

1. 用当前代码把原始日志构造成一套新的批次文件。将 `RAW_ROOT` 换成原来用于建数据的日志目录，`OUT_ROOT` 指向新的输出目录。下面是大写 `JOURNAL.jsonl` 的命令；小写 `checkpoint/journal.jsonl` 对应 `build_all_batches.sh`。

   ```bash
   RAW_ROOT=/path/to/raw_journals
   OUT_ROOT=data/mle_policy/dataset/basic/rebuilt
   bash src/mle_policy/scripts/data/build_all_batches_bigjournal.sh "$RAW_ROOT" "$OUT_ROOT"
   ```

2. 核对构建日志和输出批次数，确认预期批次都在 `$OUT_ROOT/batches/thinking/` 下。分析直接读这些批次文件。

本机里现有的 `1115/batches/thinking` 已经重建，可以直接使用。如果从 `1115` 原始日志重做，第二批有五份 journal 末尾各多一条无 LLM 调用的 step 0；先在临时日志副本中删掉这五条尾行，再把副本目录作为 `RAW_ROOT`。

### 批次目录入口

```bash
PYTHONPATH=src/mle_policy python -m src.others.adv_analysis \
  data/mle_policy/dataset/basic/1115/batches/thinking \
  > tmp/adv-1115-paths.json
```

## 报告怎么看

`episode_reward` 是 episode 最终方案在正式评测上的归一化分数（目标）；`episode_metric_reward` 是 agent 自己跑出的验证指标，经同样的 reward 变换得到的分数（proxy）。两个字段都是越大越好。

1. **高分水位**：`top_scores` 的外层字段决定按哪个分数排序，`cutoffs[].scores` 里的字段决定对哪个分数求平均。同名就是本指标水位，异名就是交叉水位。每个任务把所有组的 episode 放在一起，按排名字段降序，取 `ceil(可排名数 × 百分比 / 100)` 条；同分按 `sample_id` 打破平局。原始分数缺失或非有限时，不能用于该字段的排序或均值；交叉求均值不会补选其他 episode。
2. **训练方向**：`positive_directions` 的外层字段决定训练用哪个 reward。先按 operator 筛 episode，再按 `to_grpo.py` 的顺序处理：至少两条、至少一个非空 reward、按配置截断已观测的 reward、缺失值补为截断后组内最小值减 1（或指定固定值）、丢弃存在非有限分数或极差小于 `1e-6` 的组。剩下的组计算 `A = (r - 组内均值) / 组内样本标准差`（分母使用 `n-1` 的方差）；关闭标准差归一化时只减均值。`weighted_training_reward` 是训练实际使用的 reward 对正 advantage 的加权均值。
3. **交叉方向**：`positive_directions.episode_metric_reward.scores.episode_reward.positive_weighted` 用验证 reward 算出的正 advantage 加权**原始目标分数**。将其与同一方向下的 `baseline`（通过组筛选的 episode 的原始目标分数均值）比较，再与用目标 reward 算 advantage 的结果比较。`scores` 两列均使用原始观测值；缺失值只参与训练 reward 的构造，不进入原始值均值。
4. **整条路径**：`positive_directions.<reward 字段>.path_sum` 用同一批参与单步统计的 episode 作为候选终点。沿 `parent_episode_id` 把从根到终点（含自身）的 advantage 带符号求和，再用为正的路径总和加权终点自己的分数。父 episode 没有算出 advantage 时计 0，仍继续往上走。同一个祖先可以为多个终点贡献权重；`positive_episodes_by_depth` 给出正权重终点的路径长度分布，根 episode 算第 1 层。

公式是 `Σ(A × 分数) / ΣA`，跨组汇总时不额外做组等权。`positive_weight_sum` 是全部正权重，`scores` 内的 `weight_sum` 是实际有分数的那部分权重；同时看 `episodes` 和 `used_groups`，避免把覆盖率差异当成分数差异。无可用分数时均值为 `null`。不同方向如接受了不同组，先各自和自己的 baseline 比。

这是 episode 级的离线模拟：回答「已有样本里，正权重落在哪些方案上」。训练会把同一个 episode 的 advantage 复制给多次 LLM 调用，也会用负 advantage；数据切分、长度过滤和 loss 都在这个模拟之外。排查训练曲线时，可先用此报告判断数据水位和 proxy 方向，再核对通过过滤后的实际训练行。

# Advantage 分析

## 为什么做这个分析

一个任务连续几轮训练后，评测分数没有明显上涨。先看已有搜索数据：高分方案有多少，组内算出来的正 advantage（鼓励模型重复该尝试的权重）落在哪些方案上，以及用验证分数分配权重时，正式评测分数是否也更高。这些对照用来判断：在这个任务上，GRPO 的组内相对比较能否给出我们想要的训练方向。

这也是一个离线模拟器：固定同一批搜索记录，换一种 advantage 算法，再比较权重落到了哪些方案上。整条路径求和就是第一个对照，比较它和单步 advantage 对高分方案的倾向，无需先跑一轮训练。

## 选择入口

| 数据 | 入口 | 统计 |
| --- | --- | --- |
| 旧 episode 数据：`basic/<日期>/batches/thinking` | `src.others.adv_analysis.node_episode` | 同父节点 episode 的 GRPO advantage、高分水位、单步和路径统计、交叉分数 |
| 新根路径数据：`path/<日期>` | `src.others.adv_analysis.root_paths` | 读取已导出的 `training.jsonl`，比较路径优势偏向的终点和权重集中度 |

两个命令从仓库根目录运行，报告都写到 stdout。

## 新数据：已导出训练数据的路径统计

根路径训练先把每条边的优势写进 `training.jsonl`，再由 `root_paths` 读取这些优势并沿 `groups.jsonl` 的路径求和。每条 LLM 调用一行，同一 `episode_id` 的多行必须带同一个 advantage；统计时每个 episode 的 advantage 只计一次，包括零值和负值。路径权重是 `max(0, sum A(v))`，共享前缀不重复计数。`mean`、`median` 是每个 episode 导出 advantage 的均值和中位数。

`training.jsonl` 的 advantage 已按样本做过零均值、单位标准差缩放，所以这里计算的是实际训练用的加权分布。未做样本级缩放时，路径和等于终点价值减 1；缩放后直接使用导出的数值，不再还原到原始价值尺度。要比较不同 β，先用 `to_training --beta` 分别导出 `training.jsonl`，再分别运行本命令。

输入目录需同时包含 `groups.jsonl` 和 `training.jsonl`：

```bash
PYTHONPATH=src/mle_policy python -m src.others.adv_analysis.root_paths \
  data/mle_policy/dataset/path/1115
```

报告先沿路径对导出的 episode advantage 带符号求和，再取正部作为终点分数的权重。取正部只用于报告；训练保留每条边的带符号优势。

`top_scores.metric` 和 `top_scores.score` 分别按验证分、正式分降序排列可排名路径，取 Top 100%、75%、50%、20%、10%（向上取整），报告两种分数的等权平均。`paths` 为入选数量，`scored_paths` 为正式分有效数量。调 β 时优先比较 `top_scores.metric` 的 Top 20% 与加权验证分。

报告里的 `training` 是当前导出数据的路径加权结果：`episodes` 为路径涉及的去重 episode 数，`paths` 是总路径数，`positive_paths` 是路径和大于零的数量，`effective_paths` 按正路径权重折算，`metric` 和 `score` 分别是用正路径权重加权的终点验证分和正式分；正式分缺失的路径只从 `score` 的分子和分母排除，没有相应正权重时加权分为 `null`。

### 正权重集中度

**为什么看集中度？** 扫 β 时，加权分上涨可能是许多终点共同贡献的，也可能主要靠少数高权重终点拉起来。`positive_paths` 只数有多少条路径拿到了正权重，分不出这两种情况。`effective_paths` 用来补充这条信息。它借用了重要性采样里常见的有效样本量近似公式（Elvira、Martino 和 Robert，*Rethinking the Effective Sample Size*，arXiv:1809.04129）；把它用在正路径权重上是这里的诊断选择。路径权重不是重要性采样权重，所以这里只用这个公式描述权重集中度。

**怎么计算？** 先把每条路径的正权重除以全报告的正权重总和，得到它在加权验证均值里的份额。份额平方和越大，说明权重越集中；取倒数，是因为恰好有几条路径等权时，倒数就等于几，便于拿等权作参照：

$$
q_i = \frac{w_i}{\sum_j w_j}, \qquad
N_{\mathrm{eff}} = \frac{1}{\sum_i q_i^2} = \frac{(\sum_i w_i)^2}{\sum_i w_i^2}
$$

比如两条路径的权重是 1 和 1，折算值是 2；换成 9 和 1，仍是两条正权重路径，但折算值约为 1.22，说明加权均值主要由第一条拉动。计算跨根组汇总，不额外让每个根组等权，也不排除缺正式分的终点。因此它描述的是加权验证分那一列所用的权重；如果正式分缺失较多，不能直接拿它解释正式分那一列。全无正权重时报告为 0。

**能支持什么判断？** 在固定的一批搜索记录上，如果加权分上涨的同时折算值下降，可以说这次加权结果更依赖少数终点；不能说训练更新更小。把所有权重同时乘 100，折算值完全不变，而且训练读的是每次 LLM 调用上带正负号的边优势，不是这里取正后的路径和。折算值也不是独立样本数：共享前缀的路径仍分别计入，负路径和也不意味着该路径无训练价值。要比较 β 对训练的影响，先在相同数据上对比导出训练行的带符号优势分布，再用相同训练配置做短跑，观察策略漂移和后续搜索成绩。

### 加入样本级 advantage 归一化：Chaii 1209fixedv2

在 `logs/mle_policy/bf16_pipeline/1209fixedv2/dataset` 上按当前流程（默认 `--lambda 0.25`，导出样本的 advantage 做零均值、单位标准差缩放）分别导出 β=0.5、1、2、4 的 `training.jsonl`，再用 `root_paths` 统计。这批数据有 364 条可打分路径，Top 20% 平均验证分水位为 **−6.571**（73/364 条），同一批路径下与 β 无关。

| β | 正权重路径数 (`positive_paths`) | 正权重等权折算路径数 (`effective_paths`) | 加权验证分 | 加权正式分 |
| ---: | ---: | ---: | ---: | ---: |
| 0.5 | 301 / 364 | 189.9 | −8.570 | −6.775 |
| 1 | 292 / 364 | 158.5 | −8.213 | −6.597 |
| 2 | 286 / 364 | 95.4 | −7.465 | −6.218 |
| 4 | 207 / 364 | 34.9 | −6.147 | −5.416 |

β=4 是已扫候选里唯一高于 Top 20% 水位的（−6.147 对 −6.571），但正权重折算只剩 34.9 条路径（约 9.6%）；β=2 的折算路径数为 95.4（约 26.2%），加权验证分 −7.465，低于水位约 0.89。

样本级归一化会平移和缩放边优势：以 β=1、`--lambda 0.25` 为例，归一化前的导出样本均值为 −0.257，零均值化给每条边整体加上 0.257 后再除以标准差，路径越长，路径和上移越多。同一份数据在旧口径的 `sweep.json` 中，`--lambda 0.5`、β=1 为 135 / 364 条正权重路径、62.66 条折算路径、加权验证分 −6.369；样本级归一化后（同为 `--lambda 0.5`、β=1）变为 297 / 364、155.97 和 −8.249。因此新表与旧口径的 `sweep.json` 数值不能按同一尺度直接比较。作为 λ 对照，默认 `--lambda 0.25`、β=1 为 292 / 364、158.46 和 −8.213，和 `--lambda 0.5` 的 β=1 基本一致。

### 三个任务的扫描结果

下面这张表是样本级 advantage 归一化之前的历史扫描：三天共 68 份 journal、9 个根组、704 条可打分路径。每个验证分有限的方案（包括有分数的内部节点）对应一条从根到该方案的路径。集中度按这些路径统计，不按总节点数或导出的 LLM 调用训练行数统计。

各 β 列依次为「加权验证分 / 加权正式分 / 正权重等权折算路径数」。`paths` 是等权参照：如果所有可打分路径都有相同的正权重，`effective_paths` 就等于 `paths`。

| 日期 | 可打分路径数 (`paths`) | β=0.5 | β=1 | β=2 | β=4 |
| --- | ---: | --- | --- | --- | --- |
| 1112 Chaii | 386 | −6.203 / −7.396 / 90.0 | −5.398 / −7.307 / 58.8 | −4.132 / −7.295 / 21.9 | −2.866 / −7.387 / 4.8 |
| 1113 TGS | 96 | −1.342 / −1.481 / 30.8 | −1.234 / −1.330 / 25.6 | −1.072 / −1.135 / 18.1 | −0.940 / −1.036 / 11.6 |
| 1115 Dog | 222 | −0.058 / −0.065 / 121.1 | −0.005 / −0.024 / 101.8 | 0.049 / 0.018 / 80.9 | 0.102 / 0.061 / 58.7 |

以 Dog 的 β=1 为例，折算值占全部可打分路径的约 46%（101.8 / 222）。这表示集中程度相当于约 102 条路径平分权重，并不是说只有 46% 的路径拿到了正权重。实际覆盖率看 `positive_paths / paths`；要看正权重在获得它的路径之间分得有多均匀，可对照 `effective_paths / positive_paths`（有正权重时）。

**怎么用这张表选 β？** 以同一批可打分路径的 Top 20% 平均验证分为水位，再看正权重是否过度集中。各任务的水位、建议值和理由见 [β 调参建议](BETA_CHOICE.md)。原始扫描结果见各日期目录的 `sweep.json`。

## 旧数据：批次 GRPO 分析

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

如果已有带父链接的 `1115/batches/thinking`，可直接使用。如果从 `1115` 原始日志重做，第二批有五份 journal 末尾各多一条无 LLM 调用的 step 0；先在临时日志副本中删掉这五条尾行，再把副本目录作为 `RAW_ROOT`。

### 批次目录入口

```bash
PYTHONPATH=src/mle_policy python -m src.others.adv_analysis.node_episode \
  data/mle_policy/dataset/basic/1115/batches/thinking \
  > tmp/adv-1115-paths.json
```

### 批次报告怎么看

`episode_reward` 是 episode 最终方案在正式评测上的归一化分数（目标）；`episode_metric_reward` 是 agent 自己跑出的验证指标，经同样的 reward 变换得到的分数（proxy）。两个字段都是越大越好。

1. **高分水位**：`top_scores` 的外层字段决定按哪个分数排序，`cutoffs[].scores` 里的字段决定对哪个分数求平均。同名就是本指标水位，异名就是交叉水位。每个任务把所有组的 episode 放在一起，按排名字段降序，取 `ceil(可排名数 × 百分比 / 100)` 条；同分按 `sample_id` 打破平局。原始分数缺失或非有限时，不能用于该字段的排序或均值；交叉求均值不会补选其他 episode。
2. **训练方向**：`positive_directions` 的外层字段决定训练用哪个 reward。先按 operator 筛 episode，再按 `to_grpo.py` 的顺序处理：至少两条、至少一个非空 reward、按配置截断已观测的 reward、缺失值补为截断后组内最小值减 1（或指定固定值）、丢弃存在非有限分数或极差小于 `1e-6` 的组。剩下的组计算 `A = (r - 组内均值) / 组内样本标准差`（分母使用 `n-1` 的方差）；关闭标准差归一化时只减均值。`weighted_training_reward` 是训练实际使用的 reward 对正 advantage 的加权均值。
3. **交叉方向**：`positive_directions.episode_metric_reward.scores.episode_reward.positive_weighted` 用验证 reward 算出的正 advantage 加权**原始目标分数**。将其与同一方向下的 `baseline`（通过组筛选的 episode 的原始目标分数均值）比较，再与用目标 reward 算 advantage 的结果比较。`scores` 两列均使用原始观测值；缺失值只参与训练 reward 的构造，不进入原始值均值。
4. **整条路径**：`positive_directions.<reward 字段>.path_sum` 用同一批参与单步统计的 episode 作为候选终点。沿 `parent_episode_id` 把从根到终点（含自身）的 advantage 带符号求和，再用为正的路径总和加权终点自己的分数。父 episode 没有算出 advantage 时计 0，仍继续往上走。同一个祖先可以为多个终点贡献权重；`positive_episodes_by_depth` 给出正权重终点的路径长度分布，根 episode 算第 1 层。

公式是 `Σ(A × 分数) / ΣA`，跨组汇总时不额外做组等权。`positive_weight_sum` 是全部正权重，`scores` 内的 `weight_sum` 是实际有分数的那部分权重；同时看 `episodes` 和 `used_groups`，避免把覆盖率差异当成分数差异。无可用分数时均值为 `null`。不同方向如接受了不同组，先各自和自己的 baseline 比。

这是 episode 级的离线模拟：回答「已有样本里，正权重落在哪些方案上」。训练会把同一个 episode 的 advantage 复制给多次 LLM 调用，也会用负 advantage；数据切分、长度过滤和 loss 都在这个模拟之外。排查训练曲线时，可先用此报告判断数据水位和 proxy 方向，再核对通过过滤后的实际训练行。

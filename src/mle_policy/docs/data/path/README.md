# 按搜索路径分配训练权重

## 为什么从根路径分配训练权重

我们用 agent 自己跑出的验证分数做训练信号时，Chaii 和 TGS 在几轮训练中还能看到验证指标改善，Dog 的改善很小。旧报告里，Chaii 和 TGS 的正 advantage 加权验证分多能超过 top 75% 的均值、接近 top 50%；Dog 则贴着 top 75%，按整路径算时甚至低于它。这提示 Dog 的更新可能覆盖了太多平庸的解，也提示三者的路径信号都谈不上强。它是诊断线索，不能单靠离线报告把停滞归因于 GRPO。

验证分数描述的是**这个方案跑出来怎样**。例如，一个新思路比当前最好方案再高 1%，和一个普通方案比同组均值高 1%，对应的搜索价值不同。组内相对分数能回答「这个候选比它的对手好多少」，却不能直接回答「从根开始做哪些决策，更容易找到好解」。一次搜索最后交付的是预算内找到的好解；早期的 draft 或 debug 即使当下分数不高，也可能为后续改进铺路。

所以这里把两件事拆开：先用同一起点的终点分数塑造奖励，让好解拿到更大的权重；再沿搜索树回传，把权重分给通向这些解的决策。指数加权是软选择，不需要先定一道高分门槛。它仍只利用日志里实际找到的解，不会凭分数识别新思路，也无法估计尚未探索的分支。根组只按共同起点和环境定义，batch 是采集边界，不是比较边界。

## 奖励和价值

指数加权的出发点是让高分结果比普通结果多拿一些权重。相关背景见 *Learning to Discover at Test Time*（arXiv:2601.16175，§3.2、附录 A.1）和 *Frontis-MA1: Training an AI4AI Model towards Recursive Self-Improvement in Machine Learning Engineering*（arXiv:2607.28568，式 2、附录 B.5）。这里具体用的是下面这条计算链：**终点验证分 → 根组内标准分 → 指数奖励 → 节点价值 → 边优势**。

**终点奖励。** 每个路径终点的 `metric` 是 journal 转换得到的 `episode_metric_reward`，是越大越好的验证 reward，不是竞赛指标原值。对根组内的 N 条路径，用该组的均值与总体标准差把终点验证分 m 变成标准分 z。这就是这里的自适应映射：同一个 m，在不同组里可能得到不同的 z。z 直接进入指数权重；把权重归一化成 p 后乘以 N，才得到回传给树的终点奖励 R。组内分数相同则统一令 z 为零；正式分 `score` 只用于评估。

$$
z_i = \frac{m_i - \bar m}{\sigma_m}, \qquad
R_i = N p_i, \qquad p_i = \frac{\exp(\beta z_i)}{\sum_{j=1}^{N}\exp(\beta z_j)}
$$

**为什么乘 N？** p 的总和为 1，所以本组的等权基准是 1/N。乘 N 等于用这个基准作分母：奖励 R 表示该终点拿到了等权基准的多少倍。直接用 p 作奖励，会让终点奖励和边优势额外带上 1/N 的缩放：例如，两组的标准分分布一样，但一组的终点数是另一组的两倍，给定同一个标准分，直接用 p 时它拿到的奖励只有另一组的一半。乘 N 消除了这层由组大小带来的缩放，但不会让不同组的训练行数或总贡献相同。β 为零时，所有终点等权，奖励都是 1。

当 β 大于零时，分布 p 最大化下面的式子：第一项偏好高分，第二项约束权重不要过于集中。β 越大，对高分的偏好越强。

$$
\sum_i p_i z_i - \frac{1}{\beta}D_{\mathrm{KL}}(p\,\|\,\mathrm{Uniform})
$$

**节点价值和边优势。** 令路径集合 $\mathcal{P}(v)$ 包含所有经过节点 v 的终点路径。节点自身如果有可打分的解，也算一个终点。一条路径贡献一次，所有终点等权平均；有更多可打分后代的子分支会在父节点均值里占更大份量。可打分叶子只有自己的终点奖励。

$$
V(v) = \frac{\sum_{i\in\mathcal{P}(v)} R_i}{|\mathcal{P}(v)|}, \qquad
A(v) = V(v) - V(\mathrm{parent}(v))
$$

**为什么虚拟根的价值是 1？** 虚拟根代表整个根组的共同起点，没有自己的方案分数。它覆盖组内全部 N 条路径，套用同一个取平均的规则，就得到：

$$
V(\mathrm{root}) = \frac{1}{N}\sum_{i=1}^{N}R_i
= \frac{1}{N}\sum_{i=1}^{N}N p_i
= \sum_{i=1}^{N}p_i = 1
$$

所以 1 是归一化推出来的组内基准，不是另设的参数。第一步的边优势就是该节点的价值减去这个全组基准。如果直接用 p 当终点奖励，按同样的平均规则，虚拟根的价值就会是 1/N。

导出时用的是每一步的边优势 A，不是终点奖励 R，也不是整条路径的优势和。共享前缀的调用只导出一次，不按路径数复制训练行。

## 运行

在仓库根目录的 `aira-dojo` 环境中执行。下面用 Dog 的 `1115` 示范；复跑 Chaii 和 TGS 时分别把原始目录和输出目录中的 `1115` 换成 `1112` 和 `1113`，每个日期单独运行。

### 1. 从原始 journal 构建根组

**输入：** 一个或多个包含大写 `JOURNAL.jsonl` 的原始目录，以及一个输出目录。

```bash
PYTHONPATH=src/mle_policy python -m src.data.path.build_groups \
  data/mle_policy/dataset/path/1115 \
  data/augmented_mle_critic/raw_journal/wh/1115
```

**逻辑：** 在每份 journal 内按父链接还原路径；每个有有限验证分数的节点都生成一条路径。可打分的内部节点也是终点；失败节点如果是可打分终点的祖先，仍在路径中。然后按根 prompt 和环境指纹归组，环境包括任务、硬件、时限、子节点数和模型客户端。不把不同 journal 的父子节点连到一起，也不按 batch 切分根组。1115 已知的五条重复空 step 0 尾记录只在解析时略过，原始日志不改。

**输出：** 目录下有三份文件。下面用同一个虚构的 `draft → improve` 树演示格式，ID 和消息内容都已简化。

`groups.jsonl` 每行一个根组；`members` 的每项是一条从根到可打分终点的路径，`episode_ids` 按从根到终点排序。这里 `draft` 自己也有验证分，因此两条路径都保留；`score: null` 不影响入组。

```jsonl
{"group_id":"g1","task":"dog-breed-identification","members":[{"episode_ids":["e1"],"metric":-0.4,"score":null},{"episode_ids":["e1","e2"],"metric":0.2,"score":0.1}]}
```

`samples.jsonl` 每行一条 LLM 调用，用 `episode_id` 和路径关联；即便 `e1` 出现在两条路径里，其 `draft` 调用也只存一次。下面摘出连接数据用的字段；实际行还存有 task、原始 prompt、completion 和来源 journal 等信息。

```jsonl
{"sample_id":"s1","group_id":"g1","episode_id":"e1","parent_episode_id":null,"operator":"draft"}
{"sample_id":"s2","group_id":"g1","episode_id":"e2","parent_episode_id":"e1","operator":"improve"}
```

`manifest.json` 记录构建规模、略过重复尾记录的 journal 路径和 prompt 清洗用的开关。这个小例子假设只读了一份干净的 journal：

```json
{"journals":1,"groups":1,"paths":2,"repaired_journals":[],"normalize_packages":true}
```

真实的 1115 数据有 24 份 journal、3 个根组、222 条路径。

### 2. 导出训练样本

**输入：** 根组目录下的 `groups.jsonl`、`samples.jsonl` 和 `manifest.json`，以及 β。按 [各任务的 β 调参建议](../../analysis/adv/BETA_CHOICE.md) 选值，并用 `--beta` 显式传入。脚本未传 `--beta` 时仍默认用 1；下面用 Dog 的建议值 4 演示。

```bash
PYTHONPATH=src/mle_policy python -m src.data.path.to_training \
  data/mle_policy/dataset/path/1115 --beta 4
```

**逻辑：**

1. `assign_credit` 每次读一个根组。代码在指数里用组内最高分代替均值，相当于给每个指数减去同一个常数，归一化后结果相同，同时避免指数溢出。随后把指数权重除以组内平均权重，得到公式里的终点奖励 R。例子的两个终点标准分是 −1 和 +1；β=1 时，R 分别约为 0.2384 和 1.7616。
2. 遍历每条路径，把该终点的 R 记到路径上的每个 episode，再按 episode 求平均得到 V。例中 `e1` 同时收到自己的奖励和 `e2` 的奖励，所以价值是 1；`e2` 只收到自己的奖励，所以价值约为 1.7616。最后减去父节点的价值，得到 `e1` 的优势 0（父节点是虚拟根）和 `e2` 的优势约 +0.7616。
3. `to_training` 按 `episode_id` 取出 V 和 A，填到每条入选调用的 `reward` 和 `advantage`。同一 episode 有多条入选调用时，它们共享这两个值。只导出 `draft`、`debug`、`improve` 和 `crossover`；这个筛选发生在分配优势之后。`training_messages` 清洗 prompt（整理包列表，去掉提案类调用的搜索记忆，必要时补齐 system/user 结构），completion 原样保留。边优势保留正负号，零值也不会被导出器过滤。

**输出：** 默认写 `training.jsonl`，可用 `--output` 改路径；命令打印写入的行数。例中 `s2` 的训练行如下（数值四舍五入）：

```jsonl
{"sample_id":"s2","episode_id":"e2","group_id":"g1","batch":"","split":"train","task":"dog-breed-identification","operator":"improve","prompt":[{"role":"system","content":"改进现有方案。"},{"role":"user","content":"这是 draft 和执行反馈。"}],"completion":"改进后的方案…","reward":1.7616,"advantage":0.7616}
```

真实的 1115 数据导出 524 行。路径流程直接从根组导出，不经过旧流程的 `aggregate_groups` 或 `split`；所有行都标为 `train`，如需训练内验证，另行提供验证集。

### 接入训练

把 `training.jsonl` 作为 `build_grpo_parquet.py` 的 `--input`。Parquet 转换、启动命令和指标解释见 [离线 GRPO 训练](../../train/GRPO_OFFLINE_TRAINING.md#parquet-转换)。训练读取预先算好的 `advantage`；路径数据的 `reward` 字段用于记录节点价值，含义和旧 episode 数据的 `reward` 不同。

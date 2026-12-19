# 动态 KL：控制策略相对底模的漂移

> **失败的尝试，仅存档供参考。** 控制平均 KL 的模型在完全健康的 KL 值出现了阻止超长和循环输出的行为。本文记录实验时的实现与参数。

## 1. 控制目标

目标是让**策略相对固定底模的漂移统计量的滑动平均**靠近 `dynamic_kl.target`。它控制的是漂移的**水平**，不是让漂移以固定速度增长，也不是限制当前策略和上一步策略的距离。滑动平均和限幅是为了让反馈少追逐单批噪声。训练仍由原有的优势驱动；这里调节的是模型偏离底模时，拉回它的力道。

| 阶段 | 测量什么 | 漂移超过目标时调什么 |
| --- | --- | --- |
| 离线 GRPO | 在记录的回答上比较当前 actor 和底模 | 增大 actor loss 里参考 KL 的系数 |
| OPSD（用带经验的教师做自蒸馏） | 在学生本轮生成的回答上，比较无经验输入下的学生和底模 | 提高带经验底模在教师打分中的份额 |

两处都从配置读取 `target`，默认都是 `0.05`，但采样来源和截断方式不同，两个数不能视为同一个约束。控制器只在每批更新前测量一次，再把系数交给该批更新；没有试走、拒绝更新或回滚。训练太短、系数到界、或优势信号与底模拉力不平衡时，漂移可以持续偏离目标。

## 2. 测量与控制算法

### 每批测量哪些 token

在同一 prompt 和同一个已出现的回答前缀下，取**实际回答 token**的概率。记当前策略的 log 概率为 $\ell_\pi$、底模的为 $\ell_0$。`sampled_reverse_kl` 用 `response_mask` 选出有效回答 token，排除 prompt 和 padding，再在全批按 token 等权取均值。较长的回答贡献更多 token。每个 token 的 k3 统计量为：

$$
d = \ell_0 - \ell_\pi, \qquad k_3(d) = \exp(d) - 1 - d
$$

若 token 确实按当前策略抽样、两边分布有共同的完整支持且不截断，对该统计量取期望对应从当前策略到参考模型的 KL（当前策略在前）。离线 GRPO 的回答来自已有搜索记录，所以实际算的是**记录 token 上的漂移诊断**，并不是当前策略分布的 KL。离线反馈先把 $d$ 截到 $[-20,20]$，再把每个 token 的 k3 上限截到 10；同时记录未截断版本，便于发现长尾。OPSD 使用当前学生生成的回答，控制器使用未截断 k3；少数底模概率远高于学生概率的 token 就可能拉高该批读数。

### 系数怎么更新

设第 $t$ 批的测量是 $m_t$，EMA（指数滑动平均）是 $s_t$。第一次直接令 $s_1=m_1$，之后每批执行：

$$
s_t = s_{t-1} + \alpha(m_t - s_{t-1}), \qquad
e_t = \operatorname{clip}\!\left(\frac{s_t}{\mathrm{target}} - 1, -1, 1\right)
$$

$$
c_t = \operatorname{clip}\!\left(c_{t-1}\exp(g e_t), c_{\min}, c_{\max}\right)
$$

`smoothing` 是 $\alpha$，`gain` 是 $g$。代码在 log 系数上加 $g e_t$、限幅后再取指数；等价于上式。目标处不改系数；高于目标就增大拉力，低于目标就减小。默认 `gain=0.075` 时，单批最多乘约 1.078 或最少乘约 0.928，碰到边界时实际变化更小。例如目标 0.05、EMA 0.075，误差为 0.5，本批系数乘约 1.038。这里是按训练 batch 调节一次，不按 token、microbatch 或 PPO 内部更新次数调节。

代码：[共享 `DriftController.observe` 和 `sampled_reverse_kl`](../../../../verl/my_recipes/mle_policy_dynamic_kl/controller.py)。控制器和 EMA 在 `fit()` 开始时从配置重新建立，当前不会从 checkpoint 恢复这两个状态。

## 3. 离线 GRPO：系数如何进入 loss

这里有两份比较基准。**训练开始时的 actor**（带起始 LoRA）给每条记录回答打分并缓存，作为 PPO ratio 的固定分母。**参考底模**（LoRA 禁用）用于漂移反馈和参考 KL loss。控制器测量的另一端是每批更新前的**当前 actor**，既不是冻结的起始 actor，也不是上一批的参考模型。

1. [离线 trainer](../../../../verl/my_recipes/mle_policy/src/trainer/ppo/offline_ray_trainer.py) 从 Parquet 读取预先算好的 advantage，装入缓存的 `old_log_probs`，计算 `ref_log_prob`，再在 `_update_actor` 前调用 `actor_update_metrics`。
2. [`DynamicOfflineTrainer.actor_update_metrics`](../../../../verl/my_recipes/mle_policy_dynamic_kl/main.py) 额外跑一次当前 actor 的前向，使用返回的 token 分数和 `ref_log_prob` 算截断 k3。前向接口也把返回字段命名为 `old_log_probs`，但这里是新算的当前分数；它没有覆盖 batch 中缓存的 PPO 分母。更新后的系数写进 `batch.meta_info["batch_kl_coef"]`。
3. [Actor loss](../../../../verl/verl/workers/utils/losses.py) 读取该批的 `batch_kl_coef`，按 actor 配置的归约方式计算参考 KL loss，加到策略 loss 上。动态 recipe 默认用 `low_var_kl`，和反馈用相同的 token 截断；loss 的前向发生在实际 actor 更新中，因此 `actor/kl_loss` 不必等于控制用的 `dynamic_kl/drift`。数据 reward、advantage 和 PPO ratio 的分母均不随控制器变化。

### 为什么额外跑一次当前 actor 的前向？

KL 惩罚本身不需要额外前向：训练前向已经计算了当前 actor 的 token log 概率，底模的 `ref_log_prob` 也已经在 batch 里。额外前向服务的是反馈时序：**先用同一个更新前的 actor 对整批打分，汇总漂移，再用一个统一的系数更新这批。** 这样控制器留在 trainer，actor worker 只接收一个标量；代价是每个训练 batch 多一次 actor 打分，不需要为这次打分保留反传图。

训练目前按 microbatch 做前向和反传。如果复用训练前向、同时要求新系数在本批生效，前面的 microbatch 在反传前还不知道整批漂移。等所有 GPU 上的 microbatch 都算完再反传，就得保留更多计算图或重算。另一种取舍是本批先用已有系数，从训练前向按有效回答 token 汇总截断 k3 的和与计数，等整批结束再更新控制器，给**下一批**生效。这样可以省掉额外前向，但反馈晚一批；如果批内有多次参数更新，测到的也不再是同一个更新前快照。当前保留额外前向，换取清楚的测量时点和本批生效的统一系数。

## 4. OPSD：控制的是教师权重

学生在**无经验**的原始输入上生成回答。随后同一批回答被打四套分：无经验输入上的当前学生和底模、加入 hindsight 经验后的当前 actor 和底模。前两套用于测量学生相对底模的漂移，后两套用于构造教师分数。记带经验底模的份额为 $c_t$，带经验 actor 的份额为 $\lambda_t=1-c_t$。教师在每个回答 token 的分数是：

$$
\ell_{\mathrm{teacher}} = c_t\,\ell_{0,\mathrm{hint}} + (1-c_t)\,\ell_{\pi,\mathrm{hint}}
$$

这是 log 分数的插值，不是两个概率分布的算术混合，也没有重新做归一化。训练使用教师分数减去无经验学生 log 概率，作为停止梯度的 token advantage。漂移高 → $c_t$ 上升 → `teacher_mix_coef` 下降 → 带经验底模在教师里占得更多。`TEACHER_MIX_COEF` 指定的是初始**当前 actor**份额，不是初始底模份额。

代码：[动态 OPSD `teacher_mix`](../../../../verl/my_recipes/mle_opsd_dynamic_kl/main.py) 更新 $c_t$；[OPSD trainer](../../../../verl/my_recipes/mle_opsd/trainer.py) 在构造 `teacher_scores` 和 `advantages` 前调用它。两卡脚本保持 `use_kl_loss=true` 以启用学生输入上的参考打分，但默认 `KL_LOSS_COEF=0`，所以额外参考 loss 不参与更新。手动将它调成非零会引入第二条固定 KL 惩罚，控制器仍只调教师。

## 5. 如何启动和调参

### 直接跑两卡训练脚本

按[离线 GRPO 操作说明](../GRPO_OFFLINE_TRAINING.md#3-怎么跑)进入训练容器，在 `src/verl` 下执行。示例中的路径需替换成容器可见的实际路径。离线阶段输入已经转换好的 Parquet 和起始 adapter；如果只有 `train.parquet`，像下面这样禁用验证，并给脚本的文件检查提供现有文件。有独立验证集时改为实际 `VAL_FILE` 并设置验证频率。

```bash
DYNAMIC_KL_TARGET=0.05 \
MODEL_PATH=/path/to/base LORA_ADAPTER_PATH=/path/to/start/lora_adapter \
VERL_DATA_DIR=/path/to/parquet VAL_FILE=/path/to/parquet/train.parquet TEST_FREQ=-1 \
KL_LOSS_COEF=0.01 \
bash my_scripts/train/mle_policy_dk/2xh200/run_qwen3_8_27b_grpo_thinking_fsdp_lora.sh
```

OPSD 输入是过滤好的 hindsight JSONL，示例用上一阶段导出的 adapter 初始化。经验生成及过滤见 [OPSD 数据与训练](../opsd/opsd.md)。在训练容器里的 `src/verl` 下执行：

```bash
DYNAMIC_KL_TARGET=0.05 \
MODEL_PATH=/path/to/base LORA_ADAPTER_PATH=/path/to/basic/lora_adapter \
TRAIN_FILE=/path/to/filtered/train.jsonl TEACHER_MIX_COEF=0.95 KL_LOSS_COEF=0 \
bash my_scripts/train/mle_policy_dk/2xh200/run_qwen3_8_27b_opsd_fsdp_lora.sh
```

`MODEL_PATH` 指向原始底模；继续训练换 `LORA_ADAPTER_PATH`，不要把已合并的上一轮权重当原始参考。两条脚本固定使用动态 recipe。通过 `DYNAMIC_KL_TARGET`、`DYNAMIC_KL_GAIN` 和 `DYNAMIC_KL_SMOOTHING` 配置控制器，上下界可用尾部 Hydra 参数覆盖。原两卡脚本仍使用固定系数。整流程入口见[根路径与动态 KL 流程](../../skills/cc_s1155173938/path_grpo_opsd.md)，用 `GRPO_KL_TARGET` 和 `OPSD_KL_TARGET` 分别设目标。

### 只设 target 就够吗？

第一轮可以沿用初始系数、增益、平滑和上下界，只改 target 做对照；target 只是反馈参考点，不保证短跑能到达。配置对应[离线 YAML](../../../../verl/my_recipes/mle_policy_dynamic_kl/config/offline_dynamic_kl.yaml)和 [OPSD YAML](../../../../verl/my_recipes/mle_opsd_dynamic_kl/config/opsd_dynamic_kl.yaml)：

| 参数 | 离线 GRPO | OPSD | 什么时候看它 |
| --- | ---: | ---: | --- |
| `dynamic_kl.target` | 0.05 | 0.05 | 按各阶段的漂移口径分别选；降低目标会倾向加强底模约束 |
| 初始系数 | `KL_LOSS_COEF=0.01` | `TEACHER_MIX_COEF=0.95`，底模初始份额 0.05，对齐grpo kl reg参数，防止回拉 | 批数很少时优先看初始值是否有足够调节空间 |
| `dynamic_kl.minimum` / `maximum` | 0.0001 / 1.0 | 0.05 / 1.0 | 限制的是底模拉力；OPSD 换算后 actor 份额范围是 0 到 0.95 |
| `dynamic_kl.gain` | 0.075 | 0.075 | EMA 长期偏离、系数没到界且变化太慢，才考虑提高；方向反复翻转时先考虑减小 |
| `dynamic_kl.smoothing` | 0.4 | 0.4 | 越大越跟随最近一批；越小越平滑，也越滞后 |

初始系数必须为正、位于上下界内；目标和增益必须为正，平滑系数在 $(0,1]$。OPSD 的上下界应保持在底模份额的有效区间，尤其不要把 `maximum` 设到 1 以上。先固定数据、起始 adapter、学习率和 batch 配置，保留固定系数对照，再一次改一个因素。

### 跨轮逐步放宽目标

第一轮可以用 `0.05`。从第二轮开始，先按 `0.05 → 0.08 → 0.11 → 0.15 → 0.19 → 0.23 → 0.27 → 0.30` 作为候选阶梯，每轮最多升一档，到 `0.30` 后先保持。这里的轮是一轮收集数据、更新 adapter、再做搜索，不是 optimizer step；该轮内目标固定，脚本不会自动升档。目标升高会让相同漂移下的拉回力度变弱。

GRPO 和 OPSD 分开决定是否升档：只在同口径漂移下，权重没有持续贴边、同预算搜索没有退步时考虑下一档；OPSD 还要看之前修好的 bug 是否重现。短轮还看不清或搜索退步时先停在上一档。OPSD 起始当前 actor 份额从 0.01 提到 0.2，用来减轻带经验底模对已学行为的回拉；这和提高漂移目标是不同的杠杆，建议先跑第一档再决定是否同时放宽。`0.30` 是待验证的停止点，不是两阶段都必须达到的值。

## 6. 指标怎么看

| 指标 | 含义 | 怎么用 |
| --- | --- | --- |
| `dynamic_kl/drift` | 更新前，当前 actor 在记录回答 token 上相对底模的截断 k3 均值 | 本批原始反馈；随 batch 内容波动 |
| `dynamic_kl/unclipped_drift` | 同批同 token 的未截断 k3 均值 | 观察长尾；极大值可能由很少的 token 贡献，不驱动控制器 |
| `dynamic_kl/ema` | 截断漂移的 EMA，含本批 | 这是直接和 GRPO target 比的量 |
| `dynamic_kl/coefficient` | 用本批 EMA 更新后，准备交给 actor 的 KL 系数 | 和 `actor/kl_coef` 核对传参；看是否到界 |
| `actor/kl_coef` / `actor/kl_loss` | actor 实际使用的系数 / 未乘该系数的参考 KL loss | 系数应和控制器同批一致；loss 受实际前向与归约方式影响 |
| `opsd/controller_kl` | 更新前，本轮学生回答在无经验输入上的未截断 k3 均值 | OPSD 当前批的反馈；先看是否由离群批驱动 |
| `opsd/controller_kl_ema` | OPSD 反馈的 EMA，含本批 | 直接和 OPSD target 比 |
| `opsd/teacher_mix_coef` | 本批教师的带经验当前 actor 份额 | EMA 偏高时它应下降或到界；底模份额是 1 减该值 |
| `opsd/sampled_base_kl` / `opsd/base_log_ratio_rms` | 无经验下学生减底模的 token log 概率差的均值 / 均方根 | 另一个观察角度；均值可能因采样噪声为负；两者都不直接驱动控制器 |
| `opsd/sampled_teacher_score_gap` / `opsd/log_ratio_rms` | 学生 log 概率减教师 log 分数的均值 / 此差的均方根 | 观察蒸馏信号，教师分数未经归一化；不要拿它们对照漂移 target |
| `opsd/rollout_log_ratio_mean` / `opsd/rollout_log_ratio_rms` | 若有 rollout log 概率，报告学生重打分减 rollout 打分的均值 / 均方根 | 排查生成侧与训练侧打分是否一致，与底模反馈分开看 |

### 初试结果与建议：Chaii 1112 的 7 步离线检查

这轮从 KL 系数 0.01 开始，目标为 0.05，`smoothing=0.2`、`gain=0.05`。表里的系数是根据**本批更新前**的漂移算出来的，并在**本批** actor 更新中生效；7 步的 `actor/kl_coef` 都和控制器输出一致（浮点误差内）。

| 步 | 本批截断漂移 | 漂移 EMA | 本批实际 KL 系数 |
| ---: | ---: | ---: | ---: |
| 1 | 0.01965 | 0.01965 | 0.009701 |
| 2 | 0.17180 | 0.05008 | 0.009702 |
| 3 | 0.08288 | 0.05664 | 0.009766 |
| 4 | 0.13484 | 0.07228 | 0.009987 |
| 5 | 0.11089 | 0.08000 | 0.010291 |
| 6 | 0.08539 | 0.08108 | 0.010616 |
| 7 | 0.10171 | 0.08520 | 0.010996 |

**先看 EMA 滞后。** 第 1 步用首批漂移初始化 EMA，因此低于目标、系数先降。第 2 步的漂移虽然达到 0.17180，但 EMA 只给新批 20% 的权重，算出来是 0.05008，刚过目标，所以系数几乎不动。每多看一批，已有观测对 EMA 的权重就乘 0.8；第 7 步仍有约 26% 的 EMA 来自首批（$0.8^6$）。未截断 k3 有约 $10^{23}$ 的读数，但不进入反馈。

**再看系数来不来得及调。** EMA 从第 2 步起一直高于目标，系数也从第 2 步起一直增大，但跑完只比初始值高约 10%。这是 EMA 滞后和增益限速共同作用的结果。即便 7 步的正误差都达到限幅上限，系数也最多从 0.01 增到约 0.01419（乘 $\exp(7\times0.05)$）；单靠降低目标值也突破不了这个单步限速。最后一步用的是全程最高的系数，但日志里的最后一个漂移值是在**这一步更新前**测的，尚未观察到该次更新的效果。

**初试结论。** 这轮验证了反馈方向和系数传递，但 7 步的更新粒度太粗：EMA 明显偏高时，系数才开始逐步加上来，训练结束前也没看到它把 EMA 拉回目标。不同 step 用的是不同批次的历史回答，光看这条曲线还不能区分批次差异、策略漂移和 KL 惩罚各自的影响。

**下一轮用较小的 batch 和学习率。** 专用脚本默认 `TRAIN_BATCH_SIZE=64`、PPO mini-batch 随训练 batch、`LR=1.4e-5`。跑同一遍数据，外层 batch 减半能给控制器约两倍的反馈机会；只降 `MICRO_BATCH_SIZE_PER_GPU` 不会增加反馈次数。降低学习率是为了让策略每步走小一点，给系数调整留出时间；`1.4e-5` 是试跑起点，不代表整轮更新幅度等价。小 batch 的单批漂移也可能更噪：新默认把 `smoothing` 从 0.2 提到 0.4，让 EMA 更快跟进；`gain` 从 0.05 小幅加到 0.075，先观察是否出现系数反复翻向。

**怎么验证。** 在新的 batch size 和学习率下，用相同的起始 adapter、数据顺序和训练预算，比较固定 KL 系数 0.01 与初始系数同为 0.01 的动态 KL。按相同的数据进度保存 checkpoint，在同一份留出轨迹上重打分，再比较后续搜索成绩。这样才能区分降低学习率本身的作用，和多出来的反馈机会是否真让动态 KL 压住了漂移。

**排查顺序。** 先确认 recipe、初始值和每批实际生效的系数；再看 EMA 相对目标的位置和系数是否贴边。系数长时间在上界而 EMA 偏高，说明控制器在当前设置下已经用尽可用拉力；先核对底模、样本长度和漂移读数，再比较固定系数对照。单批尖峰优先看截断前后差别、回答长度和 OPSD 的 `truncated_fraction`；短跑未达标时先看方向，别急着调增益。最后比较相同预算下的搜索表现；OPSD 还要检查之前修好的 bug 是否重现，避免把贴近底模当作知识没有回退。

# OPSD：实现逻辑、工程经验、指标与调参

> **历史对照，仅供存档。** `mle_policy.src.data.old_opsd.build_dataset` 偏离了按完整 episode 提炼经验的原意，请勿在评估或训练流程中使用。
> 旧实验从每个失败节点分别总结到跑通为止的调试经验；improve 也把同一个 donor 分别配给从目标 episode 各节点开始的轨迹。同一次修复因此可能出现在多条训练样本中。

本文解释训练在做什么、为何这样选择、哪些指标能回答什么问题；

## 1. 逻辑与设计动机

### 1.1 一轮训练包含什么

```text
上轮 OPSD adapter + 新一轮搜索 journal
    → 离线 GRPO → basic adapter
    → 从 journal 提取 hindsight 经验
    → 从 basic adapter 开始 OPSD → 本轮 OPSD adapter
    → 用于下一轮搜索
```

GRPO 利用已经执行过的方案及其得分，OPSD 利用事后修复和改进中总结的经验。两阶段学习同一轮搜索的不同信息。这里的“离线 GRPO”使用记录中的回答；OPSD 则在每个训练步重新生成当前学生的回答，因此其回答是 on-policy 的。经验对应的原始任务上下文仍来自过去的搜索。

原始底模始终固定。加载 adapter 是继续训练已有 LoRA；关闭 LoRA 得到的 reference 仍然是原始底模，并非本轮 GRPO 前或 OPSD 前的策略。

### 1.2 从搜索树构造经验

[build_dataset.py](../../../../../src/verl/my_recipes/mle_opsd/build_dataset.py) 选择两类证据：最终修好的 debug 链，以及最终指标严格优于父方案的 improve 链。对目标链不同起点构造后缀，所以一次修复可能生成多条相关训练样本。

每条样本保留原始 prompt、经验、journal 来源、target/donor steps 和经验提炼记录。这样既能将经验放回作出原决策之前，也能追回“这条建议依据了哪次修改”。样本 ID 区分来源，但 ID 唯一不代表经验独立；同一修复链的多个后缀会重复强调相近内容。

流水线使用原始底模提炼经验，目的是保持提炼器稳定，并利用它阅读执行反馈的能力。结构校验保证输出可解析、hint 非空；建议本身是否正确、能否解释指标提升，还需要代码和执行证据。一次 improve 同时修改多处时，得分提高只支持整次修改有效。

[dataset.py](../../../../../src/verl/my_recipes/mle_opsd/dataset.py) 用同一 chat template 构造两份输入：学生看到原始上下文 x，教师看到插入 `<experience>` 的上下文 x+h。经验放在最后一个 user 消息的回答格式要求之前。教师可使用经验，学生训练和服务时都使用原始输入。

### 1.3 新采样、依次评分、一次更新

[trainer.py](../../../../../src/verl/my_recipes/mle_opsd/trainer.py) 每步执行：

1. 用当前学生参数和原始输入生成回答 y，包括思考、最终答案和结束 token。
2. 让 vLLM sleep，依次计算原输入下学生概率、带经验输入下当前 actor 概率、带经验输入下关闭 LoRA 的底模概率。启用 reference 路径时，还计算原输入下底模概率。
3. 根据逐 token 分数差构造固定的 advantage，用原输入重新前向、反向，完成一次 optimizer update。
4. 同步新权重，再生成下一批回答。

教师沿着学生已经采样的同一个回答和前缀评分；它没有额外生成一份标准答案。回答直接复用 token IDs 和有效位置掩码，避免文字解码、重新分词造成错位。teacher prompt 变长后，response 的 token 和顺序保持一致。

教师计算无梯度，复用同一 actor worker；底模评分通过关闭 LoRA 完成。这样节省额外教师模型的显存，但每步仍需要多遍评分。经验提炼、训练中的教师评分、额外 KL reference 是三个不同角色。

### 1.4 教师混合系数决定了什么

对回答位置 t，令 s_t 为原输入下当前学生 log probability，b_t^h 为带经验时底模的 log probability，a_t^h 为带经验时当前 actor 的 log probability。实现为：

```text
q_t = (1 - alpha) * b_t^h + alpha * a_t^h
A_t = stop_gradient(q_t - s_t)
L_pg = -有效回答 token 上 mean(A_t * log p_theta(token_t | x, y_<t))
```

`alpha = opsd.teacher_mix_coef`。0 使用带经验底模；1 使用带经验当前 actor。主流水线使用 0.01，即教师 log 分数的 99% 来自底模、1% 来自当前 actor。这个选择用底模约束教师漂移，也会持续拉回学生已学会但当前经验没有覆盖的行为。

这里混合的是 log probability，等价于对两个概率分布做几何混合后省略归一化项，并非概率的算术平均。归一化项在固定前缀下与当前 token 无关；理想 on-policy、逐前缀期望梯度中可作为 baseline 消去。有限采样、随机长度与按 token 数归一化下的训练过程和方差仍需实测。`q_t` 应称为教师分数，不能直接当作归一化 log probability。

选择 sampled token 分数，是为了保留 fused kernel：训练只需要被采样 token 的 log probability，无需显式保存整个词表的分布。代价是只在学生走过的前缀和采样 token 上获得信号。

### 1.5 为什么用 gpg，以及稳定性从哪里来

这里调用 verl 的 `gpg` policy loss，实际计算 `-log_prob * advantages`。它直接使用上述 token-local 差值，没有 PPO ratio clipping，也没有对这些差值做 GRPO 组内标准化。配置中的 `adv_estimator=grpo` 不会覆盖 trainer 手工写入的 advantage。

动机是避免沿用离线教师回答时，教师选择的早期分支在学生下概率很低、又受到 PPO clip 限制的问题。新回答由当前学生生成，评分也在更新前完成。每个新 rollout batch 只对应一个 minibatch、一个 PPO epoch；同一批回答多次更新会偏离这项设计。

稳定性主要依靠学习率、单次更新量、教师中的底模占比，以及可选的额外底模 KL。`KL_LOSS_COEF=0` 只关闭额外 KL 惩罚；alpha 很小时，教师目标本身仍有很强的底模锚定。具体分解见反思文档。

默认 loss 聚合为 `token-mean`，长回答拥有更多损失项。关于一个 API 选择的信号，可能只落在几万个 token 中的少数位置；同时，大量风格和普通续写也在被蒸馏。

## 2. 踩坑

### 2.1 Dynamic batch 与 remove padding：必须保留样本边界

本地 Qwen3.8-27B 实际加载 `Qwen3_5ForConditionalGeneration`，混合普通注意力与带递推状态的线性注意力。早期 remove-padding 打包路径将多条样本拼成一条 token 流，重置了 position IDs，却没有将样本边界正确传给线性注意力。后一个样本因此继承前一个样本的状态。

原始输入、带经验输入长度不同，打包组合也可能不同，概率差里混入了邻居样本的影响。定位时，真实线性注意力层复现了跨样本影响；同一批回答的生成引擎/训练引擎 log probability RMS 差异，从打包时约 0.263 降至单样本前向约 0.029。发生污染的早期模型效果应单独归档。

需要分开理解两个开关：`use_dynamic_bsz` 决定如何按 token 预算组织 microbatch；`use_remove_padding` 决定模型是否接收拼接后的有效 token 流。当前可靠配置是 actor 更新、actor 打分、reference 打分全部关闭 dynamic batch，同时 `use_remove_padding=False`。后来的 microbatch=2 使用独立 batch 维度和 padding，可以处理两条样本；早期的 microbatch=1 是定位与绕开状态污染的手段。

以后恢复打包时，应验证“同一样本单独运行、换邻居、换排列后概率保持一致”，并检查普通注意力、线性注意力、卷积状态的边界。只有位置编号正确还不够。

关闭 remove padding 后还修复了 FSDP 的 padded fused 输出适配：Triton 的展平结果先恢复 batch/sequence 维度，再按真实长度构造完整序列 nested tensor，由下游统一取 response。该问题涉及概率和标签对齐，相关 CPU 回归文件见 `src/verl/tests/workers/test_fsdp_padded_fused_outputs_on_cpu.py`。

### 2.2 LoRA 显存：每条能跑，累积一整批仍可能 OOM

早期双 H200 在 student 训练前向的 MLP/LoRA 运算 OOM；完整词表 logits 已被 fused kernel 处理。实际问题之一是共享 FSDP engine 在每次 backward 后，把仍连接计算图的 `model_output` 放进列表，留到整个 minibatch 结束。

LoRA 初始化调用 `enable_input_require_grads()`，冻结 embedding 的输出会成为需要梯度的叶子张量。反向会释放普通 saved tensors，但保留输出计算图仍可能引用该 embedding 及其 `.grad`，使显存随梯度累积的 microbatch 数上升。它通常在 minibatch 内增长，引用释放后可回收。

修复位于 [transformer_impl.py](../../../../../src/verl/verl/workers/engine/fsdp/transformer_impl.py)：在 backward 完成后，将用于汇总的 `model_output` 逐项 detach。数据共享原存储，参数梯度已计算完成。当前训练 worker 随后会丢弃这份 model output；推理路径保持原行为。该问题来自共享 engine，适用范围取决于模型、kernel 和输出保留方式，GRPO 也可能经过同一路径。

量级上，hidden size 5120、bf16 时，一条 32K 序列的 embedding 和同 dtype 梯度约占 0.625 GiB；每卡累积 64 条可达约 40 GiB。这解释了为什么单条长序列测试通过，batch128 仍会失败。排查显存时，分别记录 microbatch 前向峰值、backward 后 allocated、整批更新峰值。第一条就失败与逐条爬升需要不同处理；reserved 和 allocated 也应分开看。


## 3. 效果与指标解读

令有效回答 token 的均值为 E，A=q-s。

| 指标 | 实际计算／含义 | 建议用途 |
| --- | --- | --- |
| `sampled_teacher_score_gap` | E[s-q]，即-E[A] | 看教师分数差；混合教师省略归一化，不能当严格KL或知识正确率 |
| `log_ratio_rms` | sqrt(E[(q-s)^2]) | 看信号幅度；结合关键决策位置检查方向 |
| `sampled_base_kl` | 原输入下 E[log p_actor-log p_base] | 当前采样前缀上的底模偏移估计；有限样本可为负 |
| `base_log_ratio_rms` | 上述逐token差值的RMS | 监测底模偏移，需固定探针分布作跨轮比较 |
| `rollout_log_ratio_mean/rms` | 训练引擎重算概率与vLLM记录概率之差 | 检查template、token对齐、权重同步和引擎差异 |
| `response_tokens` | 每条有效response长度的平均 | 观察生成成本和长度漂移，补充P90与最大值 |
| `truncated_fraction` | mask有效长度等于response张量宽度的样本比例 | 固定宽度达到预算的近似指标；结合stop reason与实际上下文核对 |
| `actor/pg_loss`、`grad_norm` | 固定advantage上的代理损失与更新梯度 | 检查数值、异常更新；loss接近0也可能来自信号变弱或正负抵消 |
| `actor/kl_loss` | 实现计算的reference差异项 | 同时查看乘数；指标存在且非零，不代表KL惩罚已启用 |

这些 OPSD 分数在本步更新前、当前新采样上计算，不是更新后的固定验证结果。跨步 prompt 和回答在变，曲线下降可能只是样本组成改变。

CHAIi 1127 的首末步，teacher gap 为0.01613→0.01362，RMS为0.2144→0.1947，base KL估计为0.00716→0.00575，rollout RMS约0.028保持稳定。这说明评分差距缩小、引擎差异相对稳定；它也与底模回拉相容，无法单靠这些数值判断经验吸收。

Dog 1125 从首步平均9324 tokens、截断0.78%，变为末步平均15257 tokens、截断26.56%，同期指标全部有限。数值稳定与行为稳定必须分别检查。

## 4. 调参指南

### 4.1 先固定工程条件和实际训练量

这两周双H200主配置可作可复现起点：全局batch128、microbatch2、单epoch、LR2e-5、LoRA rank128/alpha256、教师alpha0.01、额外KL系数0；FSDP2 bf16，policy/参数/优化器offload开启，activation offload通常关闭；所有评分与训练dynamic batch关闭，remove padding关闭，Liger与Triton fused开启。

常用长度预算为学生/教师prompt24566、response32768、总长57334。若需要换长度或硬件，分别检查真实最长序列和完整minibatch。当前dynamic batch关闭时，`ppo_max_token_len_per_gpu` 不参与microbatch划分，也不把一条长序列切开。

先固定unique prompt、完成更新数、实际采样回答数与token数，再比较参数。batch128、只完成几步的任务尤其容易受尾批和allocation截止影响。重复prompt用于补足更新时，同时报告unique数及重复次数。

### 4.2 先查教师方向，再增加学习强度

| 调节项 | 控制什么 | 下一轮可做的单变量比较 |
| --- | --- | --- |
| `TEACHER_MIX_COEF` | 当前actor在带经验教师中的比例 | 固定basic与探针，比较0.01、0.1、1；先看关键token的方向和旧bug回拉 |
| `KL_LOSS_COEF` | 原输入下的额外底模约束 | 固定alpha和LR再改变；记录reference到底是哪份策略 |
| `LR` | 每步参数更新幅度 | 固定教师后比较较小LR与2e-5；观察固定探针变化、完成率与长度 |
| 全局batch | 每次更新样本数、方差和可执行步数 | 对齐实际样本/token或计算预算，记录尾部损失 |
| microbatch | 单次前向显存与吞吐 | 尽量保持全局batch与目标不变，测完整更新 |
| response上限 | 思考预算、交付与训练成本 | 同时报截断原因、可交付率和关键知识命中；过滤条件随预算更新 |
| 经验覆盖与采样权重 | 哪些错误获得监督 | 按修复链和错误类别统计，检查成功旧经验是否仍出现 |

表中的alpha扫描是待验证实验，不是已验证最优区间。alpha升高可以减弱底模回拉，同时教师会随actor漂移；通过固定旧/新知识探针观察收益与失稳。若考虑动态KL控制，先确定控制器的reference、采样分布和预算目标；原输入底模KL增大也可能对应学会了正确的新行为。

### 4.3 用症状选择下一步

- teacher分数差明显，但关键错误选择处信号很小：看作出决策之前的前缀、经验是否相关、学生是否采样到了替代选择。先做局部概率分析，再考虑关键位置加权或教师短续写。
- teacher gap与base KL一起下降，旧bug重新出现：拆开无经验底模回拉和经验增量；固定basic/opsd探针检查阶段归因。
- 长度或截断率上升：逐条检查think闭合、EOS、最终代码；控制更新幅度，核对教师在结束位置的分数。平均loss有限仍可能出现严重交付问题。
- 首个microbatch OOM：检查真实总长、padded宽度、offload与激活峰值；逐microbatch增长则先查输出图引用与其他缓存。
- 生成慢或RPC timeout：分别看排队、KV占用、TP拓扑和调度token预算；训练batch与生成并发分别调。

调整策略后，最小闭环是：同一份basic起点、同一批经验、固定有无经验探针、训练前后执行检查，随后再投入完整搜索。这样能先确认更新方向，再支付MLE训练与搜索成本。

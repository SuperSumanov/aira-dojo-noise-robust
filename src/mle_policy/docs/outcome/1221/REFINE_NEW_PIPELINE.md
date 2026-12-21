# 1221-新方案和大量调试

总体的方向就是在时间维度上通过多轮搜索和训练继续scale up了，并且把下面这两点加上

1. 让模型带着bash，git，访问权限，和其他工具在workspace里面持续做，随便记录和储存中间结果，上下文太长就compact（就像codex和claude code那样）。system prompt里面规定任务信息，实际训练的执行入口，和评分时读取的文件，还有一个执行实际训练的tool，告诉模型每次修改进行10-20分钟，修改结束后调用训练tool，然后我们的程序接管训练和结果打分，如果模型修改时间过长就强行打断。
2. 每轮复用上一轮的结果。

这两周主要都在结合着上面两个点来解决上一轮出现的问题，在dojo上做了大量调试，有些地方还比较复杂和玄学。

# harness

### 目前方案

1. 模型权重用bf16，kv cache用fp8 e4m3，训练时只训练draft，debug，和improve，然后analysis始终用底模来执行，防止训练导致analysis放行一些cv和warmup差距很大的solution
2. analysis加入更多先验和更强的要求，如果cv比warmup差距0.02以上就有严重bug嫌疑，同时显式提醒几个可能导致差距的点，比如cv和test score用不同的流程或计算指标。

我们正在实现把dojo换成一个带读写，bash工具，和compact的agent session，之后就把这一整套流程迁上去。

### 发现：bf16+严格通过门槛最终效果更好，但一次搜索里还是看不到时间维度上继续scale up

最终效果好于之前的INT4量化和宽松的放行门槛

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-INT4-KVfp8e5m2 | 0.5296 | 0.5569 | 0.53 | 0.4361 | 0.0757 | 0.42566 |
| chaii-BF16-KVfp8e4m3-STRICT | 0.5445 | 0.5049 | 0.4877 | 0.4975 | 0.549 | 0.51672 |

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-INT4-KVfp8e5m2 | 0.6698 | 0.5722 | 0.6685 | 0.5216 | 0.7687 | 0.64016 |
| tgs-BF16-KVfp8e4m3-STRICT | 0.7407 | 0.7289 | 0.7761 | 0.666 | 0.7625 | 0.73484 |

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-INT4-KVfp8e5m2 | -0.4058 | -0.4399 | -0.6605 | -0.3835 | -0.3946 | -0.45686 |
| tgs-BF16-KVfp8e4m3-STRICT | -0.4227 | -0.4218 | -0.3953 | -0.5252 | -0.3526 | -0.42352 |

但是24h的搜索窗口内，一般0-12小时是稳定上升的，但12-24小时就会出现起伏，甚至24小时不如12小时的情况，数据比较乱就不列出来了。可能是验证和测试始终有不可避免的偏离，感觉对我们“每轮复用上一轮结果”的想法是个坏消息，但也不能说无法继续在时间维度上scale up了，因为之前训练也有效果，所以还是要到时候实际测试了。

### 发现：尝试加回某种mem，但不行

现在没有任何memory形式，每条路径都是相互独立的决策链，且每步只看到上一步的code solution。想着为之后自动compact和留档的agent session训练做准备，所以尝试重新引入某种形式的memory，基本上就是自动总结之前的尝试和实验结果放在prompt里面，但初步尝试效果一般

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.5445 | 0.5049 | 0.4877 | 0.4975 | 0.549 | 0.51672 |
| chaii-mem-baseline | 0.4336 | 0.442 | 0.5017 | 0.3928 | 0.4534 | 0.4447 |

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-baseline | 0.7407 | 0.7289 | 0.7761 | 0.666 | 0.7625 | 0.73484 |
| tgs-mem-baseline | 0.7232 | 0.7676 | 0.7193 | 0.7063 | - | 0.7291 |

可能verifiable和alignment才是最重要的？很多总结和思路不如探索和精修细节。

# credit assignment

### 目前方案

这一套东西基本上是agent想+几个实验消融+人工看样本搞出来的，全是heuristic，还没有任何理论依据或充分的消融，但效果还行，而且好处是不需要同一prompt采样多个solution，可以适配到链式的单一长agent session上

1. 拿到一天的搜索结果之后，将每个solution的cv分数和warmup分数加权平均，用leaderboard的平均分做mean，金牌线与平均分的差为std，做归一化（10月那会刚开始做policy训练的时候agent拍脑袋写的代码，然后最近我加了个warmup加权，现在还不知道好不好）
2. 归一化的cv奖励，先clip，就是top n的solution统一取第n个solution的分数，last n的solution统一取倒数第n个solution的分数（防偶发的超高分和超低分节点）。再求平均和std，再做一遍归一化（为了配合后面的指数加权，防止标准差大小不同的任务在指数加权时出现差异）
3. 用 $R_i = N p_i, \qquad p_i = \frac{\exp(\beta \tilde z_i)}{\sum_{j=1}^{N}\exp(\beta \tilde z_j)}$进行指数加权，其中z时上一步的归一化奖励，N是总episode数量。（这步可以看作是给突破性的solution更多reward的reward shaping）
4. 然后算每个episode的A和V，计算方法是 $V(v) = \frac{\sum_{i\in\mathcal{P}(v)} \lambda^{d_i(v)} R_i}{\sum_{i\in\mathcal{P}(v)} \lambda^{d_i(v)}}, \qquad A(v) = V(v) - V(\mathrm{parent}(v))$ ，其中lambda是是衰减系数（理论上不是真的V和A，都是我拍脑袋想的）
5. 最后对每个样本的A求平均值和std进行归一化，防止出现A平均为负导致模型的正常行为被打压。（某个实验效果不好时加上的，但没有排除opsd的影响）

### 发现：credit过度集中可能并不是一个好事

采样多了肯定有偶发的高cv和低score节点，或超低cv节点，两者相配合会把高cv低score节点的adv推到很离谱的值。现在就是把优势-CV加权平均分对齐到top 30%-40%的平均分上。

### 发现：平均adv为负

平均adv为负，主要是现在V相减算adv，和dojo更倾向于往V高的节点采样导致的，可能会导致模型一些预期之外的行为的概率被推高，确实实验有这种现象，但没有消融是opsd带来的还是adv平均为负带来的，现在就是加了个adv norm。

### 发现：效果和思考模式

这一套东西调好之后，训练出来的ckpt（还没有进行opsd）已经比baseline要高：

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.5445 | 0.5049 | 0.4877 | 0.4975 | 0.549 | 0.51672 |
| chaii-day1-basic | 0.5369 | 0.5036 | 0.6289 | 0.4907 | 0.4978 | 0.53158 |

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-baseline | 0.7407 | 0.7289 | 0.7761 | 0.666 | 0.7625 | 0.73484 |
| tgs-day0-basic | 0.7606 | 0.7952 | 0.7515 | 0.7299 | 0.755 | 0.75844 |

之前dog的score和cv都不涨的问题也解决了，看起来我们的归因是正确的

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| dogs-baseline | -0.4227 | -0.4218 | -0.3953 | -0.5252 | -0.3526 | -0.42352 |
| dog-day0-basic | -0.3869 | -0.3964 | -0.3856 | -0.3578 | -0.4783 | -0.401 |

| max score | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| dogs-baseline | -0.3123 | -0.317 | -0.3281 | -0.4613 | -0.2979 | -0.34332 |
| dog-day0-basic | -0.278 | -0.2998 | -0.3637 | -0.3093 | -0.3499 | -0.32014 |

| max metric | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| dogs-baseline | -0.3417 | -0.2644 | -0.3291 | -0.47 | -0.2751 | -0.33606 |
| dog-day0-basic | -0.2545 | -0.3097 | -0.339 | -0.2778 | -0.3643 | -0.30906 |

然后tgs的draft出现了一种我们之前见过的超长思考模式，但代码没崩。前几轮一般看到的思考方式是

```markdown
Wait, I need to be more careful with the mAP computation. Let me re-read the metric description.

The metric says:
- At each threshold t, precision = TP(t) / (TP(t) + FP(t) + FN(t))
- A true positive: predicted object matches GT object with IoU > threshold
- A false positive: predicted object had no associated GT object
- A false negative: GT object had no associated predicted object
- Average precision for single image = mean of precision values at each threshold
- Final score = mean over all images

This is a bit different from standard mAP. It's more like a per-image precision averaged over thresholds. Let me implement this correctly.

Actually, looking more carefully, the matching should be one-to-one (each predicted object can only match one GT object and vice versa). Let me use a greedy matching approach.

Let me also think about the U-Net architecture. For 101x101 images:
- We can pad to 128x128 for easier processing, or just work with 101x101
- Actually, let's pad to 128x128 to avoid issues with odd dimensions in convolutions

Wait, 101 is odd. With 4 downsamplings: 101 -> 51 -> 26 -> 13 -> 7 (with stride 2 convs). That should work but let's be careful.

Actually, let me just pad to 128x128 for simplicity.
```

改了算法之后出现的思考方式是

```markdown

Potential issue: `torch.amp.autocast('cuda')` in old torch may not accept string? It does. Fallback old.

Potential issue: `scaler.unscale_(optimizer)` may fail if gradient not finite? It can. Then `scaler.step` handles inf? We clip after unscale. If loss inf, unscale may produce inf, clip norm inf, step skips? Good.

Potential issue: If using `set_to_none=True`, after backward, gradients are None for some params? Clip grad norm handles. Good.

Potential issue: If `criterion` with label_smoothing and AMP, loss maybe scalar. Good.

Potential issue: If `F.cross_entropy(logits, y_a) * lam` where lam is numpy float, okay.

Potential issue: In cutmix, mask zeros_like(x) in AMP? x is float tensor, mask float. Good.

Potential issue: In `cutmix_data`, x[idx] with idx tensor on device. Good.

Potential issue: In `mixup_data`, x[idx] with idx. Good.

Potential issue: In `train_epoch`, if random.random() < CUTMIX_PROB then elif random.random() < MIXUP_PROB. This makes total mixup probability 0.3*(1-0.1)=0.27. Fine. Could use separate. Good.

Potential issue: For validation, use val_transform = tta_transforms[0] (Resize 352, CenterCrop 320). Good.

Potential issue: For TTA, includes val_transform again. Good.

Potential issue: For test, if sample_submission id not in test dir, dataset returns black. But if many missing, bad. Could instead use test dir files if sample missing? But submission must match sample. If sample ids differ from test dir, maybe benchmark constructed test split and sample_submission ids match test dir. Good.

```

和当时我们做RL训练二选一判断时出现的pattern很像，但是只有tgs出现了，chaii和dog没有。chaii和dog经过opsd之后可能诱发这种现象。不知道是不是模型和任务导致的怪癖。

# grpo和opsd

### 方案

动态kl和其他补丁全部不行，两者都回退到原始实现，grpo的kl reg用0.01，opsd的teacher mix coef（就是学生模型占的比例）用0.05（之后可能会再调）。hindsight context的构建有改动：

1. 一开始改掉了上一版的debug+找improve了，而是复用credit assignment中的权重来随机抽path，然后枚举path中所有可能的起点和终点，让LLM总结如何从起点直达重点的shortcut提醒，结果过度集中在某几条path上导致训崩了。
2. 现在是统一debug和improve，将它们都视为进行带有目标节点的决策，然后复用credit assignment中的加权奖励作为权重分配数据集，每个节点只有固定量的配给，作为目标的次数不能超过这个配给数。最后再采样path，扫描path上的每个决策点（即episode），根据adv是否为正和配给数量来决定以哪个后续节点为目标写hindsight context。

可以理解为一种sliding window扫描，找出一个区间，它的目标配额有余而且V提升，然后将这个区间总结为区间起点的hindsight，改变区间去点的决策。应该也可以适配到链状agent session上，但具体收益和效果还没实验完。之前也是拍脑袋用的opsd，目测是更稳定，但具体效果还没有仔细消融。

### 发现：kl不管用

1. dynamic kl调整不管用，特别是opsd，将mix coef设到0.2和0.5这种值的时候，kl一直降，控制器一直提mix coef。最后索性直接设到0.95，结果kl还是不咋升，看着稳在0.02-0.03，一部署就出现疯狂的推理死循环

### 发现：其他技巧也不管用

1. 然后听gemini的建议试了两种方案，首先是“残差嫁接+gated”，只取底模+特权和底模两次forward的残差，然后gated只更新幅度大的token。然后是“Reverse KL + 带通门控”，简单来说Reverse KL 保证学生概率小的token不会得到太大的更新，带通门控就是把更新控制在幅度为中间的token上。全都训崩了。
2. 所以现在我倾向于认为，带未来信息的教师模型肯定会带来一些坏梯度，而且在少量的先验和计算下是几乎不可能去除的（不知道能不能证明）。然后我现在的感觉是，训练时有三个方向在拉模型，一个是根据cv的pg，一个是底模的kl，一个是未来特权信息，根据上一轮的积极结果，这三个方向好像能把坏的梯度抵消，然后总体向好？

### 发现：grpo和opsd的优化方向

现在经过grpo+opsd训练的3个任务的ckpt都喜欢进入上面提到的超长思考模式，所以感觉两者的方向基本上是一致的？但现在有个担心是grpo+opsd就是对输出分布进行两遍锐化，旧版的opsd流程出现过grpo后score和cv都涨，opsd后score跌回去，cv涨更高

| avg selected | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.5445 | 0.5049 | 0.4877 | 0.4975 | 0.549 | 0.51672 |
| chaii-day1-basic | 0.5369 | 0.5036 | 0.6289 | 0.4907 | 0.4978 | 0.53158 |
| chaii-day1 | 0.5423 | 0.5393 | 0.5054 | 0.4877 | 0.4787 | 0.51068 |

| avg metric | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.5101 | 0.4426 | 0.5284 | 0.4086 | 0.507 | 0.47934 |
| chaii-day1-basic | 0.4968 | 0.4767 | 0.5787 | 0.4633 | 0.4776 | 0.49862 |
| chaii-day1 | 0.5329 | 0.5894 | 0.4804 | 0.4842 | 0.5151 | 0.5204 |

可能要对应调整一下两阶段的credit集中程度

# 计划

用一两个月把一开始说的两点和上面这一整套东西跑出来和调好，应该对整个工作的合理性有很大的帮助，dojo这个设计还是太落后了。然后用2-3个月时间跑实验和baseline（mlebench-lite就有22个任务和数据集，大工程，而且感觉最好跑两个benchmark），我现在带着两个学生，计划是到时候拉个群，每人负责一部分任务的方法和baseline，调参全部自己进行，只有必须改方法才抛出来讨论

# 全流程skill

等上面都调好吧，不然跑出bug也没啥用
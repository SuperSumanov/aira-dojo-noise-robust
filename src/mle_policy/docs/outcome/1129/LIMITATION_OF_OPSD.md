# 1129

opsd在mle solution搜索场景下的一个严重问题，下一步实验构思

## opsd实验结果

先看opsd的结果

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-baseline | 0.6698 | 0.5722 | 0.6685 | 0.5216 | 0.7687 | 0.64016 |
| tgs-opsd-day1 | 0.7711 | 0.6498 | 0.6545 | 0.6014 | 0.7259 | 0.68054 |
| tgs-opsd-day2 | 0.671 | 0.7128 | 0.7168 | 0.6721 | 0.7513 | 0.7048 |
| tgs-opsd-day3 | 0.6759 | 0.7374 | 0.6854 | 0.4248 | 0.7793 | 0.66056 |
| tgs-opsd-day4 | 0.7256 | 0.7427 | 0.7261 | 0.782 | 0.699 | 0.73508 |

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.5296 | 0.5569 | 0.53 | 0.4361 | 0.0757 | 0.42566 |
| chaii-opsd-day1 | 0.5188 | 0.5259 | 0.4924 | 0.468 | 0.2699 | 0.455 |
| chaii-opsd-day2 | 0.5279 | 0.4687 | 0.4272 | 0.4616 | 0.368 | 0.45068 |
| chaii-opsd-day3 | 0.4614 | 0.5034 | 0.528 | 0.4939 | 0.4631 | 0.48996 |
| chaii-opsd-day4 | 0.4713 | 0.4997 | 0.4907 | 0.4659 | 0.4269 | 0.4709 |

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| dog-baseline | -0.4058 | -0.4399 | -0.6605 | -0.3835 | -0.3946 | -0.45686 |
| dog-opsd-day1 | -0.3834 | -0.4178 | -0.6484 | -0.3926 | -0.4072 | -0.44988 |
| dog-opsd-day2 | -0.4745 | -0.4304 | -0.3886 | -0.5023 | -0.4772 | -0.4546 |
| dog-opsd-day3 | -0.4152 | -0.4159 | -0.5606 | -0.3907 | -0.542 | -0.46488 |

| tensorflow2 qa | max score | avg max score | max metric | avg max metric | max selected score | avg selected score |
| --- | --- | --- | --- | --- | --- | --- |
| day0 | 0.5989 | 0.5192 | 0.629 | 0.1933 | 0.58 | 0.3963 |
| day1 | 0.5834 | 0.5723 | 0.7258 | 0.5859 | 0.5834 | 0.502 |
| day2 | 0.5827 | 0.5734 | 0.4764 | 0.2799 | 0.5819 | 0.4685 |

和单纯GRPO对比（下面是单纯GRPO，来自上一轮的实验）

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-baseline | 0.4314 | 0.3383 | 0.3514 | 0.0221 |  | 0.2858 |
| tgs-new-metric-day1 | 0.3755 | 0.3154 | 0.3101 | 0.3209 | 0.1633 | 0.29704 |
| tgs-new-metric-day2 | 0.3966 | 0.3396 | 0.4778 | 0.1409 | 0.465 | 0.36398 |
| tgs-new-metric-day3 | 0.2319 | 0.4577 | 0.3399 | 0.5815 | 0.3165 | 0.3855 |

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg | mva |
| --- | --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.4948 | 0.5489 | 0.4941 | 0.3959 | 0.0488 | 0.3965 | 0.34265 |
| chaii-new-metric-day1 | 0.5111 | 0.4259 | 0.1763 | 0.3084 | 0.0223 | 0.2888 | 0.36615 |
| chaii-new-metric-day2 | 0.5206 | 0.5258 | 0.5954 | 0.5497 | 0.026 | 0.4435 | 0.4153 |
| chaii-new-metric-day3 | 0.4032 | 0.4228 | 0.4488 | 0.4884 | 0.1723 | 0.3871 | 0.40276 |
| chaii-new-metric-day4 | 0.5427 | 0.4098 | 0.5219 | 0.4735 | 0.1442 | 0.41842 | 0.41209 |
| chaii-new-metric-day5 | 0.5317 | 0.4166 | 0.5283 | 0.5008 | 0.0514 | 0.40576 |  |

从最大的提升量来看，grpo+opsd相比grpo的优势并不明显

## opsd退化成简单KL regularization

还是前两周提到的chaii fast tokenizer bug这个探针，在多天的实验上探了一下出bug的概率

Bug1：NotImplementedError: return_offset_mapping is not available when using Python tokenizers. To use this feature, change your tokenizer to one deriving from transformers.PreTrainedTokenizerFast. More information on available tokenizers at [https://github.com/huggingface/transformers/pull/2674](https://github.com/huggingface/transformers/pull/2674)

Bug2：RuntimeError: value cannot be converted to type at::Half without overflow

Bug3：IndexError: list index out of range

| Batch | Journals | Buggy nodes | 提取到异常 | Bug 1 | Bug 2 | Bug 3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1112 | 22 | 670 | 426 | 87/670 (12.99%) | 21/670 (3.13%) | 7/670 (1.04%) |
| 1119 | 22 | 481 | 280 | 41/481 (8.52%) | 20/481 (4.16%) | 2/481 (0.42%) |
| 1121 | 28 | 390 | 246 | 1/390 (0.26%) | 4/390 (1.03%) | 16/390 (4.10%) |
| 1124 | 24 | 478 | 294 | 65/478 (13.60%) | 11/478 (2.30%) | 7/478 (1.46%) |
| 1127 | 24 | 577 | 326 | 1/577 (0.17%) | 5/577 (0.87%) | 18/577 (3.12%) |

这个bug1的概率先降低再升高再降低，而bug3在1121，1124，1127的概率像是和bug1互补。其他三个任务的bug也有类似现象，但没有这个显著。猜想

> 假设模型输出solution中包含基础模块A，其中实现有bug，opsd两三天之后能学到参数里面，然后学生模型开始实现更高阶的模块B，其中有其他bug，这时候问题就出现了：“为了保持稳定，opsd和sdpo的建议超参数是教师模型的权重或输出的log有很大一部分来自基础模型”。我们已知基础模型必定会犯模块A的bug，看到报错反馈后才会改正，但当学生模型开始用模块B且碰到其他bug时，返回的hindsight context主要是关于模块B的bug，没有模块A的bug了，没有反馈的情况下锚定在基础模型上的教师模型同样大概率犯模块A的bug，所以教师模型又开始把学生模型往模块A上的bug上推了。
> 

进一步

> opsd在数学和programming上work，主要是因为解路径单一且在基础教师模型上下文内可以容纳整条路径。但是mle的解空间极大，教师模型上下文每次只能容纳一部分经验，来自基础模型的锚定会重新推高那些没有被cover的错误，假设错误足够分散，最后可能等价KL reg。
> 

## 有warmup后的选解策略

除了avg selected score，也可以选全batch（一台机器上的所有run）中metric最高的那一个

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| tgs-baseline | 0.742 | 0.8052 | 0.8022 | 0.6823 | 0.7669 | 0.75972 |
| tgs-opsd-day1 | 0.7899 | 0.7821 | 0.7765 | 0.6768 | 0.7968 | 0.76442 |
| tgs-opsd-day2 | 0.7229 | 0.7989 | 0.786 | 0.7952 | 0.7662 | 0.77384 |
| tgs-opsd-day3 | 0.7547 | 0.8035 | 0.746 | 0.4553 | 0.7873 | 0.70936 |
| tgs-opsd-day4 | 0.8088 | 0.6149 | 0.813 | 0.7778 | 0.7629 | 0.75548 |

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| chaii-baseline | 0.5821 | 0.4762 | 0.4723 | 0.3771 | 0.0967 | 0.40088 |
| chaii-opsd-day1 | 0.5047 | 0.5028 | 0.3664 | 0.4153 | 0.463 | 0.45044 |
| chaii-opsd-day2 | 0.5401 | 0.5272 | 0.4679 | 0.5683 | 0.5429 | 0.52928 |
| chaii-opsd-day3 | 0.4882 | 0.6079 | 0.5887 | 0.414 | 0.56 | 0.53176 |
| chaii-opsd-day4 | 0.4975 | 0.5333 | 0.5671 | 0.4113 | 0.471 | 0.49604 |

| large scale compare | machine 1 | machine 2 | machine 3 | machine 4 | machine 5 | avg |
| --- | --- | --- | --- | --- | --- | --- |
| dog-baseline | -0.3513 | -0.5649 | -0.3307 | -0.3858 | -0.23 | -0.37254 |
| dog-opsd-day1 | -0.3476 | -0.2559 | -0.4116 | -0.377 | -0.388 | -0.35602 |
| dog-opsd-day2 | -0.3578 | -0.272 | -0.2853 | -0.4953 | -0.4676 | -0.3756 |
| dog-opsd-day3 | -0.3982 | -0.357 | -0.4034 | -0.3076 | -0.4352 | -0.38028 |

绝对效果会更好，但上升趋势和范围没有更加显著。

## 下一轮实验设计构思

上一轮实验的原计划是，每天拿到搜索树，用grpo进行on policy学习，然后用opsd进行知识注入，再开始新的搜索，结果出现了上面的问题。需要设计新的一轮实验进行进一步验证和探索

### 1. 主要的改动

最直接的改动就是不再锚定初始策略了，hindsight可以让初始策略进行总结，但教师模型的初始策略的权重必须降低。为了防止发散问题，可能可以通过pid的方式动态调KL reg的参数，把它控在一个稳定增加并且有上限的曲线。

当然，为了进行更加效率的探索，可能会选几个下面的点一起加入实验。

### 2. 其他可能的问题和尝试

1. 老问题：归因和实际表现。我现在感觉无论是只输入hindsight经验，还是输入经验加代码，或者继续改善，都没法保证输出代码的实际表现，因为输出代码很大程度取决于模型的解读和生成的随机性，很多时候是不可控的。我们可能要从宏观的角度出发，构造一种hindsight经验操作，并说明就算不进行验证，在期望上能增加下n轮/之后的生成代码的质量，可能更好。
2. 如何复用上轮搜索的资产：每轮从0开始搜有点不合理了？完全是可能从上一轮的一个较好的解上开始的。
3. advantage改不改：我们有一颗mcts树，并且可以把cross validation当作V值，那完全可以采用mcts的advantage计算方式而不是grpo的advantage计算方式，可以避免，一个强父下面全是都是弱子，但grpo却给一部分子正advantage的情况。然后需不需要把更多的advantage给到最好的解？
4. 一轮的搜索时间：在目前的默认超参数下，根据观察，12小时之后的时间和得分的相关性几乎都到0或者负数了，必要性值得怀疑。
5. 不同机器的数据和ckpt应不应该隔离？dog和chaii任务都出现了一台机器的表现和其他机器差别很大。
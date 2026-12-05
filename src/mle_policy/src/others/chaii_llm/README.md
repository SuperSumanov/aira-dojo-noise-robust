# chaii：让 LLM 直接从文章里抽答案

这个实验用本地 Qwen3.8-27B 做印地语和泰米尔语的抽取式问答。模型每次读一篇完整的目标文章和一道问题，直接输出一段连续的原文。两轮用同一个模型，关闭 thinking，采样温度为 0，不更新模型权重。

## 运行准备

先在两块 RTX 3090 上启动 vLLM（默认地址 `127.0.0.1:8000`，模型服务名 `qwen3.8-27b`），并把 `VLLM_API_KEY` 设为服务端密钥。在仓库根目录、`aira-dojo` 环境中设置以下路径。每个配置直接运行 `predict.py`，通过参数指定数据、示例数、选例方法和提示格式。

```bash
predict=src/mle_policy/src/others/chaii_llm/predict.py
out=outputs/chaii_llm/reproduce
```

每个配置目录的 `metrics.json` 是汇总，`predictions.jsonl` 记录逐题预测、模型原始输出和所用示例 ID，`responses/` 按请求内容缓存响应，可以用原目录续跑。最终提交和官方成绩分别在 `test/submission.csv` 和 `test/mlebench.json`。

## 两轮共用的数据和提示

- **数据拆分。** 用 seed 42，在 `public/train.csv` 中按语言分别打乱不同原文的列表，再按原文划出约 10% 做调参集（92 题）、约 10% 做留出集（95 题），剩余行做示例池。同一篇原文的多道题留在同一分区。跑 `public/test.csv` 的 112 题时，示例池扩展到整个公开训练集；每道题仍会排除与自己原文相同的示例。测试答案只由最后的 MLEBench 评分读取。
- **提示格式。** 默认每条示例是一轮“原文片段 → 问题 → 标准答案”。示例片段从标注答案前后各取最多 350 字符；目标题用完整原文，放在所有示例之后。系统提示要求只输出原语言的一段连续原文，不加答案标签、解释或 Markdown。
- **本地评分。** 每条预测和标准答案都转小写、按空白切词并去重，用词集合交集大小除以并集大小，再对所有题取平均，即词级 Jaccard。

## 各配置的命令和结果

### 零样本

只给系统提示和目标题。首轮调参 Jaccard **0.52966**，留出集 **0.55473**，未跑测试。

```bash
python "$predict" --split tune --shots 0 --output-dir "$out/tune-zero"
python "$predict" --split holdout --shots 0 --output-dir "$out/holdout-zero"
```

### 固定随机 3 条示例

按语言固定随机种子，从同语言示例池抽 3 条，不按问题相似度选。首轮调参 Jaccard **0.63845**，未跑留出集或测试。

```bash
python "$predict" --split tune --shots 3 --selection fixed --output-dir "$out/tune-fixed-3"
```

### 按问题词重合选 3 条

问题按空白切词并去重，从同语言示例里按共有词数降序取前 3 条。首轮调参 Jaccard **0.68152**，未跑留出集或测试。

```bash
python "$predict" --split tune --shots 3 --selection similar --output-dir "$out/tune-similar-3"
```

### 按问题词重合选 6 条（基线）

同样按共有词数排序，取前 6 条。首轮以调参 Jaccard **0.69311** 在三个 few-shot 配置中胜出，之后才跑留出集（**0.69887**）和测试集（**0.73131**）。第二轮复用这组的调参响应作为基线，就是下文集成命令读的 `tune-similar-6`，无需再预测一次。

```bash
python "$predict" --split tune --shots 6 --selection similar --output-dir "$out/tune-similar-6"
python "$predict" --split holdout --shots 6 --selection similar --output-dir "$out/holdout-similar-6"
python "$predict" --split test --shots 6 --selection similar --output-dir "$out/test-similar-6"
```

### 按题型约束答案边界

沿用基线的 6 条示例，只改系统提示：姓名、日期、数字和地点题尽量只返回对应内容和必要单位；“怎么”“为什么”题返回足以回答问题的最短分句。第二轮调参 Jaccard **0.67645**，低于基线，未跑测试。

```bash
python "$predict" --split tune --shots 6 --selection similar --prompt boundary \
  --output-dir "$out/tune-boundary"
```

### 原文前后各放一次问题

沿用基线的选例方式，把每条示例和目标题都改成“问题 → 原文 → 同一个问题”。以调参 Jaccard **0.71472** 在第二轮胜出，测试 Jaccard **0.72989**，比基线低 0.00142。

```bash
python "$predict" --split tune --shots 6 --selection similar --prompt question-first \
  --output-dir "$out/tune-question-first"
python "$predict" --split test --shots 6 --selection similar --prompt question-first \
  --output-dir "$out/test-question-first"
```

### 按字符片段检索 6 条示例

沿用基线提示，用长度 2–4 的字符片段构建问题的 TF-IDF 向量，按余弦相似度从同语言示例中取前 6 条。第二轮调参 Jaccard **0.69764**，略高于基线，未跑测试。

```bash
python "$predict" --split tune --shots 6 --selection char --output-dir "$out/tune-char"
```

### 四组答案取共识

先生成基线、答案边界、问题重复、字符检索四组调参预测。逐题比较四个答案：有原文内候选时只从原文内候选选，否则全选入候选池；取与四个答案的词级 Jaccard 之和最高的一条，同分按命令里的输入顺序取第一条。不额外调用模型。第二轮调参 Jaccard **0.69311**，与基线相同，未跑测试。

```bash
python "$predict" --split tune --ensemble \
  "$out/tune-similar-6/predictions.jsonl" \
  "$out/tune-boundary/predictions.jsonl" \
  "$out/tune-question-first/predictions.jsonl" \
  "$out/tune-char/predictions.jsonl" \
  --output-dir "$out/tune-ensemble"
```

## 官方评分

首轮的留出集只用来比较零样本和调参胜出的 few-shot 配置；第二轮在同一批 92 道题选参，没有重跑留出集。两轮各只让调参胜出的方案预测 112 道测试题。`predict.py` 生成 `submission.csv` 后，用 MLEBench 自带的命令评分：

```bash
mlebench grade-sample "$out/test-similar-6/submission.csv" \
  chaii-hindi-and-tamil-question-answering --data-dir data/mlebench
mlebench grade-sample "$out/test-question-first/submission.csv" \
  chaii-hindi-and-tamil-question-answering --data-dir data/mlebench
```

两次测试分数都在中位数 0.72756 以上、铜牌线 0.73725 以下（金牌线 0.76305）。实际作业的评分报告分别在 `outputs/chaii_llm/36721/test/mlebench.json` 和 `outputs/chaii_llm/36748/test/mlebench.json`。

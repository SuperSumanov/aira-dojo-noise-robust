# 单 batch 的 bug mining 与评测

流程分成三个独立环节。每次明确指定一个 batch，例如 `wh/1113`。
批次目录名只作为标签，调用者选择哪个 batch 做发现、哪个 batch 做评测。

| 环节 | Python 入口 | 输入 | 输出 |
| --- | --- | --- | --- |
| Mining | `bug_memory.mine_batch` | `--batch`、任务与 n-gram 参数 | `mining.json`、`mining.md`、`corpus.jsonl` |
| 制作 spec | `bug_memory.make_specs` | `--mining-dir`、人工审阅的定义或内置规则 id | `catalog.json`、`validation.json` |
| 应用 spec | `bug_memory.evaluate_batch` | `--batch`、`--specs` | `summary.json`、`samples.jsonl`、`catalog.json`、`report.md` |

每个入口对应可直接调用的同名 Python 函数。代码按环节集中组织：

- `mine_batch.py`：异常 n-gram 挖掘、单 batch 调度和 mining 产物写出。
- `make_specs.py`：读取 mining 产物、验证定义、导出 catalog。
- `evaluate_batch.py`：文本和代码判定、单 batch 评测、指标汇总和报告输出。
- `journals.py`：三个环节共用的 journal 读取、异常提取与节点祖先关系解析。
- `constants.py`：共用的 `BugSpec` 数据定义、内置规则及 catalog 读写。

## 准备环境

从仓库根目录运行，Python >= 3.10，依赖标准库。

```bash
source /auxstore/cse/d10/data/s1155173938/miniconda3/bin/activate aira-dojo
export PYTHONPATH="$PWD/src:$PWD${PYTHONPATH:+:$PYTHONPATH}"
```

`--batch` 的直接子目录应为任务或任务变体，例如：

```text
1113/
  tgs-salt-identification-challenge-1/.../json/JOURNAL.jsonl
  tgs-salt-identification-challenge-2/.../json/JOURNAL.jsonl
```

程序只扫描指定 batch 内匹配任务目录的大写 `JOURNAL.jsonl`。checkpoint 下的小写镜像不重复计数。
如果传入的是包含多个 batch 的 `wh`，任务匹配会失败并报错。

## 1. Mining：从一个 batch 找候选 bug

```bash
python -m mle_policy.src.self_distillation.bug_memory.mine_batch \
  --batch data/augmented_mle_critic/raw_journal/wh/1113 \
  --tasks tgs-salt-identification-challenge \
  --min-n 3 --max-n 10 --top 50 \
  --output-dir tmp/exp/bug_memory_stages/mining_1113
```

`--tasks` 默认包含 CHAIi、TGS Salt、Dog Breed、TFQA，也接受自定义任务目录名。
`--response-mode` 默认为 `thinking`，纯答案数据选 `answer`。
默认保留具体数字；添加 `--normalize-numbers` 将数字 token 转成 `NUM`，同时作用于 n-gram 和异常签名。
该设置写入 `mining.json` 的 `parameters.normalize_numbers`，制作 spec 时沿用。旧 mining 产物需重新生成。
内置 `tgs_channel_mismatch` 的发现短语含 `NUM`，使用这条规则制作 spec 时需开启此选项。

具体逻辑：

1. 找出 `parents == [0]`、首个 operator 为 `draft` 的全部节点，包括 step > 1 的再次 draft。
2. 按 journal 行顺序解析父节点，追踪这些 draft 的后代 debug，包含经过 improve 后的 debug。
3. debug 正在修复父节点，所以异常取自该父节点的执行输出。完整 debug 解释保留供审阅。
4. 提取实际异常行，去掉 ANSI、DataLoader 外层包装与重复 traceback。源码中的 `except TypeError:` 不参与统计。
5. 按 `--normalize-numbers` 决定保留数字或转换为 `NUM`，保留 API / 属性名。按 journal 路径 + 失败父节点 id 计一次，计算 n-gram 文档频率。
6. 展示榜过滤大部分由数字或空泛词组成的短语，合并支持集相同的子串；同时保存未压缩的短语排名。
   超时、OOM、线程/资源限制保留在全部异常榜，代码/API 类异常另列排名。

产物：

- `mining.md`：适合阅读的候选短语、具体异常签名和计数。
- `mining.json`：batch 绝对路径、解析模式、n-gram 参数、任务排名、示例路径和父节点 id。
- `corpus.jsonl`：一行一个 journal，包含完整 draft 输出与执行代码、后代 debug 解释、异常、来源行号、拓扑问题。

下一步根据排名定位 `corpus.jsonl` 中的事件，检查 debug 解释与实际异常，确定要检测的具体 bug。

## 2. 制作 bug spec：固定字段并验证发现证据

可以显式选择已有定义：

```bash
python -m mle_policy.src.self_distillation.bug_memory.make_specs \
  --mining-dir tmp/exp/bug_memory_stages/mining_1113 \
  --builtin tgs_channel_mismatch tgs_bce_shape \
  --output-dir tmp/exp/bug_memory_stages/specs_tgs
```

内置 id：`chaii_fast_tokenizer`、`tgs_channel_mismatch`、`tgs_bce_shape`、
`dog_random_erasing_pil`、`tfqa_cuda_total_mem`。

制作新定义时，写一个 JSON 列表，例如：

```json
[
  {
    "id": "tgs_bce_shape",
    "task": "tgs-salt-identification-challenge",
    "title": "BCE 预测与 target 形状不一致",
    "discovery_batch": "1113",
    "discovery_ngram": "must be the same as input size",
    "error_patterns": ["ValueError: Target size .*must be the same as input size"],
    "identifier_patterns": ["\\b(?:un)?squeeze\\s*\\("],
    "description_patterns": ["(?i)\\bshape mismatch\\b"],
    "code_check": null
  }
]
```

```bash
python -m mle_policy.src.self_distillation.bug_memory.make_specs \
  --mining-dir tmp/exp/bug_memory_stages/mining_1113 \
  --definitions path/to/reviewed_definitions.json \
  --output-dir tmp/exp/bug_memory_stages/specs_custom
```

字段含义：

| 字段 | 含义 |
| --- | --- |
| `id/task/title` | 稳定的 bug id、任务目录名、可读解释 |
| `discovery_batch` | 发现来源标签，制作入口会写成 mining 产物的 batch |
| `discovery_ngram` | 从异常提取的连续 token 短语，小写 API / 单词；数字与 mining 设置一致，保留原数字或使用大写 NUM |
| `error_patterns` | Python re 正则，用于识别实际执行错误 |
| `identifier_patterns` | 思考、最终代码中的相关标识符 |
| `description_patterns` | 思考中的文字描述，匹配选项直接写进正则 |
| `code_check` | 可选 AST 检查器，支持 chaii_fast_tokenizer、random_erasing_order、cuda_memory_attribute |

制作入口校验字段、正则、id 唯一性，并验证错误正则和发现短语均命中来源 batch，且至少有一个共同失败节点。
语义判断由审阅后的定义表达；该环节负责检查证据并导出可加载的常量。

产物：

- `catalog.json`：评测环节直接加载的规则列表。
- `validation.json`：mining 路径、源 batch 路径、错误 / 短语支持数、匹配的 debug 证据。

## 3. 对一个 batch 应用 spec

```bash
python -m mle_policy.src.self_distillation.bug_memory.evaluate_batch \
  --batch data/augmented_mle_critic/raw_journal/wh/1120 \
  --specs tmp/exp/bug_memory_stages/specs_tgs/catalog.json \
  --response-mode thinking \
  --output-dir tmp/exp/bug_memory_stages/evaluation_1120
```

此入口根据 catalog 中的任务扫描目标 batch，对每个初始 draft 应用每个对应任务的 spec。
发现 batch 的标签仅记录来源；目标 batch 可以任意命名，目标 batch 中该错误出现 0 次也能正常统计。
所选 spec 的任务必须存在于目标 batch，否则报错。

指标：

- `root_observed_bug`：draft 自己的执行日志出现该错误，分母为有执行输出的 draft。
  程序可能先在别处报错，“未观测”表示该日志没有该错误。
- `descendant_debug_observed_bug`：后代 debug 至少一个父节点出现该错误，每个 draft 最多计一次。
- `thinking_explicit_identifier`、`thinking_including_description`、`final_code_explicit_identifier`：
  复用 CHAIi 的 think 拆分和代码块提取；注释、否定、错误示例也可能命中。
- `code_bug_pattern`、`code_fix_pattern`：检查 journal 实际执行的 code。
  CHAIi 复用 tokenizer 构造诊断；Dog 检查字面量 Compose 列表中的 ToTensor / RandomErasing 顺序；
  TFQA 检查 total_mem / total_memory 属性。TGS 运行时形状暂缺通用静态判定，保持缺失。

缺少 completion、执行日志或可解析代码时，相应指标保留缺失并从分母中排除。
未闭合 think 按思考统计，即使 interpreter 已抽取其中代码执行，也不算最终代码文本。

产物：

- `summary.json`：单 batch 各 spec 的比例、Wilson 95% 区间、step 1 子集、variant / journal 分组、覆盖信息。
- `samples.jsonl`：逐 draft / bug 的判定、源文件行号、异常、debug 摘录。
- `catalog.json`：本次实际使用的规则快照。
- `report.md`：单 batch 阅读表格。

## Python 组合方式

```python
from pathlib import Path
from mle_policy.src.self_distillation.bug_memory.constants import load_specs
from mle_policy.src.self_distillation.bug_memory.evaluate_batch import evaluate_batch

result = evaluate_batch(
    Path("data/augmented_mle_critic/raw_journal/wh/1120"),
    load_specs("tmp/exp/bug_memory_stages/specs_tgs/catalog.json"),
    Path("tmp/exp/my_evaluation"),
)
```

`mine_batch()`、`make_specs()` 同样可以独立调用，见各入口的函数参数。
输出目录均要求新目录，避免覆盖已审阅的产物。跨 batch 比较可由调用者按自己的实验顺序读取多个 `summary.json`。

使用上面三个环节各自的模块入口运行。旧 catalog 的 `baseline_batch` 字段已改为来源含义的
`discovery_batch`；历史报告保留在 tmp/exp，重新使用规则时通过制作入口导出新 catalog。

```bash
PYTHONPATH="$PWD/src:$PWD" pytest -q src/mle_policy/test/test_bug_memory.py \
  src/mle_policy/test/test_chaii_test.py src/mle_policy/test/test_chaii_inspect.py \
  src/mle_policy/test/test_chaii_journals.py
```

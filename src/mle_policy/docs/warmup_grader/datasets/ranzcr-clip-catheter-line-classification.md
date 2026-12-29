# RANZCR CLiP warmup 转化与审查记录

## 状态与依据

2026-12-29：已实现转换器与机制测试，已生成本机 `v1` 数据版本，并完成真实 `WarmupGrader` 评分验证（sample、完美预测与乱序提交）。源数据为现有 `data/mlebench/ranzcr-clip-catheter-line-classification/prepared/public`。

上游依据：`src/dojo/tasks/mlebench/mle-bench/mlebench/competitions/ranzcr-clip-catheter-line-classification/` 下的 `prepare.py`、`grade.py`、`classes.py`、`config.yaml` 以及 `mlebench/competitions/utils.py::prepare_for_auroc_metric`。转换实现：`src/dojo/tasks/mlebench/warmup/converters/ranzcr.py::convert_ranzcr`。

## 原始准备与当前文件排列

上游以 `random_state=0` 按行切 10% 测试集（未按 `PatientID` 分组，原训练 3,202 名患者与原测试 1,472 名患者中有 1,419 名重叠）。

| 文件 | 排列与含义 |
| --- | --- |
| `public/train/<StudyInstanceUID>.jpg` | 27,074 张胸片训练图 |
| `public/test/<StudyInstanceUID>.jpg` | 3,009 张胸片测试图 |
| `public/train.csv` | 13 列：`StudyInstanceUID`、9 个评分目标列、`CVC - Normal`、`Swan Ganz Catheter Present`、`PatientID` |
| `public/train_annotations.csv` | `StudyInstanceUID,label,data`，共 16,261 行导管折线标注，覆盖 8,205 张训练图 |
| `public/sample_submission.csv` | 10 列：`StudyInstanceUID` + 9 个 `CLASSES`，全为 0 |
| `private/test.csv` | 原测试答案，保留与 `train.csv` 相同的 13 列 |

上游 `classes.py` 定义的评分目标只有 9 列（不含 `CVC - Normal` 和 `Swan Ganz Catheter Present`），`sample_submission.csv` 和 `grade.py` 均以此 9 列为准。

## 转换实现与本机 v1

目标规模 `min(500, ceil(0.2 * 3009)) = 500`。抽样按完整 `PatientID` 分组，避免同一患者跨剩余训练与 warmup 泄漏：

1. 校验 `train.csv`、`train_annotations.csv`、`sample_submission.csv` 的 ID 集合、列集合与 `train/`、`test/` 下 `.jpg` 文件一一对应，`PatientID` 非空，9 个目标列为 `{0, 1}`。
2. 按排序后的 `PatientID` 聚组并用固定 `seed` 打乱；先按训练正例从稀到密顺序确保 9 个评分列在 warmup 中同时包含正负样本（满足 `roc_auc_score` 定义），再依次纳入剩余能完整放下的患者组，直到满 500 张图。
3. 多线程复制图片到新版本目录，将选中训练图移入 `public/test/`；从新 `train.csv` 与 `train_annotations.csv` 删除选中 `StudyInstanceUID`；选中记录写入私有 `warmup_answers.csv`；`sample_submission.csv` 追加 500 行全 0 占位预测。

本机 `v1`（`seed=0`，版本 `921ad11288bd46e9ca3e298c3725cfea0b38873f83715c22213590ebc9d21a54`）：
- 原训练 27,074 -> 新训练 26,574；原测试 3,009 -> 新测试 3,509；warmup 500 张（60 名独立患者，与剩余训练零重叠）。
- 从 `train_annotations.csv` 移除 343 条对应标注行。
- 9 个评分目标的 warmup 正例数：`ETT - Abnormal: 1`，`ETT - Borderline: 23`，`ETT - Normal: 146`，`NGT - Abnormal: 11`，`NGT - Borderline: 7`，`NGT - Incompletely Imaged: 38`，`NGT - Normal: 80`，`CVC - Abnormal: 49`，`CVC - Borderline: 115`。

## 评测逻辑

外层按 `StudyInstanceUID` 校验非空、唯一且恰好覆盖原测试与 warmup 全集，拆成两块后分别调用原 grader。

原 `grade.py` 检查 9 个 `CLASSES` 列存在且行数匹配；逐列调用 `prepare_for_auroc_metric`（校验数值类型、范围在 `[0, 1]`、按 `StudyInstanceUID` 排序对齐）计算 `roc_auc_score`，再对 9 列等权平均，越大越好。

## 风险与验证

- `ETT - Abnormal` 极度稀缺（原训练仅 76/27,074，原测试仅 3/3,009，本机 v1 warmup 仅 1 例），单样本排序变化会显著影响该列 AUROC，进而拉动 9 列均值约 1/9 的波动；`warmup` 分数适合排查列名、sigmoid 概率范围、`StudyInstanceUID` 对齐和推理链路问题，方案排序继续以脚本 CV 为准。
- `train_annotations.csv` 必须同步剔除 warmup 的 `StudyInstanceUID`，否则导管折线标注会直接泄漏标签。
- 预测值必须落在 `[0, 1]`（例如经 sigmoid），直接输出 logits 会触发 `InvalidSubmissionError`。
- 机制测试（`tests/test_mlebench_warmup.py`）覆盖原目录不变、患者不重叠、标注移除、图片移动、原测试分数保持、完美预测、乱序/非法 ID、越界概率与报告覆盖。
- 真实 `v1` 校验通过：全 0 的 `sample_submission.csv` 原测试与 warmup 均得 `0.5`；完美预测及乱序完美预测均得 `1.0`。

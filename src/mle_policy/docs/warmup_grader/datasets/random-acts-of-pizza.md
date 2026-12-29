# Random Acts of Pizza warmup 转化与审查记录

## 状态与依据

2026-12-29：已实现转换器与机制测试，已生成本机 `v1` 数据版本，并完成真实 `WarmupGrader` 评分验证（sample、完美预测与乱序提交）。源数据为现有 `data/mlebench/random-acts-of-pizza/prepared/public`。

上游依据：`src/dojo/tasks/mlebench/mle-bench/mlebench/competitions/random-acts-of-pizza/` 下的 `prepare.py`、`grade.py`、`config.yaml` 以及 `mlebench/competitions/utils.py::prepare_for_auroc_metric`。转换实现：`src/dojo/tasks/mlebench/warmup/converters/pizza.py::convert_pizza`。

## 原始准备与当前文件排列

上游以原测试占比从 `train.json` 随机切分（`random_state=0`），将测试记录投影为原 `test.json` 的 17 个字段以去掉标签和事后检索字段。

| 文件 | 排列与含义 |
| --- | --- |
| `public/train.json`、`public/train/train.json` | 2,878 条 JSON 记录，每条 32 个字段（含目标 `requester_received_pizza` 及 14 个事后检索/编辑字段）；两份文件字节一致 |
| `public/test.json`、`public/test/test.json` | 1,162 条 JSON 记录，每条 17 个输入字段；两份文件字节一致 |
| `public/sampleSubmission.csv` | `request_id,requester_received_pizza`，1,162 行全 0（注意文件名是驼峰 `sampleSubmission.csv`） |
| `private/test.csv` | `request_id,requester_received_pizza`，1,162 行 `0/1` 整数标签 |

所有训练记录的 `request_id` 与 `requester_username` 均唯一，且与原测试无重叠。

## 转换实现与本机 v1

目标规模 `min(500, ceil(0.2 * 1162)) = 233`。

1. 校验 `train.json` 与 `train/train.json`、`test.json` 与 `test/test.json` 一致，校验字段集合一致且测试字段为训练字段的严格无标签子集，校验 `request_id` 唯一、互斥且与 `sampleSubmission.csv` 对齐。
2. 以单条请求为样本，按二分类目标 `requester_received_pizza` 分层平衡抽样 233 条，确保正负类同时存在。
3. 从新 `train.json` 删除选中记录；将选中记录严格投影为 17 个测试字段追加到新 `test.json`；同步写入 `train/train.json` 与 `test/test.json`（若源目录存在 `.zip` 压缩包也会基于新 JSON 重新打包）。
4. 选中样本的 `request_id` 和 `0/1` 标签写入私有 `warmup_answers.csv`；`sampleSubmission.csv` 追加 233 行全 0 占位预测。

本机 `v1`（`seed=0`，版本 `44063c1aba97b8bfad80091cf0d592659bd2ae741eff06a5e5fcfcd325bcb1c2`）：
- 原训练 2,878 -> 新训练 2,645；原测试 1,162 -> 新测试 1,395；warmup 233 条。
- warmup 标签分布：`0: 175`，`1: 58`（正例率 24.89%，与原训练 715/2,878 = 24.84% 一致）。

## 评测逻辑

外层按 `request_id` 校验非空、唯一且恰好覆盖原测试与 warmup 全集，拆成两块后分别调用原 grader；sample 摘要校验读取上游 `competition.sample_submission.name`（即 `sampleSubmission.csv`）。

原 `grade.py` 调用 `prepare_for_auroc_metric`（检查列存在、行数一致、数值型、值在 `[0, 1]`、按 `request_id` 排序对齐），计算二分类 `roc_auc_score`，越大越好。

## 风险与验证

- 公开目录同时存在 `train.json` 和 `train/train.json`（以及 `test.json` 和 `test/test.json`），转换器已同步更新两份副本，避免旧副本泄漏 warmup 标签。
- 训练记录包含 15 个仅在训练集出现的字段（含 `requester_received_pizza`、`request_text`、`requester_user_flair` 及 `*_at_retrieval`），投影到 17 个测试字段后全部移除。上游原测试集本身保留了 `giver_username_if_known`（原测试有 79/1,162 非 `N/A`，原训练有 208/2,878 非 `N/A`），转换器沿用上游 17 字段定义保持分布一致。
- 预测值需在 `[0, 1]` 范围内，越界值或非数值会被上游拒绝。
- 机制测试（`tests/test_mlebench_warmup.py`）覆盖原目录不变、双副本同步、15 个训练独有字段清除、原测试分数保持、完美预测、乱序/非法 ID、越界概率与报告覆盖。
- 真实 `v1` 校验通过：全 0 的 `sampleSubmission.csv` 原测试与 warmup 均得 `0.5`；完美预测及乱序完美预测均得 `1.0`。

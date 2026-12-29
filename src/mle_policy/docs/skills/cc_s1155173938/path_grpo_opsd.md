---
name: path-grpo-opsd
description: 用搜索路径构建离线 GRPO 样本和 OPSD 经验，启动、续跑或排查两张 H200 上的每日训练。通用操作继承全流程详版。
---

# Path 版 GRPO → hindsight → OPSD

这是 [自动训练全流程](automated_grpo_opsd_pipeline.md) 的简版。环境准备、资源检查、监控和归档沿用详版；使用下面的入口替换详版的数据构建和启动步骤。两阶段训练分别使用 **离线 GRPO，KL 正则系数 0.01** 和 **基础 OPSD，`teacher_mix_coef=0.025`**。后者表示带经验学生的对数概率占 2.5%，带经验底模占 97.5%。

Path 的 GRPO 和 OPSD 都用 batch 64、学习率 `1.4e-5`。OPSD 用混合系数 `0.025`。完整流程和续跑都在 `root_path/pipeline.sh` 中覆盖基础脚本的默认值（batch 128，学习率 `2e-5`，混合系数 `0.01`）。

## 两份数据怎么变了

- **GRPO**：从 journal 重建根节点到各次尝试的搜索路径。同一任务跨机器、跨起始提示合为一组，用验证分估计节点价值，给每条父子边分配优势。标准化后的优势写入 `dataset/training.jsonl`，转成 `parquet/train.parquet`，只训练不验证。
- **OPSD**：用同一批路径和同一个 `PATH_BETA`，按指数奖励给价值高于父节点的终点分配配额。单 episode 和跨 episode 共享配额，统一提炼决策、证据、实现指南和避坑建议。学生读区间起点的原始提示，教师额外读经验。候选条数为 GRPO 训练行数的一半向下取整，长度过滤后按实际保留量训练。详见 [路径经验构建](../../data/hindsight/path/README.md)。

## 启动

双 PRO 6000 节点在仓库根目录直接运行，输入、输出和日志使用 `/research/d2/gds/zzchen2` 下的绝对路径。首次从底模训练时把第二个参数写成 `""`。续跑时保留 `MLE_MACHINE=pro6000`。默认 `h200` 沿用 Slurm 环境。

```bash
MLE_MACHINE=pro6000 bash src/mle_policy/scripts/workflow/grpo_opsd/root_path/pipeline.sh \
    "$input" "$adapter" "$output" "$log" "$scratch"
```

`root_path/pipeline.sh` 直接调用 `mle_policy.src.data.path.to_training` 和 `mle_policy.src.data.path_opsd.build_dataset`，两者共用按距离衰减的虚拟根价值。默认 Chaii、TGS、AI4Code 用 β=1，Dog 用 β=2。路径内从末尾向根选择起点，优先保留较晚的决策。生成后检查 `path_opsd_data/pairs.sampling.json` 的 `endpoint_quotas` 和 `endpoint_rows`；统计根节点起点占比时，在 `pairs.jsonl` 中比较 `span[0] == path[0]`。

`GRPO_MIN_ROWS` 默认 128。在 `prepare_data` 启动命令前加 `GRPO_MIN_ROWS=512`，将长度过滤后的 GRPO 训练集补到至少 512 行。超过下限时保留全部样本。`status.md` 和 `parquet.log` 记录补齐前的 `original_rows`、下限 `min_rows` 和补齐后的 `train_rows`。OPSD 预算取 `train_rows` 的一半向下取整，续跑直接复用已有 Parquet。

在已分配两张空闲 H200 的计算节点、仓库根目录执行。入口负责启动本机数据环境和训练容器。首轮第二个参数传空字符串，后续轮次传上一轮完整的 `opsd/lora_adapter`。

```bash
RAW="$PWD/data/augmented_mle_critic/raw_journal/bf16/1209"
OUT="$PWD/outputs/bf16_chaii/day0_path"
LOG="$PWD/logs/mle_policy/bf16_pipeline/1209_path"
mkdir -p "$LOG"
START_STAGE=prepare_data bash src/mle_policy/scripts/workflow/grpo_opsd/root_path/pipeline.sh \
  "$RAW" '' "$OUT" "$LOG" /auxstore/cse/ssd/s1155173938 >> "$LOG/pipeline.log" 2>&1
```

## 脚本分工与排障

脚本在 `src/mle_policy/scripts/workflow/grpo_opsd/`。先看 `LOG/status.md` 最后一条阶段记录和 `scratch` 目录，再按阶段查日志。

| 阶段 | 脚本负责什么 | 优先检查 |
|---|---|---|
| 入口 | `run.sh`、`pipeline.sh` 用于上一版流程。Path 直接运行 `root_path/pipeline.sh`，由它选阶段、组织根组、计算优势和抽样参数。 | `pipeline.log`、`data.log`、`dataset/sweep.json` |
| GRPO | `common.sh` 的 `preflight` 检查 GPU、模型、输出目录和容器挂载；`train_grpo` 转 Parquet、启动训练并导出 `OUT/basic/lora_adapter`。`check_artifacts.py` 检查数据和权重。 | `parquet.log`、`grpo_launcher.log`、`export_basic.log` |
| 经验 | `generate_hindsight` 按双卡拓扑启动单个双卡服务或两个单卡服务和路由器，生成 `path_opsd_data/pairs.jsonl`，关服务后由 `filter_hindsight` 过滤。 | `hindsight*.log`、`pairs.sampling.json`、`filter.log`、`train.report.json` |
| OPSD 与发布 | `train_opsd_and_package` 加载本轮 GRPO 权重，训练后核对最后步数，合并并导出完整 adapter。裁剪部署版后先写临时包，解压校验通过再改名。 | `opsd_launcher.log`、`export_opsd.log`、`package.sha256` |

## 选择起点

把启动命令中的 `START_STAGE` 换成下表的值。选择起点只跳过前面的阶段，后续阶段会自动执行到发布。未设置时默认为 `prepare_data`。

| 起点 | 需要的输入 | 本次执行 |
|---|---|---|
| `prepare_data` | 原始 journal、新的 `OUT` 和 `LOG`，可选上一轮 adapter | 构建数据、训练 GRPO 并导出 → hindsight → OPSD → 发布 |
| `hindsight` | 本轮 `OUT/basic/lora_adapter`、`LOG/dataset/{groups,samples}.jsonl` 和 `LOG/parquet/train.parquet` | 重新抽路径、提炼并过滤经验 → OPSD → 发布 |
| `opsd` | 本轮 `OUT/basic/lora_adapter` 和过滤好的 `LOG/path_opsd_data/train.jsonl` | 从 GRPO 权重重新训练 OPSD → 发布 |

续跑沿用同一轮的 `RAW`、`OUT`、`LOG`，要求 `OUT/opsd` 尚不存在。重新提炼经验时保持 `PATH_BETA` 和抽样参数一致。直接查 `LOG/grpo.log` 和 `LOG/opsd.log` 中的 `actor/kl_loss` 查看各步 KL。

训练期间的逐步指标在节点 `scratch/opsd/metrics.jsonl`，完成后复制到 `LOG/opsd_metrics.jsonl`。发布后运行 `sha256sum -c "$LOG/package.sha256"`，部署包是 `OUT/opsd/lora_adapter_vllm.tar.gz`。

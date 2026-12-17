---
name: dynamic-kl-path-opsd
description: Build root-path training data and run or monitor the two-H200 dynamic-KL offline policy and path-selected OPSD workflow.
---

# 根路径数据与动态 KL 训练

## 在当前 GPU 节点启动

在已经分配两张空闲 H200 的计算节点上，直接用当前 SSH shell，不再套 `srun`。先用 `squeue -j "$SLURM_JOB_ID"` 确认 allocation，用 `nvidia-smi` 确认两卡空闲和驱动正常。入口会用本机 `aira-dojo` 环境构建数据，并自行启动 Singularity 容器（带 `--nv`）；无需预先进入容器。它把 `src/verl` 挂到 `/workspace/verl`，把节点 SSD 挂到 `/tmp`。底模默认取 `transformerscache/hub/models--Qwen--Qwen3.8-27B` 缓存的快照，也可以用 `MODEL_PATH` 指定容器可见的本地模型目录。

以 Chaii day0 为例，在仓库根目录运行以下命令。第二个位置参数 `''` 表示从底模新建 LoRA；后续轮次换成上一轮的 `opsd/lora_adapter`（未裁剪版本），底模路径不变。每轮用新的 `OUT` 和 `LOG`，这样根组、Parquet、训练数据和 checkpoint 不会串轮。

```bash
#PREVIOUS_LOG="$PWD/data/augmented_mle_critic/raw_journal/bf16/1209"
RAW="$PWD/data/augmented_mle_critic/raw_journal/bf16/1209"
OUT="$PWD/outputs/bf16_chaii/day0"
LOG="$PWD/logs/mle_policy/bf16_pipeline/1209"
SCRATCH=/auxstore/cse/ssd/s1155173938
mkdir -p "$LOG"
GRPO_KL_TARGET=0.05 OPSD_KL_TARGET=0.05 \
  bash src/mle_policy/scripts/workflow/grpo_opsd/root_path/pipeline.sh \
  "$RAW" '' "$OUT" "$LOG" "$SCRATCH" > "$LOG/pipeline.log" 2>&1
```

每阶段训练结束后，`LOG/coefficients.json` 记录最后一步的 `actor/kl_coef` 和 `opsd/teacher_mix_coef`。后续轮次在启动命令前设置 `PREVIOUS_LOG=/上一轮的日志目录`，并传入对应的上一轮 adapter。两阶段各自继承末值，漂移 EMA 从新轮次重新统计。首轮不设置 `PREVIOUS_LOG`。

## 阶段、输入和产物

同一任务的全部路径共用一个组，`group_id` 直接取任务名。不同机器和起始 prompt 的路径一起计算优势，GRPO 和 OPSD 共用这一分组。

每个 `improve` 区间的提炼请求都包含区间起点的完整原 prompt，用于提供任务描述、约束和已有代码；同一份原 prompt 也用于配对训练行。

Hindsight 启动前检查双卡拓扑。无 NVLink 时各卡启动一个 TP=1 副本（端口 8000、8001，各最多 16 个序列），复用旧流程的 `mle_policy.src.data.hindsight.router` 在本机 7999 端口按在途请求数分发；客户端总并发仍为 32。有 NVLink 时沿用单实例 TP=2，监听 8000。副本日志为 `hindsight_server_0.log`、`hindsight_server_1.log`，router 日志为 `hindsight_router.log`；单实例日志为 `hindsight_server.log`。

1. **根组与路径优势**：从原始 journal 重建 `LOG/dataset/{groups,samples}.jsonl`，用同一 β 计算验证分映射、节点价值和边优势，导出带优势的 `training.jsonl`（advantage 做样本级零均值、单位标准差缩放），再读取它和 `groups.jsonl` 生成 `sweep.json` 的路径加权指标。OPSD 抽样仍按同一 β 重新分配未缩放的边优势，也读取同一批根组和同一 β。
2. **离线 GRPO**：把 `training.jsonl` 转为 `LOG/parquet/train.parquet`，用记录中的 prompt、回答和优势更新 LoRA。根路径流程只导出训练集，关闭验证。最后一个 checkpoint 合并并导出到 `OUT/basic/lora_adapter`。
3. **路径经验提炼**：按上面的拓扑规则在同一节点启动 vLLM。把路径上带符号的优势相加，其正部归一化为概率，每批可放回抽 32 条路径。`debug` 从实际失败到成功修复提炼，与相邻 episode 的 `improve` 并行；更长区间用本次抽样的两个重叠子区间经验和终点代码合并。同一路径抽到两次就并行生成两套经验。经验只给教师，学生用起点原 prompt。按 GRPO `train.parquet` 行数的一半（向下取整）生成经验后关 vLLM，再按师生输入长度过滤；用 `train.jsonl` 实际保留的行训练，不补抽。`PATH_OPSD_SEED` 默认 0；先看 `LOG/path_opsd_data/pairs.sampling.json`，确实过于集中再设 `PATH_OPSD_MAX_DRAWS` 限制单路径抽中次数。
4. **OPSD 与发布**：加载 `OUT/basic/lora_adapter` 初始化学生，用带经验的教师指导学生当前采样的回答。训练后导出完整 adapter 到 `OUT/opsd/lora_adapter`，裁剪出 `OUT/opsd/lora_adapter_vllm` 用于搜索部署，并打包成 `OUT/opsd/lora_adapter_vllm.tar.gz`。流程会解包检查权重并将 SHA-256 写入 `LOG/package.sha256`。

### 小数据轮次

长度过滤后不足 640 行时，保留 `parquet/train.unique.parquet`，按种子 0 均匀复制、随机补余数并打乱到 640 行。`source_sample_id` 保留来源，`sample_id` 唯一，复制统计见 `parquet/expansion.json`。空集报错。batch 64 时为 10 步，OPSD 据此生成 320 条候选。

`dataset/sweep.json` 的 `top_scores.metric` 给出验证分排名水位，`training` 记录当前 `training.jsonl` 的路径加权指标。要比较其他 β，用 `to_training --beta` 导出对应 `training.jsonl` 后再跑 `root_paths`。

## 超参和跨轮调整

| 参数 | 首轮设置与理由 |
|---|---|
| `PATH_BETA` | 按 `groups.jsonl` 中的任务名默认选 Chaii=2、TGS=2、Dog=4。优先让路径正权重加权的验证分接近当批可打分路径的 Top 20% 等权平均，同时检查权重有没有集中到极少数路径。换一轮数据可复查水位和集中度，不必为单纯推高加权分而增大 β。显式设置 `PATH_BETA` 可覆盖默认值。 |
| `GRPO_KL_TARGET` / `OPSD_KL_TARGET` | 首轮均为 0.05；分阶段记录、分阶段调。相同漂移下，提高目标会减弱底模拉回力度。 |
| `DYNAMIC_KL_SMOOTHING` / `DYNAMIC_KL_GAIN` | 专用 launcher 默认 0.4 / 0.075。前者为本批观测在 EMA 中的权重，后者控制单步系数的调整幅度。短轮用这组值比旧的 0.2 / 0.05 响应更快。 |
| GRPO KL / OPSD `TEACHER_MIX_COEF` | GRPO 的显式 KL 系数初值 0.01；OPSD 的带经验教师中，当前 actor 份额从 0.95 起步（底模份额 0.05），以减轻底模回拉，控制器调的是与它互补的底模份额。OPSD 额外的固定 KL loss 默认关闭。 |
| Batch、学习率与 LoRA | 两阶段外层 batch 默认 64、每卡 micro-batch 2、学习率 `1.4e-5`、1 epoch；LoRA rank 128、alpha 256。外层 batch 较小给控制器更多反馈机会，低学习率减小每步位移。训练步数按整 batch 取整，小于一个默认 batch 时脚本会缩小 batch。 |

候选 KL 目标阶梯：`0.05 → 0.08 → 0.11 → 0.15 → 0.19 → 0.23 → 0.27 → 0.30`。一轮指收集数据、训练 adapter、再搜索；轮内目标不变，脚本不会自动升档。每轮最多升一档，前提是系数没有持续贴边、同预算搜索没退步，且 OPSD 后之前修好的问题没有复发。信号不足就先保留当前目标；0.30 是试探的上限，不是两阶段都必须达到的指标。

## 监督与续跑

先看 `LOG/status.md` 确认当前阶段、预计步数和 SSD 工作目录。长训练可按 step 预计耗时拉长检查间隔，用 `nvidia-smi`、checkpoint 写入和训练日志交叉确认进展。训练 launcher 日志也保留逐步摘要，即使离线 W&B 写入失败，也可以直接查：

```bash
rg 'step:[0-9]+ - .*dynamic_kl/coefficient' "$LOG/grpo_launcher.log" | tail -n 3
rg 'step:[0-9]+ - .*opsd/controller_kl_ema' "$LOG/opsd_launcher.log" | tail -n 3
```

GRPO 看批次漂移 `dynamic_kl/drift`、滑动平均 `dynamic_kl/ema` 和实际入 loss 的 `actor/kl_coef`；OPSD 看 `opsd/controller_kl_ema` 和 `opsd/teacher_mix_coef`。两种漂移采样口径不同，分别与各自目标比较。控制器还没跟上、系数持续贴边和搜索效果变差是三件不同的事；换档要结合后续搜索结果。

若 GRPO adapter 已导出、OPSD 尚未导出，使用原命令并加 `START_STAGE=hindsight` 可跳过 GRPO。保留相同输入、β、`LOG` 和 `OUT`，复用本次的根组和 GRPO adapter；经验从头生成。换流程、原始数据或 β 时重新建数据并使用全新的日志目录。

## 每次运行必须归档

每次流程结束后，在清理临时日志和节点 SSD 前，把本次运行归档到 `logs/mle_policy/bf16_pipeline/<原始 journal 日期>/`。例如输入是 `bf16/1209`，归档就是 `logs/mle_policy/bf16_pipeline/1209/`。同一天独立重跑时加任务名或运行编号后缀，保留旧档；用 `START_STAGE` 续跑则沿用本次运行的归档。失败或中断也要保存已有产物，并记录最后完成的阶段和退出状态。

- **运行记录**：保留 `status.md`、各阶段日志和两阶段逐步指标；用 `summary.json` 记录底模及起始 adapter、实际超参、样本数、训练步数和结果。归档前脱敏日志里的服务密钥。
- **中间数据**：保存 `dataset/`（包括 β 统计）、`parquet/` 和 `path_opsd_data/`，保留各阶段报告，便于追溯样本筛选和训练输入。
- **启动与发布**：保存实际启动参数和命令、工作流与训练脚本快照、仓库提交号。最终 LoRA 留在 `OUT`，归档记录其路径和 `package.sha256`；成功的运行在归档后复核部署包校验值。

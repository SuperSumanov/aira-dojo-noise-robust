# 路径 OPSD：从已走过的路径提炼捷径

历史搜索往往先走弯路，再找到能跑通或验证分更高的实现。路径 OPSD 把其中可复用的排错办法和改进步骤提炼成经验。训练时，学生只看搜索当时的原始 prompt，生成自己的回答；教师多看一段经验，对学生生成的同一份回答提供 token 级指导。历史终点代码用于**提炼经验**，不作为学生需要照抄的答案。整条路径的验证分决定抽样倾向；路径一旦抽中，其 `improve` 区间不再额外做父、子、孙比分筛选，也不要求区间内逐步涨分。

## 1. 从根组到加权路径抽样

输入是路径数据构建产出的 `groups.jsonl` 和 `samples.jsonl`，以及它们指向的原始 journal。一个 episode 是一次 `draft` 或 `improve` 尝试及其后续修复；一条路径是从根出发到某个可打分终点的有序 episode 列表。`groups.jsonl` 按根组织候选路径，每个成员有 `episode_ids` 和终点 `metric`；`samples.jsonl` 则提供各 episode 的原始消息、节点编号和 `source_journal`。单独搬走这两个 JSONL 而没有原始 journal，仍无法提炼经验：代码和执行反馈是从 journal 读取的。

[`experience.py` 的 `collect()`](../../../../src/data/path_opsd/experience.py) 先用 `episode_id` 索引样本，再逐根组调用离线训练的 [`assign_credit()`](../../../../src/data/path/to_training.py)。它在组内按 β 将验证分映射为均值为 1 的终点奖励，用经过该 episode 的候选终点奖励均值作为节点价值，用子价值减父价值作为带符号的边优势。整条路径先把带符号的优势相加，再取正部；所有根组剩下的路径一起抽样：

$$
P(\pi)=\frac{[\sum_{e\in\pi} A(e)]_+}{\sum_{\pi'}[\sum_{e\in\pi'} A(e)]_+}.
$$

路径净优势等于终点 episode 的价值减去空根的价值 1，中间的价值差相消。比如两条路径的边优势分别是 `(+0.6, −0.2)` 和 `(+0.3, −0.5)`，只有第一条以权重 `0.4` 入池。代码用 `random.choices(..., weights=...)` 直接消费正权重，无需先存一列概率。没有正权路径时，生成器报错；β 的选择参见[调参记录](../../../analysis/adv/BETA_CHOICE.md)。

[`build_dataset.py` 的 `sample_rows()`](../../../../src/data/path_opsd/build_dataset.py) 每批抽最多 **32 次**，默认可放回；`draw_index` 标识一次抽样，不标识一条唯一路径。每次抽中都展开并发起新的模型请求，同一批抽中同一路径两次，就总结两套经验。`--max-path-draws` 是可选的单路径抽样上限；达到后从候选池移除该路径。批内按抽样顺序读取结果，每条路径的候选行用同一个 seeded RNG 打乱后收录，收够 `--target-rows` 即停止。只有一个 episode 且没产出 debug 经验的路径会退出后续抽样池；如果候选耗尽仍达不到生成目标，直接报错。这里的停止条件针对**过滤前**的行数，训练长度过滤后不会再抽。

## 2. 每次抽样如何生成经验

**Debug：每次抽中路径时，每个 episode 至多生成一条。** [`candidates()`](../../../../src/data/path_opsd/experience.py) 只选成功的终点 `debug`，要求它唯一的父节点失败且在同一 episode 的样本中。[`extract_hint()`](../../../../src/data/hindsight/regenerate.py) 使用 episode 起始 `draft` 或 `improve` 的原 prompt、完整轨迹和最终代码。训练行的 `prompt`、`source_sample_id`、`node_step` 和 `operator` 都指向起点，`experience_kind` 为 `debug`。

**Improve：从区间起点直接走到区间终点。** [`experience.py`](../../../../src/data/path_opsd/experience.py) 的 `intervals()` 枚举所有连续区间，长度从 2 开始。以 `e1 → e2 → e3 → e4` 为例：

| 请求 | 提炼模型的输入 | 产出训练行配对的原 prompt |
|---|---|---|
| `h12`、`h23`、`h34` | `extract_hint()` 读取起点原 prompt、两个 episode 的完整轨迹和后者的终点代码 | 分别取 `e1`、`e2`、`e3` 的起始 `draft` 或 `improve` |
| `h123`、`h234` | 各自的起点原 prompt，加 `h12 + h23` 或 `h23 + h34`，再给各自终点 `e3` 或 `e4` 的代码 | 分别取 `e1`、`e2` 的起始 prompt |
| `h1234` | `e1` 的起点原 prompt、`h123 + h234` 和 `e4` 的终点代码 | 取 `e1` 的起始 prompt |

相邻两个 episode 走[通用 hindsight 提炼](../hindsight.md)：`extract_hint("improve", ...)` 使用起点的 `draft` 或 `improve` 原 prompt 和两条轨迹。路径抽样决定哪些区间参与提炼，这里没有调用 `improve_evidence()` 做三代分数筛选。三个及以上 episode 才走 `shortcut_messages()` → `extract_shortcut()`，以起点原 prompt 为 `start_prompt`。训练行的 `prompt` 保留起点原输入，`hindsight_context` 保存提炼结果。

较长区间不重新发送整段搜索历史。模型把两个重叠区间的建议与终点实现核对，保留能直接采用的实现选择、坑点和检查办法。每个区间各自出行，所以长度为 $n$ 的路径有 $n(n-1)/2$ 条 `improve` 经验，另加符合条件的 `debug` 请求；抽样概率是**路径**层面的，不等于训练行所占比例。仅对三个及以上 episode 的区间，提炼返回 `{"hint":"..."}`；`extract_shortcut()` 遇到推理耗尽而正文为空时，关闭 thinking 再请求一次。它不把空建议当训练行，也不会因此重跑整轮。

### 并发边界与性能检查

- `sample_rows()` 用 `asyncio.gather()` 同时展开一批抽样；重复路径没有合并，也没有经验缓存或从旧输出恢复的逻辑。`build()` 复用的是 journal 索引和模型客户端，不是模型回答。
- `candidates()` 先列出每条经验的起点、区间及依赖。`generate_path_hints()` 再用 `TaskGroup` 提交该次抽样的所有任务。`debug` 与所有相邻区间 `improve` 立即就绪，互不等待；`h123` 只等待本次抽样的 `h12` 和 `h23`，不等 `h34`，也不等任何 `debug`。`intervals()` 的层序用于建立依赖和保持输出顺序，不是层间屏障。
- 所有客户端共用一个 `asyncio.Semaphore`；`--concurrency 32` 限制客户端同时执行的请求。全流程双卡无 NVLink 时走 router，每卡一个 TP=1 副本，各最多 16 个序列；单实例最多 32 个序列。上限不代表两卡始终有 32 个请求在解码。当前还有**批间屏障**：整批展开完成后才抽下一批；最后一批也可能生成比实际收录更多的经验。
- 用 `hindsight_server.log` 或两个 `hindsight_server_*.log` 看 `Running`、`Waiting` 和生成吞吐，用 `hindsight.log` 的 `Generated ... hints` 看单位时间完成的提炼次数，并检查空正文重试。双副本时也可查 router 的 `/health` 看两边的在途请求数。`Running` 长时间低、`Waiting` 为 0，先查客户端供给或批尾长请求；不要仅凭 GPU 功率判断。相比单看 token/s，单位时间生成的可用经验和最终保留的训练行更接近实际成本。

## 3. 分步运行和检查产物

### 生成 `pairs.jsonl`

在仓库根目录的 `aira-dojo` 环境中运行。假设 `LOG` 指向本次日志目录，`LOG/dataset` 已有根组产物，原始 journal 可读，模型服务已经在本机监听且客户端凭据已配置。单独运行这个入口不会启动或关闭模型服务：

```bash
PYTHONPATH=src python -m mle_policy.src.data.path_opsd.build_dataset \
  --path-dataset "$LOG/dataset" --output "$LOG/path_opsd_data/pairs.jsonl" \
  --target-rows 425 --beta 2 --seed 0 --concurrency 32 \
  --base-url http://127.0.0.1:8000/v1 --model-id qwen3.8-27b
```

`--target-rows` 是过滤前的行数预算。全流程入口取离线 GRPO 训练行数的一半，向下取整；例如 850 行对应 425 行。`pairs.jsonl` 在整轮生成完成后写出。提前中断时，日志里的已完成计数不代表有可用的 JSONL。每行是一条经验与一个原 prompt 的配对，例如（ID 和内容缩写）：

```json
{"draw_index":7,"path":["e1","e2","e3","e4"],"experience_kind":"improve","span":["e1","e2","e3"],"operator":"draft","node_step":12,"source_sample_id":"s12","source_journal":"/data/run/journal.jsonl","hint_id":"h7-123","sample_id":"row-42","hint_model":"qwen3.8-27b","prompt":[{"role":"user","content":"原始任务输入"}],"hindsight_context":"构建数据集前先检查 tokenizer 是否支持所需偏移。"}
```

`path` 是抽中的整条路径；`span` 对 `improve` 是 episode ID 序列，对 `debug` 是整个 episode 的有序 step 编号。`source_sample_id` 指回用于训练的原 prompt，`hint_id` 和 `sample_id` 区分生成记录和训练行。`pairs.sampling.json` 的 `paths[].draws` 统计抽中次数（包括最后一批已抽中但未收录的路径），`paths[].rows` 统计实际写入的行，`distinct_hints` 统计不同 ID，不衡量文本或语义多样性。

### 过滤 `pairs.jsonl`，得到 `train.jsonl`

在训练容器内执行；`LOG` 和 `MODEL_PATH` 必须是容器可见的路径。`MODEL_PATH` 指向与训练一致的底模 tokenizer：

```bash
cd /workspace/verl
python -m my_recipes.mle_opsd.filter_dataset \
  --input "$LOG/path_opsd_data/pairs.jsonl" \
  --output "$LOG/path_opsd_data/train.jsonl" --model-path "$MODEL_PATH" \
  --max-prompt-length 24566 --teacher-max-prompt-length 24566 \
  --max-response-length 32768 --max-length 57334 \
  --enable-thinking true --reasoning-effort medium
```

[`filter_dataset.py`](../../../../../verl/my_recipes/mle_opsd/filter_dataset.py) 对学生的原 prompt 和教师的带经验 prompt 分别套用训练的 chat template 后数 token。任一 prompt 超过 24,566，或加上预留响应长度 32,768 后超过 57,334，就删除整行；保留的行内容不变。`train.report.json` 记录输入与保留行数、各类超限计数和被删样本的 ID。比如 850 行过滤后余 810 行，训练就以 810 行为输入；全删则报错。**不补抽、不重生成，也不为了对齐 GRPO 行数截取合格数据。**

### 接入训练和归档

[`root_path/pipeline.sh`](../../../../scripts/workflow/grpo_opsd/root_path/pipeline.sh) 读取 `LOG/parquet/train.parquet` 计算半量预算，并调用 [`common.sh`](../../../../scripts/workflow/grpo_opsd/common.sh)：`generate_hindsight()` 启动本机 vLLM、执行一次生成、关闭服务；`train_opsd_and_package()` 执行一次流程级过滤，读取 `train.jsonl` 的实际行数，加载 `OUT/basic/lora_adapter` 启动 OPSD。默认 batch 为 64，例如 425 行全保留对应 6 个完整 batch。训练 recipe 在启动 Ray 前还会按最终 Hydra 配置对输入做长度复核；这一步不调用经验生成。训练完成后导出 `OUT/opsd/lora_adapter` 和部署用压缩包。

完整命令、训练超参和每轮归档约定见[全流程 skill](../../../skills/cc_s1155173938/dynamic_kl_path_opsd.md)。已有 GRPO adapter 时，`START_STAGE=hindsight` 跳过 GRPO，从头生成本次经验；用新目录做独立对照时，将原先的 `dataset/`、`parquet/` 和 `basic/` 作为起点，不复制旧经验产物。

## 4. Chaii 1209：半量样本统计

这次以 β=2、seed=0 从 113 条正权重路径中有放回抽样，不设单路径抽样上限。共抽 64 次，涉及 36 条不同路径；提炼调用完成 685 次，按生成预算导出 425 行。长度过滤后全部保留，包括 312 行 `improve` 和 113 行 `debug`。最终训练集来自其中 44 次抽样、29 条路径。原始统计见 `logs/mle_policy/bf16_pipeline/1209/path_opsd_data/pairs.sampling.json` 和 `train.report.json`。

| 统计对象 | 不同项数 | 最大单项占比 | 前 5 项占比 | 前 10 项占比 |
|---|---:|---:|---:|---:|
| 抽中路径（以 64 次抽样为分母） | 36 | 9.4%（6 次） | 35.9% | 51.6% |
| 贡献训练行的路径（以下以 425 行为分母） | 29 | 10.8%（46 行） | 42.6% | 70.6% |
| 原始样本 ID | 89 | 6.8%（29 行） | 25.2% | 39.8% |
| 经验文本（去首尾空白） | 425 | 0.2%（1 行） | 1.2% | 2.4% |

425 个训练行 ID、经验 ID 和 `(原始样本 ID, 经验文本)` 对均唯一。文本精确不重复不等于经验语义不同，同一个起点仍可被多个区间反复使用。前 10 条路径贡献了 70.6% 的训练行，而按抽中次数排序的前 10 条路径占 51.6% 的抽样；长路径一次可贡献更多区间，末批又只取到行数预算为止，所以两列各自排序，不能拿差值直接归因于抽样权重。没有单条路径占据大多数行，本轮保留无上限设置；评估覆盖时同时看路径和原始样本 ID，而不只看经验文本去重。

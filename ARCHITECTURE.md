# 架构与接口

## 一次运行如何闭合

`demo.py` 是命令行入口，`workflow.run_stage` 也是 Python 入口。这里的
`purpose="qualification"` 仅复用两窗驱动和流式验证分支，不签发任何资格。

1. `workflow` 对输出目录加单写锁，将配置、解释器版本、包内 Python 文件摘要、适配器身份和两类种子绑定到 origin。
   `search.Session.start` 初始化项目、冻结父稿、调用 `Backend.fit`，将训练回执而非候选自报结果写入上下文。
2. `Session.workspace` 在每个编辑窗给模型传最新工作区版本、最近回执、当前最佳和剩余时间。
   `action27.dispatch` 严格识别一个完整 JSON 动作；不会从长文本里猜测内嵌命令。
   无效动作不会触发工具，重复错误压缩为可核验的拒绝历史。
3. `Project.tool` 在操作前后核对两种身份：工作文件树，以及含 Git 内容的全树。
   `LocalBox` 使用无启动脚本的 Bash 和隔离环境，只执行 `COMMANDS` 中的整条字面命令。
   独立 Git 库以 blob 和 `refs/workspace/parent` 保存初稿，不写提交或依赖 Git index。
   文件工具仅支持平铺的 `.py/.json/.md/.txt`，上限 64 KiB，插入行号从 0 起，替换要求唯一匹配。
4. 只有 `{"tool":"train_eval","args":{}}` 会提交子稿。`ledger.snapshot` 保存包括未跟踪文件的完整树；
   静态依赖摘要不是实际行为证明。入口 `solution.py` 的字节摘要必须与父稿及已提交子稿不同。
   `delivery57.prove` 验证生成、快照、训练三条相邻事件和回执。更高的有效分数才替换原选，同分保先。
5. 第一次子稿反馈后，第二窗第一次生成请求 Compact。与正常生成使用同一个 actor，但阶段、动作结构和输出上限不同。
   `{"tool":"compact","args":{"summary":"..."}}` 是模型侧动作，不允许用空摘要或宿主截断代替。
   保留原始系统消息、预览和新交接，宿主独立重建最新/最佳回执。相同状态下新长度必须严格小于旧长度和触发阈值。
   这是一次受控的首次反馈触发，不是自然长上下文压力测试。
6. `Rehearsal` 在接受 Compact 时写 `pause.json` 并退出。`resume` 重建 Session，
   从第一个请求开始重算每项操作的键、种子和上下文；已提交的操作只读返回体。越过检查点后才允许真实后继操作。
   `stream` 验证紧随其后的上下文、直接反馈事件、分段和训练凭据，再逐调用导出。`verify` 不能补写缺失操作。

每个 `Tape.effect` 都先落意图，再落返回体，最后写绑定前两者摘要与完成时刻的确认记录。
只有三者齐全且链连续才能回放。新请求时限取原绝对截止与单次上限中更早者，迟到成绩不进入选择。
工作区、Git、快照、回执或导出有漂移就停止。仅支持明确的 Compact 检查点恢复，不支持任意崩溃续跑。
摘要可以检测意外漂移，不等于签名或抵御同权限攻击者的安全边界。

## 模型接入

默认 `fixture.RuleActor` 依据工具观察和训练回执生成下一动作；它不伪造工具结果、拟合分数或 log-prob。
模型接口在 `bindings.Service`，不会自行启动服务或发起网络连接。调用者可在自己的可信隔离环境内实现本地传输对象，
把同一身份的适配器传给所有阶段。以下仅为接线示意，包内没有模型、传输实现或训练权限：

```python
from bindings import Service
from workflow import run_stage

def exercise(root, local_transport):
    actor = Service(local_transport)
    for stage in ("start", "resume", "verify"):
        report = run_stage(root, stage, actor=actor)
    return report
```

- 对象提供稳定的非敏感 `identity`、`model=search.LIMITS["model"]`、`adapter=None`，
  并由调用方实际证明 `local_only`、`ids_verified`、`medium_verified`。这些布尔声明本身不构成证明。
- `post(route, body, seconds)` 接受 `/tokenize`（返回 `tokens,count`）和 `/v1/completions`。
  后者须返回 `id,model,usage,choices`；唯一 choice 包含 `prompt_token_ids,token_ids,text,finish_reason`，
  可选逐回答 token 的 `logprobs.token_logprobs`。模板及服务须支持 `action27.envelope` 的结构化约束和思考结束边界。
  超时时抛 `toolbox.Deadline` 并由 `aborted_and_drained()` 确认取消。未确认时停止。
- `Service.generate` 对普通动作与 Compact 都要求真实 prompt 回显、阶段约束及 token 数匹配。
  CPU 测试仅覆盖内存协议替身；不代表验证过真实推理服务。更换模型、模板或分词器需重新适配这些检查。

## 训练回执

传 `trainer=...` 给 `run_stage` 可替换 `training.PolynomialFit`。对象有稳定 `identity`，
实现 `train_eval(tree, ticket, seconds) -> dict`。`tree` 是冻结目录，约定只读；
`ticket` 绑定 `ordinal,program,seed,context,workspace,git`。`seconds` 是剩余预算，不是新的时间窗。

本例只接受特征函数的有限 AST 结构，不导入或执行候选 Python。使用固定种子生成 96 个拟合点和 41 个可见评估点，
目标为 `0.7 - 1.2x + 1.8x²`；批梯度下降从零开始，分数为 `round(2000/(1+MSE))/2000`。
父稿仅常数项，两次显式提交分别加入线性、平方项。笔记保留但不影响拟合。配置文件参与拟合。

成功回执必须给出 `status="ok"`、`drained=True`、`trained=True`、正整数 `observed_optimizer_steps`、
匹配的 `ordinal,program,seed,snapshot`、`units`（0–2000 的整数）、`artifact,prediction` 摘要及可见 `feedback`。
不得把未开训、未排空或基础设施故障填成成功回执。此两窗流程要求两次实际开训；本例遇到不支持的特征声明直接停止。
扩展到不可信代码时，需要另设隔离执行、只读挂载、外部评估、数据访问与进程清理；本包没有这些生产能力。

## GRPO / OPSD 只读接线

```python
from bridge import checked_views, grpo_inputs, opsd_inputs

for call in checked_views("../example-run", targets={"train_eval", "compact"}):
    student = grpo_inputs(call)
    # 仅演示长度对齐。这里不是教师提示或分数。
    aligned = opsd_inputs(call, teacher_prompt_ids=[1, 2],
                          teacher_response_ids=call["response_ids"])
    assert aligned["student_ids"] == student["input_ids"]
    assert not any(student["loss_mask"][:len(call["prompt_ids"])])
```

- 每条记录是一次调用，不拼接跨 Compact 的回答。`uid` 定位轨迹与调用，`segment_id` 是上下文段；
  `direct_feedback_event` 是请求已经看到的最近一次训练事件，**不是**本次动作产生的未来奖励。
- 原始 `generation_mask` 只记录生成来源。`response_mask` 长度为回答长度，`loss_mask` 与未填充
  `prompt_ids + response_ids` 对齐。所有提示、历史回答、工具输出、宿主反馈、重新注入的摘要都是零。
  `targets` 默认空集，可分别打开 `bash`、`text_editor`、`train_eval`、`compact`。
  选中的是本次生成的完整回答（含可能的思考段），不是工具返回；不支持按回答内部字段精细切分。
- 迟到、截断、无效动作和未接受的 Compact 不作为目标。OPSD 的教师可有不同长度的前缀，
  但回答 ID 必须完全相同；教师前缀不会进入学生输入。下游自行处理 padding、因果移位和分词器一致性。
- 不推断组、奖励、路径信用、优势、教师分或缺失的行为概率。这里只演示掩码和事件对齐，并非可直接开训的训练集。

# v61 来源、差异与验证

基准：运行清单 SHA-256 `dd259d8dc4e56f63e0a683e078c74668eb7032fde050a7ca1f3206f1c35ce69f`。
本目录是从两个逻辑模块抽取的自有代码子集，**不是**原 204 项运行环境、原 128 个顶层 Python 文件的镜像，
也不能用作资格迁移证明。`SOURCES.csv` 列出全部 22 个 Python 文件和 2 个配置/依赖文件的本地摘要。
其中的相对位置只描述 v61 清单逻辑项，不表示需要相同的目录布局。文档和来源表本身不参与运行。

| 关系 | 文件 | 保留或改变的内容 |
| --- | --- | --- |
| exact · 7 | `ledger`、`dependencies` | 原子落盘、全树扫描、静态依赖与快照 |
| | `action27`、`offline_contract`、`scoped_format` | 动作、约束、回显、拒绝历史与阶段校验 |
| | `durable`、`stream` | Tape 操作链、时限语义、逐次调用、Compact 证据、导出和回读 |
| adapted · 6 | `search` | 保留 Session 主循环、显式提交、严格缩短、超时与保先；只开放两窗 Workspace，换合成任务提示，模拟调用另标身份 |
| | `qualification`、`delivery57` | 提取暂停/恢复、提交和回执检查，去掉生产准入、调度证明、真实任务和其他实验臂；另绑定快照和 Git |
| | `bindings` | 保留 Project 与 Service 主体，改为本地 Git、快照、可注入生成器和训练器，去掉上游求解器与站点实现 |
| | `budget34`、`phase_schema` | 只留下父稿 5400 秒、子稿 600 秒两个资格上限；以标准库实现当前封闭动作 schema 子集，不是通用 JSON Schema |
| new · 11 | `workflow`、`demo`、`fixture`、`training`、`toolbox`、`bridge`、`source` | 本地驱动、入口、规则生成、训练、有限工具、掩码和兼容导入；与旧文件同名不表示复用 |
| | `test_core`、`test_workflow`、`config.example.json`、`requirements.txt` | 合成回归、配置和环境说明 |

`exact` 指文件字节相同，**不**表示依赖、提示、工具权限、评分或整个程序与 v61 等价。
原始上游固定版本为 `c9d909d5ef31e421a365a0b321dfbad7d7e43cb5`（仅作依赖来源识别）。
本地入口不导入该版本或它的配置；不随包分发上游代码、改编自上游的原编辑器、模型服务或第三方二进制。
本地工具是独立实现，不支持任意 Bash、包安装、Git 提交/回滚或生产隔离。未包含调度、签发、容量监控、
执行授权、账户配置、真实任务输入、候选、模型回复、日志、运行回执、预测、标签或权重。
无需读取原仓库。源码中的动作样例、测试输入和任务均为合成用途。

## 可复核的 CPU 验证

在 Windows、CPython 3.13.4、Git 2.47.1.windows.1、GNU Bash 5.2.37(1)-release 下，
只复制来源表中的 24 个文件到独立目录，逐个比对摘要后执行。无网络、无 GPU、无真实模型。
从该目录运行（输出目录必须不存在）：

```sh
python -B -m unittest discover -s . -v
python -B demo.py run --root ../example-run
python -B bridge.py --root ../example-run --target train_eval --target compact
python -B demo.py start --root ../split-run --config config.example.json
python -B demo.py resume --root ../split-run
python -B demo.py verify --root ../split-run
```

- 20/20 测试通过。含拒绝不完整动作、时限边界、无确认意图、未缩短摘要、重复稿、Git/文件/快照/导出漂移、
  不重发已完成调用、模型协议替身与 OPSD 回答对齐。
- 一键与三进程示例各自完成 48 个操作、10 条导出、2 个上下文段。父稿和两稿各 80 次梯度更新；
  默认可见合成分数依次为 0.5445、0.7505、0.9985。最后选中序号 2。这不是基准任务测量或收益证据。
- 首次反馈触发的 Compact 在相同状态下从 3371 缩到 2339 个模拟字节单位，暂停游标 27，恢复后首次生成事件 29。
  实际长度可能随工具文本和时间位数变化。每次独立回放均与对应导出的 tip 和 chain 一致。
- 指定掩码只打开两次显式提交和一次被接受的 Compact；不训练策略，不生成教师分数或优势。
  其他操作系统、真实推理服务、非合成任务、长时运行均未在此验证。

原 v61 的 WQ 通过的是工程资格，两份子稿均已训练，按时有效成绩 0/2。
原 W24 已因基础设施中断而失败，不能把未确认动作当成已完成动作。此包不含该运行的任何前缀，
不提供续接、补分或重放入口。正式控制链修复与验证独立于本包，本包不能说明它的上线状态。

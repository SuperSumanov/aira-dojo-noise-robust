# Workspace Research Agent · v61 本地衍生版

[只读投影 1.2 / 1.3](PROJECTION.md) 用合成记录检验提交归属、压缩后可见性和导出位置。独立烟测仅需三个 Python 文件，默认工作流保持原样。

[重试事件 1.1 与 v73 并发等待](ATTEMPTS.md) 提供合成事件关联、反馈可见性和单次限时汇合测试。两者独立于默认流程，未做现场验证。

新增 [v73 可移植控制检查](CONTROLS_V73.md)。使用标准库与自造输入，独立检查期限、双向活性、写入预留和原选去重。原 v61 示例保持原样。

一次看完 **编辑 → 显式提交 → 训练回执 → Compact → 重启 → 再提交 → 回放**。
默认示例在 CPU 上真的调用 Bash、Git、文件编辑器和数值训练器。生成动作与摘要的是规则模拟器，
没有加载语言模型，也不访问网络、GPU 或外部数据。这里的分数只用于检查合成闭环。

## 五分钟运行

需要 Python 3.12+、Git 和 Bash。Windows 使用标准 Git for Windows 布局；Linux 需要
`git` 和 `bash` 在 PATH 中。没有第三方 Python 包，不用安装模型服务或克隆其他项目。
请把本目录放在可写的父目录下，在 **本目录内** 打开终端，选择一个从未使用过的同级输出目录：

```sh
python -B demo.py run --root ../example-run
python -B bridge.py --root ../example-run --target train_eval --target compact
python -B -m unittest discover -s . -v
```

`run` 顺序创建三个独立会话，打印 `paused`、`exported`、`verified`。如需验证真正跨进程重启，
改用下面三次调用（用新的目录名）。暂停期间同一台机器不要重启、改源码、碰运行目录或换解释器；
第二个编辑窗的 900 秒从 Compact 之前就开始计时，退出进程不会停表。

```sh
python -B demo.py start --root ../split-run --config config.example.json
python -B demo.py resume --root ../split-run
python -B demo.py verify --root ../split-run
```

- 第一次只完成父稿与子稿 1 的训练，生成并严格缩短上下文后落盘暂停。
- 第二次重建会话，核验原工作区和 Git 状态。新动作从读取父稿、查看笔记开始，随后修改并显式提交子稿 2。
- 第三次只回放已确认操作并校验导出；`tip` 与 `chain` 应与第二次相同，不重新训练或生成。
  不同运行含时钟数据，链摘要不应拿来跨运行比较。

## 看哪些输出

| 相对输出目录 | 用途 |
| --- | --- |
| `work/` | 持久项目：特征函数、配置、笔记、独立 Git 库 |
| `snapshots/<摘要>/` | 多文件冻结树和清单，包含未跟踪文件，不含 Git 内部文件 |
| `fits/<序号>/ticket.json` | 训练输入绑定；0 为父稿，1、2 为显式提交 |
| `tape/` | 每个操作的意图、返回体、确认记录；训练回执在对应事件的 body 中 |
| `pause.json`、`qualification.prefix.json` | 恢复点和两窗闭合记录；不是正式准入凭据 |
| `export/` | 逐调用记录、链摘要、Compact 前后长度与后继事件 |

`bridge.py` 只打印掩码长度，不输出提示或回答。省略 `--target` 时训练目标全关。
规则模拟器的一个 ID 是一个 UTF-8 字节，不是语言模型 token。`training_ready=false` 始终保留。
**只分享源码目录**；不要发布运行输出，即使目录或文件名带有 `safe`。

## 如何修改

配置模板只接受 `seed`、`fit_seed` 和训练设置 `epochs`（1–500）、`lr`（0–0.25，左开）。
示例保持父稿与两次子稿使用同一拟合种子。生成规则不采样；会记录每次调用的派生种子。
要接入模型、替换训练回执适配器或使用 GRPO / OPSD 掩码，见[架构与接口](ARCHITECTURE.md)。
复现环境、文件来源和边界见[版本差异](V61_DIFF.md)及[来源清单](SOURCES.csv)。

本地工具只开放有限命令和扁平文件，**不是安全沙箱**。只在可信目录运行，不能把任意模型代码、
外部轨迹或真实数据接进来直接执行。出现不完整意图、版本漂移、超时或损坏时停止；不要修补回执或重放未知动作。
用新目录重做合成示例，不要复用旧目录。

## 这不是正式实验包

原 v61 的 **WQ 工程资格已通过**：两份显式提交都实际进入训练，但都超过资格时限，按时有效成绩 **0/2**。
原 **W24 因基础设施中断，FAILED、clean=false**，没有全天结论。控制链修复不在此包，
本例未验证该修复、真实模型行为、集群隔离或研究收益，也不继承任何执行权限。

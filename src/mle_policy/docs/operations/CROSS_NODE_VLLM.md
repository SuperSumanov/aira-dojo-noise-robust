# 不固定 GPU 节点之间访问 vLLM

每次抢到的节点可能不同，先测试实际的“客户端 → 服务端”方向。直连成功就使用服务端主机名；直连失败时，尝试让两端主动 SSH 到固定登录节点，在那里中转。中转成功后，客户端统一使用本机地址，换 GPU 节点时重建

**严重问题**：一些ssh转发总会无征兆卡死，目前没有找到具体原因或解决方法。一个解决办法是起多个转发通道，每个gpu节点用独立的通道，不要全部积压在一个端口上。

## 1. 节点访问策略的实测差异

2026-11-22 13:18（集群时间，UTC+8），用同一个 Unix 用户 `zzchen2` 分别申请三个节点的 allocation，在各节点宿主机启动 Python HTTP 服务，统一监听 `0.0.0.0:8000`。逐一测试六个跨节点方向：

| 请求来源 | 目标 gpu1 | 目标 gpu35 | 目标 projgpu36 |
| --- | --- | --- | --- |
| gpu1 | 本机 HTTP 200 | HTTP 200 | 连接被拒绝 |
| gpu35 | 连接被拒绝 | 本机 HTTP 200 | 连接被拒绝 |
| projgpu36 | 连接被拒绝 | HTTP 200 | 本机 HTTP 200 |

请求均绕过 HTTP 代理；核对网卡地址并改用 IP 重试，结果相同：

- `gpu1`：`137.189.88.48`。
- `gpu35`：`137.189.88.82`。
- `projgpu36`：`137.189.88.185`。

三个节点通过各自的网卡 IP 访问本机服务都返回 HTTP 200。`gpu35` 的 8000 端口能接受另外两台的连接，`gpu1` 和 `projgpu36` 的 8000 端口则拒绝另外两台的连接。表现符合不同节点有不同入站访问策略的情况，具体过滤规则尚未定位。**同账号也会失败，连通性需要按方向测试。**

此前还验证过 `projgpu36 → gpu35` 的容器内 HTTP 服务，返回 HTTP 200；访问其他账号的 `gpu3:8000` 和 `projgpu8:8000` 则被拒绝。这些结果是当时节点和端口的实测记录，后续换节点时重新检查。

### 登录节点中转测试

随后选择不能互访的 `gpu1` 和 `projgpu36`，在 `gpu1:8000` 启动临时 HTTP 服务，再次确认 `projgpu36` 直连失败。

两端分别向 `zzchen2@linux3.cse.cuhk.edu.hk` 发起 SSH，尝试服务端的 `-R` 和客户端的 `-L` 转发：

- 两端都成功连接登录节点的 22 端口，并通过已有主机密钥校验。
- 两端的现有公钥都未获接受，服务端提供 `publickey,password` 认证方式。
- 测试使用 `BatchMode=yes`，在认证阶段退出，提示 `Permission denied (publickey,password)`。

因此，目前确认了两端到登录节点的 SSH 网络可达；**端到端转发仍需手动输入密码验证**，包括登录节点是否允许端口转发。操作见第 4 节。本轮和此前的临时测试服务、allocation 均已清理。

## 2. 申请节点并启动服务

从登录节点的两个终端分别申请服务端和客户端 allocation。下面按分区申请，由 Slurm 分配节点；CPU、GPU 数量和时限按实验调整。

服务端示例：

```bash
srun -c 32 --account gpu --qos csci5540 -p csci5540 \
  --gres=gpu:2 -w gpu35 --pty /bin/bash
```

客户端示例：

```bash
srun -c 6 -p gpu_24h --gres=gpu:1 --pty /bin/bash
```

两个 shell 中分别执行，记下实际节点名和 job ID，后面需要时可进入同一个 allocation：

```bash
hostname
echo "$SLURM_JOB_ID"
```

在服务端进入仓库根目录，沿用模型启动参数。这里让 vLLM 在后台运行，把当前 shell 留给 SSH 隧道：

```bash
cd /research/d2/gds/zzchen2/mle_project/aira-dojo-noise-robust

singularity exec --nv --cleanenv \
  --env VLLM_WORKER_MULTIPROC_METHOD=spawn \
  --env VLLM_CACHE_ROOT=/research/d2/gds/zzchen2/vllm_cache \
  --env TRITON_HOME=/research/d2/gds/zzchen2/triton_home \
  --env TORCH_HOME=/research/d2/gds/zzchen2/torchhome \
  --env HF_HOME=/research/d2/gds/zzchen2/transformerscache \
  --env HF_HUB_OFFLINE=1 \
  -B /research/d2/gds/zzchen2:/research/d2/gds/zzchen2 \
  build/vllm/vllm.sif \
  vllm serve cyankiwi/Qwen3.8-27B-AWQ-BF16-INT4 \
    --served-model-name qwen3.8-27b \
    --enable-lora \
    --max-lora-rank 128 \
    --lora-modules qwen3.8-27b-mle-lora=outputs/wh-dog-metric/lora_adapter_vllm \
    --host 0.0.0.0 \
    --port 8000 \
    --tensor-parallel-size 2 \
    --max-model-len 131072 \
    --gpu-memory-utilization 0.95 \
    --kv-cache-dtype fp8_e5m2 \
    --limit-mm-per-prompt '{"image":0,"video":0}' \
    --max-num-seqs 6 > vllm.log 2>&1 &
```

查看 `vllm.log`，待服务就绪后，在服务端检查：

```bash
curl --noproxy "*" --connect-timeout 5 --max-time 10 \
  http://127.0.0.1:8000/v1/models
```

## 3. 先测试当前节点能否直连

在客户端设置本次实际服务端的主机名，然后请求模型列表：

```bash
SERVER_NODE=填入服务端hostname输出
curl --noproxy "*" --connect-timeout 5 --max-time 10 \
  "http://${SERVER_NODE}:8000/v1/models"
```

返回模型列表时，客户端可使用 `http://服务端主机名:8000/v1`。本机服务正常、远端却连接失败时，继续搭建下面的 SSH 中转。

## 4. 通过固定登录节点中转

两端都主动连接同一台 `linux3.cse.cuhk.edu.hk`，GPU 节点之间无需直接建立连接。请求路径为：

```text
客户端应用
  → 客户端 127.0.0.1:8000
  → SSH -L → linux3 的 127.0.0.1:28000
  → SSH -R → 服务端 127.0.0.1:8000
  → vLLM
```

服务端和客户端都使用 `8000`，登录节点中转端口使用 `28000`。两端位于不同节点，同号端口互不冲突；客户端本机的 `8000` 需空闲。多个模型服务使用不同的中转端口；一个服务可以供多个客户端节点共用，每个客户端各建一条 `-L` 隧道。

### 4.1 服务端：把 vLLM 接到登录节点

在运行 vLLM 的服务端 allocation shell 中执行，按提示输入登录账号密码：

```bash
ssh -NT \
  -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=10 \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -R 127.0.0.1:28000:127.0.0.1:8000 \
  zzchen2@linux3.cse.cuhk.edu.hk
```

`-R` 在登录节点的回环地址监听 `28000`，收到请求后通过 SSH 送回服务端的 `8000`。认证成功后命令保持前台运行。

从另一个终端登录同一台登录节点，检查这一段：

```bash
ssh zzchen2@linux3.cse.cuhk.edu.hk \
  'curl --noproxy "*" --connect-timeout 5 --max-time 10 http://127.0.0.1:28000/v1/models'
```

返回模型列表后，再建立客户端隧道。

### 4.2 客户端：把中转端口接到本机

从登录节点的另一个终端进入已有的客户端 allocation，专门运行 SSH。把下面的值换成第 2 节记录的客户端 job ID：

```bash
CLIENT_JOB_ID=填入客户端jobID
srun --jobid="$CLIENT_JOB_ID" --gres=none --overcommit \
  -N 1 -n 1 -c 1 --pty /bin/bash
```

这是复用同一个 allocation 的额外 shell，只运行 SSH，应用仍在原来的 GPU shell 中启动。集群使用 Slurm 19.05.4，前面的测试已使用 `--gres=none --overcommit` 启动这种额外步骤；当前版本不支持 `--overlap`、`--exact`。

在这个额外 shell 中执行，再输入一次登录账号密码：

```bash
ssh -NT \
  -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=10 \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -L 127.0.0.1:8000:127.0.0.1:28000 \
  zzchen2@linux3.cse.cuhk.edu.hk
```

`-L` 在客户端监听 `8000`，通过 SSH 访问登录节点的 `28000`。这里也保持前台运行。

### 4.3 在同一个客户端 allocation 中运行应用

回到第 2 节申请客户端 allocation 时的原始 GPU shell，检查完整链路：

```bash
curl --noproxy "*" --connect-timeout 5 --max-time 15 \
  http://127.0.0.1:8000/v1/models
```

成功后，应用沿用现有的 `base_url=http://127.0.0.1:8000/v1`，无需额外覆盖配置。

若应用使用 HTTP 代理，把 `127.0.0.1,localhost` 加入其 `NO_PROXY` 和 `no_proxy`。应用在容器中运行时，还需在应用实际运行环境里执行一次上述 curl，确认可以访问宿主机的本地隧道端口。

换服务端节点时，在新服务端启动 vLLM 并重建 `-R`；换客户端节点时，在新客户端重建 `-L`。两段隧道始终使用同一台登录节点和相同的中转端口，客户端配置保持本机地址。

## 5. 检查和结束

按请求路径逐段检查：

| 执行位置 | 检查地址 | 检查内容 |
| --- | --- | --- |
| 服务端 | `127.0.0.1:8000/v1/models` | vLLM 就绪 |
| linux3 | `127.0.0.1:28000/v1/models` | 服务端的反向隧道正常 |
| 客户端 | `127.0.0.1:8000/v1/models` | 两段隧道正常 |

`ExitOnForwardFailure=yes` 会在监听端口建立失败时退出；最终目标能否响应仍以上述 curl 为准。

- `remote port forwarding failed`：检查登录节点的 `28000` 是否被占用。可换一个中转端口，同时修改两端命令中的 `28000`。
- `Address already in use`：用 `ss -ltn "sport = :8000"` 检查客户端的占用情况，确认用途后结束旧服务或旧隧道，再重建转发。若客户端与 vLLM 恰好在同一节点，直接使用本机服务即可。
- `administratively prohibited`：SSH 服务端限制了转发，需要管理员确认相应权限。
- SSH 认证失败：手动确认登录密码或可用的认证方式；首次连接时按集群提供的信息核对主机指纹。

两条 SSH 命令分别在对应终端按 Ctrl-C 结束。实验完成后结束 vLLM 并退出 allocation。SSH 心跳会在连接失效时让命令退出，后续由你重新建立隧道。

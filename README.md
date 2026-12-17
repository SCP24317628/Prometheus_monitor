# Prometheus + Grafana 推理监控

监控 SGLang Prefill / Decode 工作节点的推理性能、CPU、内存、GPU 和网络流量。可以在终端直接查看本机指标，也可以通过 Prometheus 汇总多台机器，在终端或 Grafana 中查看集群。

[安装与部署](INSTALL_QUICKSTART.md) · [指标目录](docs/METRICS_CATALOG.md) · [开发、镜像构建与发布](docs/DEVELOPMENT.md)

## 快速启动终端仪表盘

终端仪表盘需要 Python 3.10 或更高版本，以及支持 Python `curses` 的 UTF-8 交互式终端。建议使用至少 80 列 × 24 行的窗口，以及支持盲文字符的等宽字体。

### 安装 wheel

在安装包所在目录执行以下命令。版本号以实际文件名为准。本机监控和演示模式可离线安装，无需复制整个项目。

```bash
python3 -m pip install ./dashboard_tui-0.1.7-py3-none-any.whl
dashboard-tui --demo
dashboard-tui
```

如需连接 Prometheus，可直接安装带 `[prometheus]` 的同一个包，pip 会同时安装 PyYAML。请另行提供配置文件。

```bash
python3 -m pip install "./dashboard_tui-0.1.7-py3-none-any.whl[prometheus]"
dashboard-tui --config config/monitoring.local.yml --window 6h
```

### 从源码启动

终端仪表盘的代码集中在 [dashboard_tui/](dashboard_tui/) 目录。以下命令在项目根目录运行，也可以用 `python3 dashboard_tui/` 直接启动。

```bash
# 查看本机已运行的采集器
python3 -m dashboard_tui

# 没有采集器时，用模拟数据预览所有页面
python3 -m dashboard_tui --demo
```

**默认页直接显示 CPU、内存、GPU 和网络流量。** 仪表盘每 5 秒刷新一次，默认显示最近 5 分钟。按 `q` 退出。

### 选择数据源

| 启动方式 | 数据来源 | 可用数据 |
|---|---|---|
| 不传参数 | 本机 `127.0.0.1` 上的采集器 | 从启动时开始记录硬件和网络数据，最多保留最近 6 小时，退出后清空 |
| `--config <配置文件>` | 配置指定的 Prometheus | 多节点硬件、网络、SGLang 指标和历史曲线 |
| `--demo` | 内置模拟数据 | 离线预览多节点和推理曲线，状态栏显示 `DEMO` |

本机和演示模式只用 Python 标准库。三种模式都无需启动 Grafana。`--config` 和 `--demo` 不能同时使用。

**本机模式**直接读取以下端口的 `/metrics`，不会启动采集器。

| 采集器 | 端口 | 指标 |
|---|---|---|
| node_exporter | `9100` | CPU、内存、普通网卡及可用的 RDMA 端口 |
| MUSA exporter | `9500` | MUSA GPU 利用率、显存、温度和功耗 |
| NVIDIA SMI exporter | `9501` | NVIDIA GPU 利用率、显存、温度和功耗 |

本机 CPU 使用率和网络速率需要两次有效采样，通常在启动约 5 秒后显示。网络速率按相邻两次采样的字节差值和实际时间间隔计算。接口计数器重置或采集中断后，程序会重新采样。只安装了一种 GPU 采集器时，另一种显示 `DOWN` 不影响其余数据。

**Prometheus 模式**需要 PyYAML 和可访问的 Prometheus。已有本地配置时运行以下命令，首次配置见下方的[集群部署](#集群部署)。

```bash
python3 -m pip install -r requirements.txt
python3 -m dashboard_tui --config config/monitoring.local.yml --window 6h
```

仪表盘使用 `platform.public_host` 和 `platform.prometheus_port`（默认 `9090`）连接 Prometheus。启动和切换时间范围时使用 `query_range` 补取历史曲线，之后用 `query` 刷新当前值。界面刷新频率与 Prometheus 的抓取周期相互独立。

### 页面与快捷键

可用 `--view` 指定初始页面，用 `--window` 指定时间范围。例如，`python3 -m dashboard_tui --demo --view sglang --window 15m` 可预览最近 15 分钟的模拟推理曲线。

| 页面 | `--view` 取值 | 显示内容 |
|---|---|---|
| Hardware（默认） | `hardware` | 按节点显示 CPU、内存、每张 GPU 的利用率曲线，显存、温度、功耗，各接口的收发曲线和采集状态 |
| SGLang | `sglang` | 按节点和角色显示运行中请求数、排队请求数、生成吞吐量（tok/s），以及 TTFT、TPOT/ITL 和端到端平均延迟（ms） |
| Network | `network` | 单独查看和筛选 RDMA/InfiniBand 端口及普通网络接口，对比各节点的同名接口 |
| Summary | `summary` | 用进度条紧凑显示 CPU、内存、GPU 和显存使用率，列出各采集目标的状态 |

| 按键 | 操作 |
|---|---|
| `Tab` | 依次切换 Hardware、SGLang、Network、Summary |
| `←` / `→` | 在全部节点和单个节点之间循环切换 |
| `n` | 打开 Network，清除接口筛选，保留所选节点 |
| `[` / `]` | 在 Network 页切换网卡或 RDMA 端口 |
| `1` / `2` / `3` / `4` | 切换 `5m`（默认）、`15m`、`1h`、`6h` |
| `↑` / `↓`、`PgUp` / `PgDn`、`Home` | 逐行滚动、翻页、回到顶部 |
| `r` | 手动刷新 |
| `q` / `Esc` | 退出 |

### 如何读图

- 每个节点顶部的 **`Top` 接口**是当前 RX 与 TX 之和最高的单个接口。向下滚动到 GPU 面板之后，可分别查看每个 RDMA 端口和普通网卡的接收（RX）、发送（TX）曲线。单位按十进制自动换算，`MB/s` 表示每秒百万字节。Prometheus 模式使用最近 1 分钟的平均速率。
- **普通网卡列表**排除 `lo`、`veth*` 和 `docker*`，仍可能包含网桥、隧道或绑定接口。各接口独立展示，直接相加可能重复计算同一流量。
- **推理延迟曲线**上的每个点代表此前 5 分钟的平均值。查看真实数据需要 Prometheus 已抓取 SGLang 的 `/metrics`。如果服务未暴露 `inter_token_latency`，TPOT/ITL 会显示 `--`。具体指标和版本差异见[指标目录](docs/METRICS_CATALOG.md)。

### 数据缺失与故障排查

| 提示 | 含义和处理 |
|---|---|
| `--` / `No samples` | 当前读数缺失或所选时间段内没有样本。先等两次采样，再检查对应指标。已有历史曲线会保留在所选时间范围内 |
| `DOWN` / `ALL TARGETS DOWN` | 单个或全部目标抓取失败。检查采集器端口、网络连通性和 Prometheus 的 `/targets` 页面 |
| `COLLECT FAILED` | 采集器可以访问，但内部采集失败。检查 GPU 驱动、设备权限和采集器日志 |
| `OFFLINE` | 本机采集器均不可达，或首次连接数据源失败。按状态栏提示检查地址和端口 |
| `EMPTY` | 当前查询没有返回可显示的节点数据。检查 Prometheus 抓取配置 |
| `STALE` | 刷新失败，屏幕保留上次成功查询的数据。以状态栏的时间为准 |
| `History unavailable` | 历史查询失败，当前值仍可刷新。程序会在 30 秒后重试，也可按 `r` 提前重试 |

## 集群部署

标准部署由一个中心容器（Prometheus + Grafana）和每台机器上的一个节点容器（node_exporter + MUSA 或 NVIDIA 采集器）组成。中心直接抓取各节点和已运行的 SGLang 服务。

1. 在中心安装依赖。首次配置时从模板创建本地配置，已有配置会保留。

   ```bash
   python3 -m pip install -r requirements.txt
   cp -n config/monitoring.yml config/monitoring.local.yml
   ```

2. 编辑 `config/monitoring.local.yml`。在 `platform` 中填写中心地址，在 `nodes` 中填写节点地址和采集器开关，在 `services` 中登记每个 SGLang worker 的实际指标端口和 `prefill` / `decode` 角色。Router 默认不接入。MUSA MTDCGM 和 NVIDIA DCGM 默认关闭，启用前需满足宿主机依赖。

3. 校验并生成配置，查看 Grafana、Prometheus 和服务访问地址。

   ```bash
   python3 monitorctl.py --config config/monitoring.local.yml render
   python3 monitorctl.py --config config/monitoring.local.yml urls
   ```

4. 按[安装手册](INSTALL_QUICKSTART.md)加载镜像、启动中心和节点。启动后检查 Grafana、Prometheus 和已登记服务的健康端点。

   ```bash
   python3 monitorctl.py --config config/monitoring.local.yml status
   ```

`render`、`urls` 和 `status` 都会根据指定配置重新生成文件。中心使用 `monitoring/generated/prometheus.yml`，各节点使用对应的 `monitoring/generated/nodes/<节点名>.env`，访问地址保存在 `monitoring/generated/access.json`。省略 `--config` 时，`monitorctl.py` 使用示例配置 `config/monitoring-only.example.yml`。

本项目只采集 Prometheus 兼容指标，不启动或管理推理服务，不解析 SGLang 日志。SSH、ProxyJump、跳板机、VPN 和端口转发由部署环境负责。

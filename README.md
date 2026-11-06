# NetPicker — 多网卡应用启动器

把任意应用图标**拖拽**到网卡卡片上，点击图标即通过 [ForceBindIP](https://r1ch.net/projects/forcebindip) 以该网卡的 IP 启动应用，让它的流量走指定网卡上网。

![流量监控](docs/screenshot-monitor.png)

> 上图：点击「以太网 2」卡片筛选出该线路上的应用；`msedge.exe` 绑定的却是 vEthernet，被实时判定为「走错线」并置顶告警。


## 选型理由

本机工具链探测结果：

| 方案 | 状态 | 结论 |
| --- | --- | --- |
| C# .NET (WPF/WinForms) | 未检测到 dotnet SDK | ❌ 无法编译 |
| Node.js / Rust | 可用 | 拖拽原生文件与进程注入封装成本高 |
| **Python 3.12 + tkinterdnd2** | `C:\Python312` 已装齐 tkinter 8.6、tkinterdnd2 0.7.0、psutil、pywin32、pillow | ✅ **采用** |

选择 Python + tkinter 的原因：

- 旧项目 `ForceBindIP-GUI` 已验证 tkinterdnd2 的资源管理器拖拽在本机可用；
- pywin32 提供 COM 解析 `.lnk` 与 `ExtractIconEx` 提取 exe 图标，零额外编译；
- psutil + PowerShell `Get-NetAdapter` 组合可拿到网卡 GUID（稳定标识）、友好名称、IPv4 与连接状态；
- 开发态单入口 `main.py` 直接运行，无需构建步骤。

## 运行方式

- 双击 `run.bat`（无控制台窗口），或
- `C:\Python312\python.exe main.py`

依赖（本机均已安装）：`tkinterdnd2`、`psutil`、`pywin32`、`pillow`。

## 使用

1. 启动后自动枚举所有有 IPv4 的网卡，已连接的排在前面；
2. 从资源管理器把 `.exe` 或 `.lnk` 拖到某张网卡卡片上（或点卡片右下角 ＋）；
3. 点击卡片上的应用图标 → 以该网卡当前 IP 经 ForceBindIP 启动（自动按 PE 头选 32/64 位版 ForceBindIP，`.lnk` 自动解析出真实 exe 与参数）；
4. 右键图标可移除 / 打开文件位置；绑定关系存于 `%APPDATA%\NetPicker\config.json`，按网卡 GUID 为主键、按名称回退匹配。

## 流量监控（实时查看每个应用走哪条线）

点击右上角 **流量监控** 切换视图。采样只在监控视图打开时运行，切回启动器即停止（平时不占 CPU）。

- **网卡速率卡**：每张网卡显示实时下行/上行、本会话累计、连接数与 60 秒走势；右上角徽标区分**有线 / Wi-Fi / USB / 虚拟**。
  - **点击卡片**：只看经由该网卡的应用（已绑定的 + 当前连接走该网卡的），再次点击或点「✕」取消筛选；顶部统计同步显示「筛选 14 / 共 37 个应用」。
- **应用列表**：列出本机所有有网络活动的进程，显示归属线路、实时速率、会话累计、TCP/UDP 连接数、风险状态。
  - **左键**：打开连接明细。
  - **右键**：直接改绑网卡（列出所有网卡，当前绑定打 ✓，可「取消绑定」走默认线路）、查看明细、打开文件位置、复制连接信息。改绑会立即写入配置并同步启动器卡片，无需回启动器重新拖拽。
- **风险状态**（核心：判断"流量是否走错线"）：

  | 状态 | 含义 |
  | --- | --- |
  | 正常（实心绿） | 该应用全部连接的本地 IP 都属于绑定的网卡 |
  | 走错线（红） | 绑定了 A 网卡，却有连接从 B 网卡出口且**有真实流量**，页面顶部同时出现红色横幅 |
  | 疑似走错线（橙） | 存在其他网卡出口的连接，但当前没有字节流动（或权限不足无法确认流量） |
  | 仅 UDP · 无法验证（空心黄） | 只有 UDP 流量，Windows 不提供按进程的 UDP 字节统计，无法确认 |
  | 网卡无 IPv4 / 无法验证（空心黄） | 绑定网卡当前没有地址，或非管理员导致流量级验证不可用 |
  | 默认线路（空心灰） | 未绑定任何网卡，按系统默认路由走 |
  | 最近有活动（空心灰） | 20 秒内有过连接、当前已断开（避免短连接应用一闪而过） |
  | 未运行（灰） | 已绑定但当前没有任何网络活动 |

- 点击任意应用行可查看**连接明细**：本地 IP:端口 → 远端 IP:端口、协议、所属网卡、收发字节。
- 以管理员身份运行可启用连接级字节统计（TCP ESTATS）；非管理员仍能检测"走错线"（靠连接本地 IP 归属），但每应用速率显示 `—`，界面会明确提示降级。

### 监控的能/不能（诚实说明）

- **能**：按连接判断出口网卡（准确）、TCP 连接的收发字节、每网卡实时速率（系统计数器，绝对准确）、默认线路判定。
- **不能**：UDP 无按进程字节统计（只统计端点归属）；存活短于 1 秒且不再出现的连接可能只体现在网卡级总量；IPv6 连接不参与绑定语义（ForceBindIP 只绑 IPv4）。会话累计从监控启动/连接建立起算，不是应用历史总量。

## 文件结构

```
NetPicker/
├── main.py        # 入口（DPI 感知 + 异常兜底）
├── app.py         # 主窗口、网卡卡片、拖拽/启动/增删逻辑
├── adapters.py    # 网卡枚举（PowerShell Get-NetAdapter + psutil）
├── launcher.py    # .lnk 解析、PE 位数判断、ForceBindIP 调用
├── storage.py     # config.json 持久化（GUID 主键 + 名称回退）
├── icons.py       # exe 图标提取（ExtractIconEx），首字母色块兜底
├── theme.py       # 深色主题常量（含监控配色/风险状态色）
├── monitor/
│   ├── estats.py  # iphlpapi ctypes：TCP ESTATS 字节 + 路由/网卡索引
│   ├── sampler.py # 1 秒采样线程、不可变快照、风险判定
│   └── ui.py      # 监控视图（网卡速率卡、应用列表、告警、连接明细）
├── docs/          # 监控模块设计文档与图表
├── tests/         # 90 项单测 + 33 项界面冒烟
├── assets/        # ForceBindIP.exe / ForceBindIP64.exe / BindIP*.dll / FBI.ico
└── run.bat        # 一键启动
```

## 已知限制

- ForceBindIP 注入部分程序（受保护进程、某些游戏反作弊、UWP 应用）会失败，失败时请以管理员身份运行 NetPicker 后重试；
- IP 变化（DHCP）无需担心：每次点击启动前都会实时重查该网卡的 IPv4；
- 仅支持 Windows，需要 `powershell`（获取网卡 GUID，缺失时回退按名称标识）；
- 标题栏为系统默认样式（tkinter 限制），卡片区域为自绘深色圆角风格。

## 第三方组件

- [`ForceBindIP`](https://r1ch.net/projects/forcebindip) © r1ch.net，freeware，按原样随本项目分发于 `assets/`，用于把目标进程的 socket 绑定到指定网卡 IP；版权与授权归原作者，如不希望随仓库分发请自行删除该目录并从官网下载。
- 图标、网卡枚举依赖：`psutil`、`pywin32`、`pillow`、`tkinterdnd2`（均为各自许可证）。

## 许可证

本项目代码采用 MIT 许可证，详见 `LICENSE`（如有）。第三方组件遵循其自身许可证。

# NetPicker WFP 方案落地清单

> 状态：已确认方向（2026-12-11）
> 目标：将“按应用选网卡/出口”的执行层从用户态 hack（ForceBindIP 注入 / SOCKS 代理 / 事后监控）迁移到 **Windows Filtering Platform (WFP) 内核 callout**，实现可控、可诊断、可回滚的应用分流。

## 0. 背景与现状（为什么要换）

当前项目（`D:\software\NetPicker`）的现实瓶颈：

- Windows 没有原生“按应用选择网卡”的稳定 API；现有实现只能绕路。
- `ForceBindIP` 注入：仅覆盖部分 WinSock IPv4；bind 失败可能回退默认路由；子进程/服务/UWP/部分游戏覆盖不足。
- `relay.py` + 启动参数代理：仅对支持 `--proxy-server` 的 Chromium 类较有效；仅 SOCKS5 CONNECT/IPv4，UDP/QUIC/IPv6 不覆盖。
- `family_sentinel` / `monitor/judge()`：事后告警，不能强制分流。

结论：要支持**游戏 + UWP + 子进程 + UDP/IPv6**，必须进入内核执行层；WFP bind-redirect 是最贴合“选出口网卡”的路线。

---

## 1. 范围定义

### MVP（先做成）
- Windows 10/11 x64。
- 按应用规则把 **TCP/UDP 出站** 固定到指定物理网卡。
- 规则匹配：`exe 路径（AppID）`；进程名仅用于展示，不作为内核唯一键。
- 网卡选择：按 `InterfaceLuid/IfIndex` 绑定到该网卡当前主 IPv4（必要时 IPv6）。
- 生效方式：对新建连接/新 bind 生效；已存在连接提示“需重启应用”。
- 失败策略：规则可配置 `strict`（失败即阻断）/`compat`（失败回退系统默认）。
- 可观测：命中次数、最近命中进程、当前源 IP、失败原因、驱动/服务状态。

### V1（MVP 后）
- UWP（`PACKAGE_ID` / Package Family Name）匹配。
- 子进程/应用族继承策略（同目录/同签名子进程，谨慎启用）。
- 网卡变更（DHCP/漫游/禁用）自动重算源地址。
- 配置持久化、导入导出、诊断包（日志+规则+网卡快照）。

### 明确不做（先不承诺）
- 按每个 socket 动态智能选路/测速。
- VPN/隧道场景全兼容（先做冲突检测与告警）。
- 内核里做 DNS/内容识别。
- 反作弊游戏“保证可用”（以实测白名单/黑名单与支持等级声明为准）。

---

## 2. 总体架构

```text
NetPicker.UI (C#/WPF；或现有 Python UI 过渡原型)
    |
    | named pipe / local RPC (JSON/protobuf)
    v
NetPicker.Service (Windows Service, LocalSystem)
    - 规则编译/校验/持久化
    - 网卡枚举与 IP 解析 (GetAdaptersAddresses/NotifyIpInterfaceChange)
    - 下发规则到驱动 (IOCTL)
    - 状态聚合/事件日志/诊断
    - watchdog（驱动异常时回滚策略）
    |
    | IOCTL (METHOD_BUFFERED, 固定结构体+版本号)
    v
NetPickerWfp.sys (KMDF/WDM callout driver)
    - Callout 注册/分层管理
    - 规则表（RCU/读写锁，快路径只读）
    - ALE 分类回调：改写 bind 源地址 / 鉴权放行阻断
    - 计数与事件环形缓冲（供用户态拉取）
```

分工原则：
- **驱动只做判定与最小改写**：匹配 -> 选源地址 -> 改写/放行/阻断。无 DNS、无用户态回调阻塞。
- **服务做复杂逻辑**：网卡名/LUID/IP 解析、策略组合、持久化、升级。
- **UI 不直连驱动**。

---

## 3. 规则模型（建议）

```text
Rule {
  id: uuid
  enabled: bool
  name: string
  match: {
    type: "exe_path" | "uwp_pfn" | "app_group"
    exe_path?: "C:\\Games\\Foo\\foo.exe"   // 服务端统一规范化路径
    uwp_pfn?: "Microsoft.MinecraftUWP_..."
    group_id?: uuid
  }
  action: {
    egress_if_luid: uint64
    mode: "strict" | "compat"
    ipv4: "prefer_nic_primary" | "fixed"
    ipv6: "prefer_nic_primary" | "fixed" | "disabled"
    fixed_v4?: ip
    fixed_v6?: ip
  }
  scope: {
    protocols: ["tcp","udp"]
    direction: ["outbound"]
    loopback_exempt: true
    local_bind_exempt: true      // 已显式绑定非 0.0.0.0 时默认跳过（PoC 可配置）
  }
  priority: int
}
```

内核下发表（紧凑、固定版本）：
- `version`, `rule_count`, `generation_id`
- 每条：`match_type`, `app_id_hash/full_path_blob_offset`, `if_luid`, `v4_addr`, `v6_addr`, `flags(mode/protocols/exemptions)`

注意：
- AppID 规范化必须统一（`C:\...` vs `\Device\HarddiskVolume...`），避免漏匹配；日志同时记录原始与规范化 AppID。
- 规则更新采用“整表原子替换”（生成新表 + 交换指针），避免分类回调看到半更新状态。

---

## 4. WFP 分层与 Callout 设计

### 核心分层（MVP，已落地）
- `FWPM_LAYER_ALE_BIND_REDIRECT_V4` / `V6`
  - 目的：在 bind/隐式 bind 时改写本地源地址为目标网卡 IP。
  - 仅处理 UDP；`compat` 只改 wildcard bind，`strict` 也改显式单播 bind（跳过 loopback/组播/广播/链路本地）。
- `FWPM_LAYER_ALE_CONNECT_REDIRECT_V4` / `V6`
  - 目的：TCP 建连时改写本地源地址为目标网卡 IP（远端不变，无需代理）。
  - 承担全部 TCP 源地址选择；loopback 流不改写。
- `FWPM_LAYER_ALE_AUTH_CONNECT_V4` / `V6`
  - 目的：**fail-closed 阻断**。命中规则的绑定应用在目标网卡不可用（`cutoff=1`）、规则缺少当前地址族目标，或新建流程的本地地址不是规则目标地址时，在此层 `FWP_ACTION_BLOCK`。
  - 本地地址检查兜住两类泄漏：`compat` 模式未改写的显式 UDP 绑定，以及目标网卡 cutoff 期间创建、NIC 恢复后仍绑定在默认网卡的 socket；这些流程不会回落到默认网卡。
  - 重定向层不能阻断（返回 BLOCK 会被 WFP 忽略），所以真正的阻止必须放在这里；未阻断的流不改 `actionType`，不影响 Windows 防火墙等其它过滤。
  - 不在此层做源地址改写。
- `FWPM_LAYER_OUTBOUND_IPPACKET_V4` / `V6`（内核出站守卫，零看门狗窗口）
  - 目的：**阻断既有 socket / 既有连接 / 旧源地址从其它网卡漏出**。包完成路由后检查源地址是否等于某条启用规则的目标地址（含每族 cutoff 保留的目标地址与驱动记录的旧目标 stale 列表），且该族 cutoff 或出站 `IP_LOCAL_INTERFACE` LUID ≠ 规则 `ifLuid` 时直接丢弃包；loopback/自连豁免。
  - 不依赖用户态轮询：网卡拔线/禁用/断链瞬间即由内核阻断，不存在“看门狗还没来得及置 cutoff”的泄漏窗口。
  - 规则 `SET_RULES` 时若同一 app 旧目标与新目标不同，驱动记录旧目标 stale 项并绑定新规则 `ifLuid`（0 = 阻断所有出口）；绑回旧目标或清空规则时清理，不改变规则结构体布局。

> WFP 对象总数：1 provider + 1 sublayer + 8 callout + 8 filter（Bind/Connect/AuthConnect/OutboundGuard × V4/V6）。`wfp_setup.exe` 必须与驱动同版本重建，旧版只注册 bind 层。
>
> 规则 `cutoff` 为按地址族位掩码（bit0=IPv4，bit1=IPv6，兼容旧规则 `cutoff=1` 映射为两族）；双栈规则某一族不可用时只阻断该族，另一族仍可正常分流。

### 可选/后续
- `FWPM_LAYER_ALE_RESOURCE_ASSIGNMENT_V4/V6`：观测/诊断端口分配问题。
- `ALE_AUTH_RECV_ACCEPT_*`：通常不需要（本项目非入站目标）。

### Callout 关键行为
1. 分类回调拿到 `FWP_CONDITION_ALE_APP_ID`（必要时 `ALE_USER_ID` / `ALE_PACKAGE_ID`）。
2. 快速过滤：非目标协议/非出站/loopback（按配置）直接 `permit`。
3. 查规则表（只读）。无命中 -> `permit`。
4. 解析目标源地址：
   - IPv4：目标网卡主地址；IPv6 同理（link-local 需注意 scope/接口）。
   - 若网卡无可用地址（`cutoff=1`）、规则缺少该地址族目标，或 `ALE_AUTH_CONNECT` 看到的本地地址不是目标地址：在该层 `block`（fail-closed，绑定应用不回落默认网卡）；未绑定应用不在规则内，不受影响。
   - 正常路径下 connect redirect / bind redirect 先改写本地地址为目标 IP，再进入 `ALE_AUTH_CONNECT`；显式 UDP bind 只有 `strict` 模式会改写，`compat` 未改写时会被本地地址检查阻断（不会泄漏到默认网卡）。
5. bind-redirect：
   - 仅当本地地址为通配（`0.0.0.0`/`::`）或策略允许覆盖时改写。
   - 端口为 0 保持 0（系统分配临时端口）；非 0 谨慎处理冲突。
6. 记录计数/事件（限频，避免日志风暴）。

---

## 5. 关键技术决策（需 PoC 验证）

1. **“选网卡”落地方式**：以“改写源 IP 到该网卡地址”为主。验证 Windows 路由选择与强主机/弱主机场景下行为。
2. **隐式 bind 覆盖**：确认 TCP connect 未显式 bind 时，ALE_BIND_REDIRECT 也能触发并改写（PoC 核心）。
3. **UDP 行为**：确认游戏常见 UDP 模式（sendto/connect UDP socket）都能被 bind-redirect 覆盖。
4. **已绑定非通配地址**：默认不强改（避免破坏应用）；提供高级开关。
5. **Loopback 豁免**：默认豁免 `127.0.0.1/::1`，防止 IPC 自毁。
6. **UWP**：MVP 先不承诺；V1 用 `ALE_PACKAGE_ID` 匹配并实测 Store 应用/Win32 broker。
7. **IPv6**：MVP 可先 IPv4 打通 + IPv6 开关；若目标环境有 IPv6 游戏/QUIC，再补齐 V6。
8. **Fail 模式（2026-12-17 调整，2026-12-18 强化）**：绑定应用一律 **fail-closed**——目标网卡不可用、缺少对应地址族目标、或新流程本地地址不是目标地址时阻断，绝不回落到默认网卡。`compat`/`strict` 只控制显式 bind 是否改写（`strict` 改写，`compat` 不改写并由 AUTH_CONNECT 本地地址检查阻断），不再表示“失败回退”。GUI 新建规则默认使用 `strict`（并在应用列表显示模式、支持切换严格/兼容），因为 TIM/QQ/游戏等 UDP 客户端常显式绑定本地网卡，`compat` 无法把它们改写到目标网卡。未绑定应用保持系统默认行为。

---

## 6. PoC 里程碑（最小可验证）

### PoC-0：环境与骨架
- 准备：WDK/VS、测试 VM（Win10/11）、测试签名（`testsigning`）、调试（WinDbg/KDNET）。
- 产物：能安装/启动/卸载的最小 KMDF 驱动；注册一个 callout；只做日志。

验收：驱动加载卸载稳定，无 BSOD；能看到目标进程 connect/bind 事件。

### PoC-1：硬编码 bind redirect（核心）
- 硬编码：`msedge.exe`（或自写 UDP 客户端） -> 指定网卡 IPv4。
- 在 `ALE_BIND_REDIRECT_V4` 改写源地址。
- 用户态控制台：安装 callout、开关规则。

验收：
- TCP：目标应用外网请求的源 IP/出口网卡符合预期（抓包/目标站点回显 IP 验证）。
- UDP：DNS/QUIC 或自写 UDP demo 的源地址符合预期。
- 未命中应用不受影响。

### PoC-2：规则下发与网卡变化
- IOCTL 下发规则表（至少按 exe 路径匹配）。
- 服务枚举网卡并解析 LUID->IP；网卡 IP 变化后更新规则。

验收：切换/重连网卡后规则自动恢复；无规则时系统行为正常。

### PoC-3：游戏/子进程/UWP 侦察
- 选 1 个 UDP 游戏、1 个启动器+子进程游戏、1 个 UWP 应用实测。
- 记录：AppID、是否有子进程、UDP 模式、是否命中 bind-redirect、是否需要 UWP package 匹配。

验收：输出兼容性矩阵，决定 MVP/V1 边界（不做“全支持”承诺）。

> 进度（2026-12-14）：已先完成“应用可用性”前置能力并在 Win10 22H2 VM 验证——
> 1）`strict` 模式改写显式 bind（解决 TIM 类应用）；2）`ALE_CONNECT_REDIRECT` 改写 TCP
> 源地址（解决浏览器/IM 等从不显式 bind 的应用）；3）IPv6 bind/connect 改写与 v4 同语义；
> 4）`wfp_setup.exe install-service` 服务化（自动启动、规则注册表持久化、开机/BFE 重启重放）。
> 5）DDNet 20.2.1 真实游戏实测通过：UDP 握手 + HTTPS 主列表均可按规则分流，坏地址规则下
> 宿主抓包 0 包；期间发现并修复 TCP 隐式 bind 改写破坏 libcurl 线程解析器（loopback socketpair）
> 的问题——TCP 源选择统一由 connect 层负责，bind 层只改 UDP。UWP 侦察仍未开始。
>
> 进度（2026-12-17，隔离 VM）：新增 `ALE_AUTH_CONNECT_V4/V6` callout 实现真正 fail-closed
> （重定向层无法阻断），验证 `cutoff=1` 时 TCP/UDP 被阻断、`cutoff=0` 恢复、未绑定应用/loopback/
> Windows 防火墙不受影响；双栈规则按地址族分别放行/阻断；GUI 修复每秒 tick 未启动的问题，
> 实现启动自动加载、网卡禁用 ~1s 自动 `cutoff=1`、恢复 ~1s 自动 `cutoff=0`、优雅关闭释放规则；
> 修复 agent 开机回放早于驱动设备就绪导致 `rulesLoaded=0` 的竞态（每 2s 重试）。
> 验证记录见 `docs/wfp-compat-matrix.md` 的 2026-12-17 小节。
>
> 进度（2026-12-17，宿主机安全验证）：按用户授权在真机部署新 agent + 新 GUI（驱动哈希与 VM 一致），
> 采用“独立看门狗 + 仅绑定唯一副本 exe + 不修改任何网卡/路由/防火墙 + 不存在目标触发 cutoff”方案，
> 验证 GUI 自动加载规则、fail-closed 阻断（`cutoff=1`）、切到 USB/RNDIS 网卡改写成功、
> 优雅关闭释放规则（`rulesLoaded=0`）、首次打开界面可用；全程宿主机联网正常，测试后规则清空、
> 无残留进程，详见 `docs/wfp-compat-matrix.md` 的“宿主机（真机）安全验证（2026-12-17）”。
>
> 进度（2026-12-17，零泄漏加固 + 常驻体验）：新增 `FWPM_LAYER_OUTBOUND_IPPACKET_V4/V6`
> 出站守卫 callout、每地址族 cutoff、旧目标地址（stale）阻断、同一网卡 IP 变化自动跟随；
> GUI 内置 180ms 常驻看门狗（不依赖“实时监控”开关，与编辑/下发共用锁串行化，快照失败跳过本轮）；
> 新增关闭窗口最小化到托盘驻留（托盘可“显示主界面/退出并释放规则”）、高权限登录计划任务
> `NetPickerAutostart` 开机自启（`--minimized`，启动时核对真实任务状态）、`.lnk` 规则解析与
> 历史坏路径自动修复。隔离 VM 已验证：每族 cutoff、既有 UDP/TCP 连接泄漏阻断、改绑换卡/
> 无 LUID 全阻断、网卡物理断开 8s 零泄漏与重连恢复、GUI 看门狗断链/恢复、IP 变化跟随 1.2s、
> 托盘驻留/退出释放、自启状态同步；宿主机已升级部署新驱动/agent/GUI 并验证守卫过滤器注册、
> 规则自动加载、默认路由与联网正常。
>
> 进度（2026-12-18，显式绑定 UDP 泄漏修复）：真机报告 USB 网卡禁用后 Edge 被阻断但 TIM 仍可发消息。
> 根因：TIM 通过 `Get-NetUDPEndpoint` 确认显式绑定默认网卡 `192.168.2.47`（不是通配绑定），旧 GUI 新建
> 规则固定为 `compat`，显式 bind 不改写且既有 UDP flow 在 cutoff 前已放行，源地址不等于规则目标地址，
> 出站守卫不命中。修复：1）驱动 `ALE_AUTH_CONNECT_V4/V6` 增加本地地址必须等于规则目标地址检查，
> 显式绑定到非目标地址的新流程（含 target cutoff 期间建的 socket、compat 显式 bind）一律阻断；
> 2）GUI 新规则默认 `strict`，应用列表新增“模式”列与“切换严格/兼容”按钮；宿主 `rules.json` 全部切为
> `strict`。VM 验证见 `docs/wfp-compat-matrix.md` 的 2026-12-18 小节；宿主机已部署新驱动/GUI（规则 4 条
> `mode=1`、`cutoff_v4=1` 推送成功），TIM 需完全退出重启以清掉旧的显式绑定 socket。
>
> 进度（2026-12-18，Qt 商业级 GUI + 应用断网 Tab + `FwpsFlowAbort0`）：GUI 从 Tkinter 重写为
> PySide6 + Qt Quick（FluentWinUI3 深色主题，原生边框，三页：应用分流 / 应用断网 / 设置；自绘
> `SparkChart` 实时曲线；系统托盘；单实例互斥）。新增“应用断网”Tab：左侧本机应用拖到右侧即切断
> 该应用全部联网，拖回恢复；支持外部 `.exe/.lnk` 拖入与对话框手动选择；断网列表独立持久化到
> `C:\ProgramData\NetPicker\blocked_apps.json`，与分流规则合并下发为零目标 strict 规则（每应用一条，
> 总规则上限 512；同一应用加入分流时自动解除断网）。驱动新增 `FwpsFlowAbort0` 流程中止与零目标规则
> （`ifLuid=0`/目标地址 0）匹配，在 `ALE_AUTH_CONNECT` 层阻断新流，并中止既有 TCP/UDP 流；VM 验证
> 既有 TCP `10054`、新 TCP `10013`、新 UDP 超时、既有 UDP 立即停止、解除后恢复。宿主机已部署新驱动
> `64F3C30C8C3EA1AF` 与 Qt GUI `BDD4E17B46F669F6`，原 4 条分流规则与 4 条断网规则自动加载并合并下发
> （共 8 条），界面实时显示真实连接与速率曲线；详见 `docs/wfp-compat-matrix.md` 的“应用断网
> （FwpsFlowAbort）+ Qt/FluentWinUI3 GUI（2026-12-18）”。
>
> 进度（2026-12-18，关联进程自动打包）：解决“断网只断外壳”的问题——UniGetUI.Avalonia.exe 只是
> 外壳，WinGet 更新检查由系统进程 `WindowsPackageManagerServer.exe` 联网完成。`netpicker_core`
> 新增 `find_related_executables`（从应用目录/产品根目录最多两级扫描同产品辅助 exe，跳过卸载器/
> 通用工具/语言目录/共享目录，按文件名去重，最多 8 个）、`add_blocked_with_related` 与
> `remove_blocked_cascade`；`netpicker_qt` 断网时自动把关联程序加入同一断网组（`blocked_apps.json`
> 记录 `related`/`group`，规则预算 512 条不足时优先主程序并提示），拖回主程序时级联恢复；BlockPage
> 显示“关联”标记与“随 <主程序> 加入”，文案说明关联打包规则。
>
> 进度（2026-12-18，分流同样打包关联进程）：`netpicker_core` 新增 `remove_split_cascade` 与
> `add_split_with_related`；`netpicker_qt._add_paths` 绑定应用时自动把同产品辅助 exe 一并绑定到
> 当前目标网卡（`rules.json` 规则记录 `related/group`），同一主程序改绑网卡时整组刷新目标，
> `toggleMode` 主程序同步切换整组模式，`removeApp` 主程序级联删除关联规则；`_block_paths` 对
> 已在分流里的关联程序同样加入断网（断网优先，解锁后分流恢复）；SplitPage 显示“关联”标记、
> “随 <主程序> 加入”与分组排序；计数改为“分流/断网应用数（主程序）”+“含 N 个关联”，规则上限
> 仍为 512 条（不足时优先保障主程序并提示）。
>
> 进度（2026-12-19，关联行默认折叠 + 网卡累计流量）：SplitPage / BlockPage 引入 `qml/Grouping.js`，
> 关联进程默认折叠到主程序行下，主程序行显示“N 关联”胶囊与展开/收起箭头，按主程序路径独立展开
> （展开状态不持久化；无主程序的孤儿关联行仍单独显示）；`netpicker_core` 新增
> `load_traffic_stats` / `save_traffic_stats`（`C:\ProgramData\NetPicker\traffic_stats.json`），
> `NetPickerBackend._sample_nics` 按网卡别名累加 psutil `net_io_counters` 字节增量并每 5 秒/退出落盘，
> `traffic.nic` 暴露 `totalUp/totalDown`，新增 `resetTrafficStats` 槽清空全部累计值（不影响实时速率、
> 连接和规则）；SplitPage“目标网卡”卡片底部新增“累计 ↑/↓ + 重置”行。冻结 exe SHA256 前缀
> `9CB96F15ABAD59A4`（174,862,225 字节），已部署到 `dist\NetPicker-v2`、`dist\NetPickerWFP` 与
> `build\friend_pkg\NetPicker`。测试：`build\grouping_logic_test.py`、`build\traffic_stats_test.py`、
> `build\qt_interact_test.py`（真实鼠标点击展开/收起/重置）PASS；冻结 exe `--demo --page 0/1 --screenshot`
> 截图正常且无 QML 日志。
>
> 进度（2026-12-19，应用选择窗口 + 原生文件对话框 + 按目标网卡过滤）：`netpicker_core` 新增
> `list_installed_apps`（只读扫描开始菜单/桌面 `.lnk`，经 `launcher.resolve_shortcut` 解析真实 exe，
> 过滤卸载/帮助/更新器/系统目标并按路径去重）与 `build_app_catalog`（已安装 + 运行中合并，运行中优先）；
> `netpicker_qt` 新增 `appCatalog` / `refreshCatalog` / `browseApps`，`refreshCatalog` 启动后与打开选择窗口时
> 后台刷新缓存；`QFileDialog` 恢复 Windows 系统原生对话框（移除 `DontUseNativeDialog`），并把图标提取从
> `QFileIconProvider.pixmap()` 改为 `SHGetFileInfoW` + `QImage.fromHICON`（根因修复历史
> `0x8001010e` 首次机会 COM 异常日志，原生对话框全流程 faulthandler 0 字节）；新增
> `qml/components/AppPicker.qml` 模态选择窗口（左侧搜索/全部/运行中/已安装筛选与多选、右侧已选列表、
> 目标网卡显示、“浏览文件…”系统原生对话框、“确定绑定”提交 `addApps` 并关闭），`Main.qml` 分流页
> “添加应用”接入该窗口，断网页“手动选择”继续走原生对话框；`SplitPage.qml` 只显示绑定到当前所选目标
> 网卡的规则（先按 `selectedIp` 过滤再 `Grouping.collapse`），副标题/底部提示条/空状态显示隐藏的其他网卡
> 应用数量，切换网卡不会改动已有绑定。冻结 exe SHA256 前缀 `CA9FFC473B2E12AC`（174,872,853 字节），
> 同步到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`，好友包重建（SHA256 前缀
> `195D9ABCBC04095E`）。测试：`build\catalog_test.py`、`build\app_window_test.py`、
> `build\native_qml_select_test.py`、`build\native_browse_test.py`、`build\qt_full_picker_test.py`、
> `build\frozen_ui_test.py`（冻结 exe 选择窗口 + 原生对话框自动选文件后取消）、`build\live_gui_check.py`
> （实机只读打开选择窗口并取消）及全部既有回归 PASS；详情见 `docs/wfp-compat-matrix.md` 的
> “应用选择窗口 + 系统原生文件对话框 + 按目标网卡过滤（2026-12-19）”。
>
> 进度（2026-12-19，Edge 实时速率修复 + 按钮移至列表上方 + 空状态整理）：修复
> `NetPickerBackend._monitor_tick()` 仅对 `apps[:10]` 采样导致位于 GameViewer 8 个关联规则之后的
> Edge 主程序（第 12 条）实时速率永远为 0 B/s 的问题，改为采样全部已绑定规则；`qml/components/NpCard.qml`
> 新增标题栏右侧 `header` 插槽，`SplitPage.qml` 将“添加应用”按钮从顶部栏移到“已绑定应用”列表卡片
> 标题栏（列表正上方，空列表也常驻），通过 `addAppRequested` 信号由 `Main.qml` 打开 `AppPicker`；
> `EmptyState.qml` 增加 `hintMaxWidth`，所选网卡无绑定应用时改用三行居中说明并改为“点击列表上方
> 「添加应用」”，避免“隐藏”被折行拆开。冻结 exe SHA256 前缀 `294EE2EA76AC9EBB`（174,872,355 字节），
> 已部署到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`；好友包重建（SHA256 前缀
> `E5CC9FD146583014`）。测试：`build\app_rates_test.py`（第 12 条 Edge 速率非零）、既有源码/拖拽/选择窗口回归、
> `build\frozen_ui_test.py`（新按钮位置 + 原生选文件 + 取消）、`build\live_gui_check.py` 与
> `build\live_edge_rate_check.py`（实机 msedge 行显示 13.2 KB/s ↑ / 785.2 KB/s ↓）；宿主机 `RuleSetV1`
> `ruleCount=0x20(32)`；详见 `docs/wfp-compat-matrix.md` 的“Edge 实时速率修复 + ‘添加应用’移至列表上方 + 空网卡状态整理（2026-12-19）”。
>
> 进度（2026-12-19，软件多语言配置）：新增 `netpicker_i18n.py`（简体中文源串 → English / 日本語词典，
> 占位符替换、缺失回退中文）；`netpicker_qt` 新增 `languageChanged` 信号、`language` / `languages` 属性、
> `i18n(text, lang)` 与 `setLanguage(code)` 槽，非 demo 时把 `language` 持久化到 `settings.json` 并更新
> 托盘语言、重算本地化状态与规则视图；`TrayIcon` 支持运行时 `set_language`（托盘提示 + 右键菜单）；
> 原生文件对话框标题/过滤文案与后端状态/提示/错误全部接入翻译；`netpicker_main.py` 单实例查找改为匹配
> `NetPicker` 前缀以兼容本地化窗口标题。全部 QML 页面/组件（Main、SplitPage、BlockPage、SettingsPage、
> AppPicker、NpSelect、SparkChart）改为 `tr()/trf()` 响应式翻译；SettingsPage 新增“界面语言”卡片
> （简体中文 / English / 日本語）即时切换。测试：`build\i18n_test.py`（中文/英文/日文即时切换、选择窗口、
> 持久化、无 QML 警告）、`build\frozen_i18n_test.py`（冻结 exe 设置页真实鼠标切换三语言成功并截图）、
> `build\frozen_ui_test.py` 与全部既有回归 PASS。冻结 exe SHA256 前缀 `B931363D82B8FE3A`（174,895,381 字节），
> 同步到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`；好友包重建（SHA256 前缀
> `BC4B083BA1DC51C3`）；README 三语言文档与使用说明同步补充界面语言说明。详情见
> `docs/wfp-compat-matrix.md` 的“软件多语言配置（简体中文 / English / 日本語，2026-12-19）”。

---

## 7. 验证矩阵（每轮必跑）

| 场景 | 期望 |
|---|---|
| 普通 TCP（curl/浏览器） | 出口 IP = 选定网卡 IP |
| UDP（DNS/QUIC/自写 UDP demo） | 出口 IP = 选定网卡 IP |
| 未命中应用 | 行为与原系统一致 |
| 网卡禁用/无 IP（绑定应用） | 新连接被阻断（fail-closed），UI 显示“已阻断(网卡不可用)”，不回落默认路由 |
| 网卡拔线/断链瞬间（既有 socket/TCP 流） | 内核出站守卫立即阻断，零看门狗窗口，不从其它网卡泄漏 |
| 改绑到另一网卡/无 LUID | 旧源地址发出即被守卫阻断；绑回原目标或清空规则后恢复 |
| 网卡恢复/IP 回来/同网卡 IP 变化 | 自动恢复 `cutoff=0` 并跟随新主 IP，新连接走新地址；旧 IP 旧连接仍需重启应用 |
| 关闭 GUI | 勾选“关闭窗口时最小化到托盘”时仅隐藏并保持规则；未勾选或托盘“退出并释放规则”时清空驱动规则与注册表 blob，`rules.json`/`blocked_apps.json` 保留 |
| 托盘驻留 | 开启后关闭仅隐藏，规则持续生效；托盘“退出并释放规则”清空驱动规则并退出 |
| 应用断网（`blocked_apps.json`） | 拖入断网列表 / 拖回恢复 | 立即中止既有 TCP/UDP 流并阻断新流（零目标规则），恢复后解除；分流与断网合计 ≤ 512 条规则 |
| loopback/本机 IPC | 不受影响 |
| 已显式 bind 本地 IP 的应用（如 TIM/游戏） | `strict` 改写到目标网卡；`compat` 或 cutoff 期间建立的错源流程在 `ALE_AUTH_CONNECT` 被阻断，不回落默认网卡 |
| 目标网卡恢复后，cutoff 期间启动且未重启的应用 | 新 flow 本地地址仍非目标，被 `ALE_AUTH_CONNECT` 阻断；重启应用后重新绑定目标网卡 |
| IPv6（若启用） | V6 出口正确；无 V6 地址时按策略处理 |
| 服务/驱动停止 | 可控回滚（不残留导致断网） |
| 高并发连接 | 无明显延迟、无 BSOD、无规则表竞争问题 |

观测手段：Wireshark（按接口抓包）、`Get-NetTCPConnection`/`Get-NetUDPEndpoint`、驱动 ETW 日志、服务事件日志。

---

## 8. 风险与缓解

- **驱动签名/发布门槛**：EV + Attestation/WHQL 流程长。缓解：PoC 用测试签名；商业化尽早启动签名链路。
- **BSOD/系统断网风险**：内核 bug 影响全机。缓解：VM 开发；最小 callout；严格输入校验；fail-open 开关；一键卸载/恢复脚本。
- **反作弊冲突**：部分游戏可能拒绝或与内核组件冲突。缓解：不注入游戏进程；提供排除名单；实测矩阵声明支持等级。
- **UWP 复杂度**：包身份/代理进程/loopback 限制。缓解：MVP 不承诺，单独里程碑。
- **VPN/安全软件共存**：WFP sublayer 权重冲突。缓解：明确 sublayer 权重、记录冲突、提供诊断。
- **路径规范化**：AppID 形态不一致导致漏匹配。缓解：服务端统一规范化；日志打印原始/规范化 AppID。
- **IPv6/link-local**：scope id 易错。缓解：PoC 先 IPv4 打通，IPv6 单独用例。

---

## 9. 建议的代码/仓库落点

```text
D:\software\NetPicker\
  docs/
    wfp-plan.md                # 本文档
    wfp-compat-matrix.md       # PoC-3 实测结果
  driver/                      # WFP callout (C/WDK, KMDF)
  service/                     # Windows Service (C#/.NET 8)
  ui/                          # 现有 Python UI 过渡或新 C# UI
  shared/                      # IOCTL 协议/规则结构定义
  tools/
    rulectl/                   # 命令行下发规则/查看状态（PoC 必备）
```

过渡策略：
- 先保留现有 Python UI 做控制台原型（调用 rulectl/service API）。
- 执行层不再投入 ForceBindIP/relay 修补；旧代码仅保留“兼容模式”或后续移除。

---

## 10. 下一步（建议开工顺序）

1. 建 `wfp-compat-matrix.md` 实测模板（本仓库已建）。
2. 搭 PoC-0 驱动骨架（只注册 callout + 日志 + 安装脚本）。
3. 实现 PoC-1：硬编码一个 exe 的 IPv4 bind redirect，抓包验证 TCP+UDP。
4. 做 PoC-3 实测（一个游戏 + 一个 UWP）决定 MVP 边界。
5. 再做规则下发/服务/UI 集成。

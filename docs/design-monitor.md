# NetPicker 实时流量监控 + 走错线告警 — 设计文档

> 状态：设计定稿（基于本机实测验证，见 §1）
> 作者：架构（Bob）· 2026-11-06
> 适用环境：Windows 11 Build 26200（实测机）· Python 3.12 · psutil 7.2.2
> 硬约束：不引入 Npcap/驱动/抓包；不破坏现有 59 单测 + 33 GUI 冒烟；不改用户数据格式

---

## 1. 实测结论表（5 项，均为本机真实运行结果）

### 1.1 每网卡速率 — `psutil.net_io_counters(pernic=True)` ✅ 可行

1s 差分采样实测输出（以太网有真实流量时）：

```
nic                          sent/s   recv/s     cum_sent     cum_recv
Loopback Pseudo-Interface 1       0        0            0            0
vEthernet (Default Switch)        0        0      6044196            0
以太网                        27384     8284     75200065    239184121
以太网 2                           0        0    101399945    364102947

after generating HTTP traffic:
  以太网: sent +725, recv +992   ← 差分随真实流量增长
```

结论：
- `bytes_sent / bytes_recv` 是**自系统启动起的累计值**，1s 差分即得速率，采样本身开销 5–6ms。
- **虚拟网卡会计数**：`vEthernet (Default Switch)` 有累计值（6MB），说明 VM 流量会同时计入 vEthernet 与物理网卡。**总流量必须跳过 loopback + virtual 类网卡**（复用 `adapters._classify` 的 `kind=="virtual"` 判定），否则总量虚高。
- 无需管理员权限。

### 1.2 连接表可得性 — `psutil.net_connections(kind="inet")` ✅ 可行（含非管理员）

| 指标 | 管理员（当前 shell 实测） | 非管理员（runas /trustlevel:0x20000 实测） |
|---|---|---|
| 连接总数 | 281（tcp4=137, udp=97） | 271 |
| 有 PID 的连接 | 281（100%） | 210 |
| pid=None/0 | 0 | 61（TIME_WAIT 等内核行） |
| 进程名解析失败 | 0 | 0（access_denied=0） |
| 调用耗时 | 2.8ms | ~1.7ms |
| 解析 60 个唯一 PID | 1.1ms | — |

结论：
- **连接→PID 归属非管理员也可用**（GetExtendedTcpTable OWNER_PID 表不需要提权），这是"走错线判定"的关键前提。
- 非管理员丢失的是 pid=0/None 的内核行（主要是 TIME_WAIT），对活动连接归因影响很小。
- 连接规模：本机稳定在 130–170 条 TCP4，其中 ESTABLISHED 且非环回约 22–36 条。

### 1.3 TCP ESTATS（每连接字节计数）— ✅ 可行，但有 3 个实测确认的坑

用 ctypes 调 `SetPerTcpConnectionEStats` / `GetPerTcpConnectionEStats`，对真实 TCP 连接开启并读取，**验证成功**：

```
=== A. Loopback echo（确定性测试）===
enable rc=0
read1 rc=0 EnableCollection=1 out(0)=0 in(16)=0
发送 12003 字节后: read2 rc=0 out(0)=12003 in(16)=4000   ← 精确匹配实际收发！

=== B. 真实 HTTPS POST（非环回）===
enable rc=0; read1 out=597 in=3787; POST 12000 字节后 read2 out=12703 in=16863  ← 单调增长

=== C. 其他进程连接（管理员）===
34 条 ESTABLISHED 连接全部 enable+read 成功（ok=34 fail=0），耗时 1.7ms

=== 非管理员 ===
Set rc=5 (ERROR_ACCESS_DENIED)   Get rc=0 但内容是未初始化垃圾（0xa3c70000...）
```

**坑 1 — API 真实签名是 11 参数**（MSDN 文档确认）：
```c
ULONG GetPerTcpConnectionEStats(PMIB_TCPROW Row, TCP_ESTATS_TYPE EstatsType,
    PUCHAR Rw, ULONG RwVersion, ULONG RwSize,      // Rw 可为 NULL, RwSize=0
    PUCHAR Ros, ULONG RosVersion, ULONG RosSize,   // Data 类型无 Ros → NULL, 0
    PUCHAR Rod, ULONG RodVersion, ULONG RodSize);  // Rod 缓冲

ULONG SetPerTcpConnectionEStats(PMIB_TCPROW Row, TCP_ESTATS_TYPE EstatsType,
    PUCHAR Rw, ULONG RwVersion, ULONG RwSize, ULONG Offset);
// Set 正确调用: (row, 1, &rw{1}, 0, sizeof(rw)=1, 0)
```

**坑 2 — RodSize 必须传 96**（本机 Win11 Build 26200 实测扫描）：
```
Data RodSize=56→1784, 60→1784, 64→1784, 72→1784, 80→1784, 96→rc=0 ✅, 128→1784
```
旧文档结构 `TCP_ESTATS_DATA_ROD_v0` 只有 56 字节，该 build 的实际结构更大。
**策略：先试 96，若 1784 再试 56（兼容旧系统）**。字节偏移已实测验证与文档布局一致：
`offset 0 = DataBytesOut (ULONG64)`，`offset 16 = DataBytesIn (ULONG64)`。
（诊断技巧：type=0 SynOpts 走 Ros 缓冲 rc=0，可用来验证 ABI 正确性。）

**坑 3 — 未启用采集时 Get 返回 rc=0 但内容是垃圾**（非管理员实测 `rod=a3c70000...`，与开源项目 ProcNetMon v1.0→v1.1 踩坑记录一致）：
必须**每轮先 Set enable 再 Get**，且对读出值加合理性闸门（如 `< 16 TiB`），防天文数字。

权限结论（实测）：`Set` 仅 Administrators 可调（非管理员 rc=5；MSDN 明确需要管理员或提权清单/增强 shell）；`net_io_counters` 与连接表无需管理员。

**计数起点**：从 Set enable 时刻起算（enable 前 DataBytes=0），即会话累计 = 监控启动后的流量；启动前已存在的连接只能统计其后流量。

### 1.4 UDP 与无连接流量 — ⚠️ 明确的能/不能边界

| 能 | 不能 |
|---|---|
| 列出 UDP 端点（laddr，含 PID 归属） | 无按连接/按进程的字节计数（Windows 不提供） |
| 判断 UDP 端点绑定在哪个本地 IP → 推断线路归属 | 无法验证 UDP 流量实际走了哪条线（源 IP 选择在发包时才确定） |
| UDP 端口数计入连接数 | 无法计算 UDP 进程速率/累计 |

设计立场：UDP 进程显示端点数与端点所属网卡 IP（若端点绑定具体 IP），状态标 **`UDP_UNVERIFIED`（提示级）**，绝不显示绿色对勾。UDP 流量只体现在网卡级总速中。

### 1.5 默认线路判定 — ✅ `GetBestRoute` + `GetAdaptersAddresses`（纯 ctypes，无需 PowerShell）

实测：
```
GetBestRoute(223.5.5.5): rc=0 ifIndex=24 nexthop=192.168.100.1 metric=35
GetBestInterface:        rc=0 ifIndex=24
GetAdaptersAddresses:    ifIndex=24 -> FriendlyName="以太网 2" AdapterName="{CC778A6D-...}"
FriendlyName 与 psutil.net_if_addrs 的 key 完全一致 (True)
UDP connect trick 源 IP 192.168.100.100 -> 属于 psutil iface "以太网 2"（交叉验证一致）
PS Get-NetRoute 0.0.0.0/0 -> ifIndex 24（与 GetBestRoute 一致）
```

结论：
- **首选 `GetBestRoute`/`GetBestInterface`**（ctypes 单次调用，稳定、毫秒级）；PowerShell 方案弃用（慢、有进程开销）。
- `GetAdaptersAddresses` 一次性拿到 `ifIndex → (FriendlyName, InterfaceGuid)`，**FriendlyName 直接匹配 psutil 接口名，AdapterName 即 InterfaceGuid，可关联现有 `Adapter.id`**。枚举一次缓存 + 网卡刷新时重建。
- 未绑定应用的"默认线路"= `GetBestRoute(目标IP)` 的 ifIndex → 映射到 Adapter。逐连接按 raddr 查询（也可对未绑定进程按 raddr 网段聚合，减少调用）。

### 1.6 采样开销与 GUI 影响（汇总实测）

完整采样循环（net_connections 260 条 + 36 条 ESTATS enable+read + io_counters + 进程名解析）：

```
iter0: total=9.3ms   iter1: total=7.5ms   iter2: total=8.1ms   （1s 节拍）
net_conn=1.7ms estats=0.5ms io=5.0ms names=0.7ms
```

结论：1s 节拍下后台线程占用 <1% 单核，**不会导致 GUI 卡顿**。GUI 侧每秒仅做一次快照读取 + 变化行重绘（见 §4 性能预算）。

---

## 2. 数据模型（dataclass 字段 + 关系）

```mermaid
classDiagram
    class SampleSnapshot {
        +float ts
        +dict~str, NicRate~ nics
        +list~ProcTraffic~ procs
        +list~Alert~ alerts
        +bool is_admin
        +int estats_mode
        +str default_ifname
    }
    class NicRate {
        +str name
        +bool is_virtual
        +float sent_bps
        +float recv_bps
        +int session_sent
        +int session_recv
        +int conn_count
        +bool is_up
        +str ip
    }
    class ProcTraffic {
        +int pid
        +str name
        +str exe_path
        +str bound_adapter_id
        +str bound_adapter_name
        +RiskLevel risk
        +float sent_bps
        +float recv_bps
        +int session_sent
        +int session_recv
        +int tcp_count
        +int udp_count
        +list~ConnInfo~ conns
        +str note
    }
    class ConnInfo {
        +str proto
        +str laddr_ip
        +int laddr_port
        +str raddr_ip
        +int raddr_port
        +str status
        +int bytes_in
        +int bytes_out
        +bool estats_ok
        +str iface_name
        +bool is_loopback
        +bool has_activity
    }
    class Alert {
        +RiskLevel level
        +int pid
        +str proc_name
        +str bound_adapter_name
        +str wrong_adapter_name
        +str message
        +list~ConnInfo~ evidence
    }
    class RiskLevel {
        <<enumeration>>
        OK
        WRONG_IFACE_IDLE
        WRONG_IFACE_ACTIVE
        UNBOUND_DEFAULT
        UDP_UNVERIFIED
        CANT_VERIFY_NO_IP
        CANT_VERIFY_NOT_RUNNING
        CANT_VERIFY_NO_ADMIN
        NOT_APPLICABLE_LOOPBACK
    }
    class RingBuffer {
        +deque points
        +append()
        +last(n)
    }
    SampleSnapshot *-- NicRate
    SampleSnapshot *-- ProcTraffic
    SampleSnapshot *-- Alert
    ProcTraffic *-- ConnInfo
    ProcTraffic --> RiskLevel
    Alert --> RiskLevel
    Alert *-- ConnInfo
    SampleSnapshot --> RingBuffer : 每网卡速率 60 点
```

字段说明（Python dataclass）：

```python
@dataclass(frozen=True)
class ConnInfo:
    proto: str            # "tcp" / "udp"
    laddr_ip: str         # 本地 IP（线路归因依据）
    laddr_port: int
    raddr_ip: str         # UDP 可能空串
    raddr_port: int
    status: str           # psutil 状态
    bytes_in: int         # ESTATS DataBytesIn；不可用 = -1
    bytes_out: int        # ESTATS DataBytesOut；不可用 = -1
    estats_ok: bool       # 该连接本轮 ESTATS 读取是否成功
    iface_name: str       # laddr_ip 所属网卡（net_if_addrs 实时映射）；未知 = ""
    is_loopback: bool

@dataclass(frozen=True)
class ProcTraffic:
    pid: int
    name: str
    exe_path: str
    bound_adapter_id: str      # 来自 config 的绑定（"" = 未绑定）
    bound_adapter_name: str
    risk: "RiskLevel"
    sent_bps: float            # ESTATS 差分速率；不可用 = -1.0
    recv_bps: float
    session_sent: int          # 本会话累计（monitor 启动起）
    session_recv: int
    tcp_count: int
    udp_count: int
    conns: tuple               # tuple[ConnInfo]
    note: str                  # 无法验证时的补充说明

@dataclass(frozen=True)
class NicRate: ...

@dataclass(frozen=True)
class Alert: ...

class RiskLevel(enum.StrEnum):
    OK                        # 正常
    WRONG_IFACE_IDLE          # 走错线但无字节流动（警告）
    WRONG_IFACE_ACTIVE        # 走错线且有真实字节流动（严重）
    UNBOUND_DEFAULT           # 未绑定进程，显示其实际默认线路
    UDP_UNVERIFIED            # 仅 UDP / 绑定效果无法验证
    CANT_VERIFY_NO_IP         # 绑定网卡当前无 IPv4
    CANT_VERIFY_NOT_RUNNING   # 应用无任何网络活动（视为未运行）
    CANT_VERIFY_NO_ADMIN      # 非管理员，流量级验证不可用
    NOT_APPLICABLE_LOOPBACK   # 仅 127.0.0.1 环回连接（不参与判定）
```

`SampleSnapshot` 为 **frozen（不可变）整体快照**，采样线程每秒构造新实例并原子替换引用；UI 读取无需加锁（详见 §4）。

---

## 3. 采样循环伪代码（monitor/sampler.py · 单线程串行 · 1s 节拍）

```
线程 MonitorThread(daemon=True):
    next_tick = now()
    prev_nic_counters = {}          # {nic: (sent, recv)}
    prev_conn_counters = {}         # {(laddr,laddr_port,raddr,raddr_port,proto): (in,out)}
    session_by_proc = {}            # {proc_key: {sent, recv}}   proc_key=(name, exe_path)
    ring_by_nic = {nic: RingBuffer(60)}

    loop:
        sleep_until(next_tick); next_tick += 1.0
        t0 = perf_counter()

        # 1) 网卡级
        io = psutil.net_io_counters(pernic=True)
        nic_rates = {}
        for name, c in io (跳过 loopback):
            delta_sent/recv = c - prev[name]  (首轮 = 0)
            session += delta（仅物理网卡累计）
            ring_by_nic[name].append(delta_recv)
        prev = io

        # 2) 连接级（一次 net_connections 拿全部）
        conns = psutil.net_connections(kind="inet")
        # 活动连接 key 化；消失的连接把最后字节差并入 session_by_proc（防短连接丢流量）

        # 3) ESTATS（仅管理员 && 仅 ESTABLISHED && 非环回 && IPv4 TCP）
        for c in conns where estats_candidate(c):
            row = build_MIB_TCPROW(c.laddr, c.raddr)
            if conn not in enabled_set:
                rc = SetPerTcpConnectionEStats(row, DATA, EnableCollection=1, 0, 1, 0)
                if rc == 0: enabled_set.add(key) else mark_admin_degraded()
            rc = GetPerTcpConnectionEStats(row, DATA, None,0,0, None,0,0, rod, 0, ROD_SIZE(96→56 探测))
            bytes_in/out = rod.offset0/offset16  if rc==0 else -1
            sanity: bytes < 16TiB else 视为垃圾丢弃
            差分 → conn_bps；累计差并入 session_by_proc[proc_key]

        # 4) 归属与风险判定（纯内存计算）
        ip2iface = psutil.net_if_addrs() 实时映射（IPv4，缓存 1s）
        bindings = host 提供的 {adapter_id: [apps]}（启动时/配置变化时同步）
        procs = 按 (pid, name) 聚合 ConnInfo
        for proc in procs:
            bound = bindings 中匹配 exe_path 的网卡（含 name 兜底）
            proc.risk = judge(bound, proc, ip2iface, estats_mode)   # 见 §5 规则表
            未绑定且有活动连接 → UNBOUND_DEFAULT，note 记 GetBestRoute 默认网卡
        已绑定但不在 procs 的应用 → CANT_VERIFY_NOT_RUNNING

        # 5) 构造不可变快照并原子发布
        snap = SampleSnapshot(nics=..., procs=排序(risk 严重>警告>其余, 再按速率),
                              alerts=[r in (WRONG_IFACE_ACTIVE, WRONG_IFACE_IDLE)],
                              is_admin=..., estats_mode=...)
        self._snapshot = snap          # 原子引用替换（GIL 保证）
        self._refresh_event.set()      # 可选：唤醒 UI

        剩余时间 sleep（节拍对齐，避免漂移；采样实测 <10ms，余量充足）
```

**线程安全边界**：
- 采样线程只做系统 API 调用与数据加工，**不触碰任何 tkinter 对象**（tkinter 非线程安全）。
- 发布方式为"新建不可变快照 → 替换引用"，主线程读到的要么是旧完整快照要么是新完整快照，不存在半成品。GIL 下引用赋值原子。
- `RingBuffer` 仅采样线程写；UI 读 sparkline 时取 `list(deque)` 快拷贝（60 点拷贝成本可忽略）。
- UI 刷新沿用现有 `after` 模式：主线程 `self.after(1000, poll)` → 读 `monitor.latest()` → 若 `snapshot.ts` 变化则重绘。`MonitorThread.stop()` 通过 `threading.Event` 退出，窗口关闭时 join(0.5s)。

**进程出现/退出**：
- 新 pid 出现 → 新增行（session 计数从 0 起）。
- pid 消失 → 其连接行消失；会话累计保留在 `session_by_proc`（按 `proc_key=(name, exe_path)` 聚合，规避 pid 复用），UI 该进程行随最后连接消失后保留 10s（渐隐）后移除，防闪烁。
- `proc_key` 用 (name, exe_path) 而非 pid：同 exe 多开合并为一行（速率/累计相加，连接数累加）；pid 仅作为详情调试信息。

---

## 4. 风险判定规则表（核心：不只是展示，是风险判定）

前置概念：**线路归属验证**（读连接 laddr，无需管理员）与 **流量验证**（ESTATS 字节，需管理员）分离。

| 状态 | 触发条件 | 严重级 | UI 表现 | 文案（示例） |
|---|---|---|---|---|
| `WRONG_IFACE_ACTIVE` | 绑定 A，但存在非环回 TCP 连接 laddr ∈ 网卡 B(B≠A)，且该连接 ESTATS 有字节增长（或本次会话内出现过增长） | 🔴 严重 | 行置顶 + 红点 + 告警横幅 + 卡片红边 | "「微信」的流量正从 以太网 2 发出（绑定的是 Wi-Fi）！可能导致线路泄漏，建议重启该应用" |
| `WRONG_IFACE_IDLE` | 同上但所有错线连接字节均为 0（estats 可用时） | 🟠 警告 | 橙点，行提前但不横幅 | "「微信」存在来自 以太网 2 的连接（绑定的是 Wi-Fi），尚未有流量，建议重启确认" |
| `OK` | 全部非环回 TCP 连接 laddr ∈ 绑定网卡（或有活动流量的连接全部正确） | 🟢 | 绿点 | "所有连接均走 绑定网卡" |
| `UNBOUND_DEFAULT` | 应用无绑定配置但有网络活动；note = 其连接实际所属网卡（laddr 多数派）或 GetBestRoute 默认网卡 | ⚪ 信息 | 灰蓝点 + "默认线路: 以太网 2" | "未绑定，正走默认线路 以太网 2（192.168.100.1）" |
| `UDP_UNVERIFIED` | 应用有活动但仅 UDP（或绑定网卡的验证仅覆盖 UDP 端点） | 🟡 无法确认 | 黄空心点，明确不显示对勾 | "仅 UDP 连接，Windows 无法按连接计数/验证线路，不能确认走线正确" |
| `CANT_VERIFY_NO_IP` | 绑定网卡当前无 IPv4（net_if_addrs 查不到该网卡地址）且应用有连接 | 🟡 无法确认 | 黄点 | "绑定网卡当前无 IPv4，无法验证" |
| `CANT_VERIFY_NOT_RUNNING` | 已绑定应用在 60s 内无任何连接/进程消失 | ⚪ 未运行 | 灰点 | "未检测到网络活动" |
| `CANT_VERIFY_NO_ADMIN` | estats_mode=降级 且存在"绑定正确但无法确认流量"或需区分 ACTIVE/IDLE 的场景 | 🟡 无法确认 | 黄点 + 顶部全局提示条 | "未以管理员运行：可以检测走错线的连接，但无法统计各应用速率/累计，且无法确认『是否有真实流量』" |
| `NOT_APPLICABLE_LOOPBACK` | 应用仅有 127.0.0.1/::1 连接 | ⚪ 忽略 | 灰点 | "仅本机环回连接" |

**判定优先级**（从高到低，一进程取最高风险级）：
`WRONG_IFACE_ACTIVE` > `WRONG_IFACE_IDLE` > `UDP_UNVERIFIED` > `CANT_VERIFY_*` > `UNBOUND_DEFAULT` > `NOT_APPLICABLE_LOOPBACK` > `OK`。
（`UNBOUND_DEFAULT` 仅对无绑定的进程；`CANT_VERIFY_NOT_RUNNING` 不覆盖 WRONG_*，因为错线连接存在即已证明在运行。）

**关键细节**：
1. laddr→网卡映射用 `psutil.net_if_addrs()` 的**实时** IPv4 表（含 DHCP 换址），而非启动时缓存的 `adapter.ip`；每 tick 重建（实测 <1ms）。同一网卡多 IP（169.254 APIPA、多址）全部纳入集合。
2. 错线判定排除 loopback、排除 `kind=="virtual"` 网卡 IP（VM 内部流量不算泄漏）、排除 0.0.0.0 通配端点（无归因意义）。
3. IPv6：应用可能走 IPv6（本机有原生 v6）。v1 对 IPv6 连接：laddr 归属检查同样适用（v6 地址表映射），ESTATS 用 `GetPerTcp6ConnectionEStats`（v1 先只做连接存在性标注，字节计数 v2 扩展）。**若应用绑定 IPv4 却有 v6 外网连接 → 提示级**（ForceBindIP 不绑 v6，属已知风险，文案注明）。
4. `estats_mode`：0=可用 / 1=非管理员降级 / 2=本系统不支持（Set 或 Get 均失败时全局降级）——对应 §6 降级策略。

**降级策略（estats 不可用时）**：
- 判定退化为"连接级存在性 + 网卡级字节数"：仍能发现错线连接（laddr 归属无需管理员），`WRONG_IFACE_ACTIVE/IDLE` 合并为单一 `WRONG_IFACE`（不区分是否有流量）→ 行内标注"按连接归因可用，流量归因不可用"。
- 每进程速率/会话累计显示 `—`，UI 顶部横幅提示非管理员（文案见上表）。
- 网卡级上下行总速不受影响（io_counters 无需管理员）。

---

## 5. 信息架构与 UI 线框

**形态决策：新增独立"监控"视图（顶部按钮切换），不在 AdapterCard 下方加监控条。**

理由：
1. AdapterCard 是固定布局的自绘 Canvas（高度按应用行数自适应 + 拖拽投放区），塞入每秒刷新的监控条会破坏 `_fit_window_height`/`_regrid` 逻辑与拖拽体验。
2. 监控是"进程 × 网卡"的横切视角，不属于任何单张网卡卡片；错线告警天然跨卡片。
3. 切换视图可复用现有深色主题、SlimScrollbar、Tooltip、round_rect 等组件，侵入最小。

```
┌──────────────────────────────────────────────────────────────────────────┐
│ NetPicker                                    [ ● 启动器 ]  [ ◉ 流量监控 ] │  ← header 右侧加 2 个切换按钮
│ 把应用图标拖到网卡卡片上…        3 个网卡 · 2 个已连接 · 14:02:11          │
├──────────────────────────────────────────────────────────────────────────┤
│ ⚠ 全局横幅（仅当存在 CRITICAL 或非管理员降级时显示，红/黄边圆角条）        │
│   ⚠「微信」流量正从 以太网 2 发出（绑定的是 Wi-Fi）            [查看连接] │
├──────────────────────────────────────────────────────────────────────────┤
│ 网卡总览行（每张启用 IPv4 的非虚拟网卡一块，横向排列）                     │
│ ┌──────────────────────────────┐ ┌──────────────────────────────┐        │
│ │ ● Wi-Fi  192.168.1.23        │ │ ● 以太网 2  192.168.100.100  │        │
│ │ ↓ 1.2 MB/s  ↑ 340 KB/s       │ │ ↓ 45 KB/s   ↑ 8 KB/s         │        │
│ │ 本会话 1.4 GB / 210 MB       │ │ 本会话 32 MB / 5 MB          │        │
│ │ 连接 12        ▁▂▅▃▂▁▁▅▆▃   │ │ 连接 3         ▁▁▂▁▁▁▂▁▁▁   │        │
│ └──────────────────────────────┘ └──────────────────────────────┘        │
├──────────────────────────────────────────────────────────────────────────┤
│ 应用列表（Canvas 自绘行 + SlimScrollbar；按风险置顶、再按速率排序）        │
│ ● 微信         [Wi-Fi]  ↓820KB/s ↑95KB/s  累计 1.1GB  TCP4  ⚠ 走错线     │ ← 🔴 行高亮红边，可点击
│ ● Chrome       [Wi-Fi]  ↓56KB/s  ↑12KB/s  累计 210MB  TCP6  ✓            │
│ ● Doubao       [默认·以太网2] ↓45KB/s ↑8KB/s 累计 32MB  TCP3 UDP2 ⚪默认  │
│ ● AliWorkbench [Wi-Fi]  —      UDP2  ⚠ 仅UDP无法验证                     │ ← 🟡 空心黄点
│ ● 某未运行应用  [Wi-Fi]  未检测到网络活动                                 │ ← ⚪ 灰
│ （点击任意行 → 展开连接明细：本地IP:端口 → 远端IP:端口 协议 字节 状态）    │
└──────────────────────────────────────────────────────────────────────────┘
```

状态图例（必须可区分"正常"与"无法确认"，绝不让无法验证显示绿色）：
🟢 实心绿=已验证正常 · 🔴 实心红=走错线有流量 · 🟠 橙=走错线无流量 · 🟡 空心黄=无法确认（UDP/无IP/无权限） · ⚪ 灰=未运行/默认线路/环回

**风险状态点的呈现规则**：
- 无法确认类一律**空心黄点 + 文字标注**，与绿色对勾在颜色和形状上都不同。
- `WRONG_IFACE_ACTIVE` 行整行加红边、置顶排序、全局横幅同步显示（同一条 Alert 引用）。
- 告警区点击"查看连接" → Toplevel 弹窗列出该进程全部 ConnInfo（本地 IP、远端 IP:端口、协议、字节、状态、所属网卡）。

**与现有组件的关系**：
- 复用：`SlimScrollbar`、`round_rect`、`Tooltip`、`theme` 常量（新增监控专属色：`RISK_RED/#ff5252`、`RISK_ORANGE/#ffb347`、`RISK_YELLOW/#ffd54f`、`RISK_GREEN/#3ddc84` 已有、`RISK_GRAY`）。
- 主窗口改造：`NetPickerApp` 增加视图栈（`startup_frame` / `monitor_frame`），header 加切换按钮；`monitor_frame` 内含 `NicOverview` + `ProcList` 两个 Canvas 区。
- 数据接入：`NetPickerApp` 在构造 monitor 时传入 `get_bindings()` 回调（从 `config_data + adapters` 实时算出 `{exe_path_lower: Adapter}`），保证配置变更即时生效。

**性能预算（UI）**：
- 主线程 1s `after` 轮询快照；行 diff 以 `proc_key` 为 id：速率/数字文本用 `canvas.itemconfigure(tag, text=...)` 原位更新，**不重建整行**；仅当进程集合增减/风险级变化时才增删行对象。
- sparkline 用多边形 points 原位更新，60 点。
- 现有 `_fit_window_height` 只作用于启动器视图；监控视图固定使用滚动区。

---

## 6. 技术选型结论

**结论：全部用 stdlib + psutil + ctypes 实现，不引入任何第三方库。**

| 方案 | 决策 | 理由 |
|---|---|---|
| psutil（已有依赖） | ✅ 使用 | io_counters / net_connections / net_if_addrs 实测全可用且快（<3ms） |
| ctypes 直调 iphlpapi ESTATS | ✅ 使用（v1 核心） | 实测打通：36 条连接 enable+read 0.5ms；无驱动、无外部依赖 |
| ctypes GetBestRoute / GetAdaptersAddresses | ✅ 使用 | 默认线路判定实测稳定，替代 PowerShell（消除进程开销与编码坑） |
| ETW (tracectl) | ❌ | 需要复杂 session 管理，py 绑定缺失，收益仅覆盖 UDP 进程速率 |
| Npcap / WinPcap / WinDivert | ❌ 硬禁 | 驱动安装，违背用户约束，分发复杂 |
| pydivert / scapy | ❌ | 同上，且 scapy 发包层不监控 |
| 第三方 psutil-网络速率库（如 ifconfig-parser） | ❌ | 无增量价值，psutil 已覆盖 |

风险：ESTATS 属于低频使用 API，兼容性靠运行时探测（ROD_SIZE 96→56 探测 + 全局降级开关 `estats_mode=2`）兜底；Windows 10 旧版本（≤1809 若 96 失败走 56）已覆盖。

---

## 7. 文件清单（新增/修改，相对路径）与接口签名

```
monitor/
  __init__.py            # 对外仅导出 MonitorService, RiskLevel
  estats.py              # ctypes 绑定：ESTATS + 路由（新增，纯函数无状态）
  sampler.py             # 采样线程 + 快照模型 + 风险判定（新增）
  ui.py                  # 监控视图（新增）
tests/
  test_monitor.py        # 新增单测（estats 结构编码、judge 规则表、聚合、ring）
  gui_smoke.py           # 修改：追加监控视图冒烟（勿破坏现有 33 项）
app.py                   # 修改：视图切换 + monitor 生命周期 + bindings 回调
theme.py                 # 修改：追加监控配色/字体/行高常量
docs/design-monitor.md   # 本文档
```

接口签名（模块间契约）：

```python
# monitor/estats.py
ROD_SIZE_PRIMARY: Final = 96      # 实测 Win11 26200；旧系统回退 56
def enable_data_collection(laddr: tuple, raddr: tuple, family: int = AF_INET) -> int:
    """SetPerTcpConnectionEStats(Data, EnableCollection=1)。返回 0=成功；
    5=ACCESS_DENIED(非管理员)；其余=Win32 错误码。"""
def read_data_bytes(laddr: tuple, raddr: tuple, family: int = AF_INET) -> tuple[int, int, int]:
    """GetPerTcpConnectionEStats(Data)。返回 (rc, bytes_in, bytes_out)。
    rc!=0 时字节数为 -1。内部含 96→56 RodSize 探测与 <16TiB 闸门。"""
def best_route_ifindex(dest_ip: str) -> int | None:
    """GetBestRoute → 默认线路 ifIndex；失败 None。"""
def get_ifindex_map() -> dict[int, tuple[str, str]]:
    """GetAdaptersAddresses → {ifIndex: (FriendlyName, InterfaceGuid)}。
    FriendlyName == psutil 接口名；InterfaceGuid == Adapter.id。"""
def is_admin() -> bool: ...

# monitor/sampler.py
class MonitorThread(threading.Thread):
    def __init__(self, get_bindings: Callable[[], dict[str, Adapter]], tick: float = 1.0): ...
    def latest(self) -> SampleSnapshot | None: ...   # 主线程只读此方法
    def stop(self) -> None: ...                      # Event + join 由调用方负责
def judge(bound: Adapter | None, proc: ProcTrafficDraft, ip2iface: dict,
          estats_mode: int) -> tuple[RiskLevel, str]:   # 纯函数，可单测
def aggregate(conns: list[ConnInfo], prev: dict, session: dict) -> dict:
    """进程聚合 + 字节差分 + 短连接兜底。纯函数，可单测。"""

# monitor/ui.py
class MonitorView(tk.Frame):
    def __init__(self, master, service: "MonitorService", host: NetPickerApp): ...
    def poll(self) -> None: ...      # 主线程 after(1000) 入口：读快照 + diff 重绘
    def on_show(self) / on_hide(self): ...

# app.py 新增
def _toggle_view(self, name: str) -> None: ...    # "launcher" / "monitor"
def get_bindings(self) -> dict[str, Adapter]: ... # exe_path.lower() -> Adapter（实时）
```

---

## 8. 任务列表（有序、带依赖、含验收标准）

| ID | 任务 | 文件 | 依赖 | 优先级 | 验收标准 |
|---|---|---|---|---|---|
| T01 | ESTATS/路由 ctypes 基础层：`monitor/` 包骨架 + `estats.py`（Set/Get、ROD 96→56 探测、垃圾闸门、GetBestRoute、GetAdaptersAddresses、is_admin）+ `tests/test_monitor.py` 结构编码用例 | monitor/__init__.py, monitor/estats.py, tests/test_monitor.py | 无 | P0 | ① 管理员下对真实连接 enable+read 返回 0 且字节随流量增长；② 非管理员 enable 返回 5 且不抛异常；③ `get_ifindex_map()` 的 FriendlyName 与 psutil 名称一致、Guid 可匹配 `Adapter.id`；④ 新增单测全绿，现有 59 单测不破坏 |
| T02 | 采样引擎与风险判定：`sampler.py`（MonitorThread、SampleSnapshot/NicRate/ProcTraffic/ConnInfo/Alert、差分聚合、短连接兜底、judge 规则表全枚举、RingBuffer）+ judge/aggregate 单测 | monitor/sampler.py, tests/test_monitor.py | T01 | P0 | ① 单线程 1s 节拍运行 60s 无异常、内存无增长（连接集合稳定时）；② judge 对规则表每行有单测（伪造 ConnInfo 场景）；③ 快照 frozen 且 `latest()` 线程安全；④ 非管理员时 estats_mode=1 且 WRONG_IFACE 合并、速率=-1 |
| T03 | 监控 UI：`ui.py`（总览卡、应用行 diff 重绘、sparkline、风险点、横幅、连接明细 Toplevel）+ `theme.py` 监控常量 | monitor/ui.py, theme.py | T01（可与 T02 并行，依赖快照数据结构定义） | P0 | ① 1s 刷新仅 itemconfigure 更新文本（进程集合不变时无 create/destroy 行）；② 无验证状态显示空心黄点而非绿色；③ CRITICAL 行置顶 + 横幅；④ 500+ 行虚拟列表滚动流畅（SlimScrollbar） |
| T04 | 主窗口集成：`app.py` 视图切换按钮、MonitorService 生命周期（启动/停止/窗口关闭 join）、`get_bindings()` 回调、配置增删应用后自动生效 | app.py | T02, T03 | P0 | ① 启动器/监控视图切换无残留控件、无闪烁；② 关窗时线程干净退出（无 daemon 泄漏报错）；③ 在监控页右键移除应用/新增应用后 1 tick 内反映；④ 33 项 GUI 冒烟全绿 + 新增监控冒烟通过 |
| T05 | 端到端验证与降级打磨：真实场景联调（用 ForceBindIP 启动应用→人工制造走线变化→验证告警）、非提权运行整体验证、长稳 10min、README 补充说明 | tests/gui_smoke.py, README.md | T04 | P1 | ① 故意用双网卡环境制造 WRONG_IFACE_ACTIVE 能在 ≤2 tick 内告警；② 非提权下 UI 明确显示降级提示且不错误标绿；③ 10min 长稳无内存泄漏（psutil 自测 <20MB 增长）；④ 文档/README 与实现一致 |

---

## 9. 任务依赖图

```mermaid
graph TD
    T01[T01 ESTATS/路由基础层] --> T02[T02 采样引擎与风险判定]
    T01 --> T03[T03 监控 UI]
    T02 --> T04[T04 主窗口集成]
    T03 --> T04
    T04 --> T05[T05 端到端验证与打磨]
```

---

## 10. 待明确事项与风险（含"永远测不准"清单）

**永远测不准（诚实声明）**：
1. **UDP 进程流量**：Windows 不提供按连接/按进程 UDP 字节统计，无法测进程级 UDP 速率/累计；只能标注端点归属，流量混入网卡级总速。
2. **短于 1s 的短连接**：1s 节拍可能整段错过其 ESTATS 字节；缓解（消失连接的最后差分并入会话累计）覆盖大多数场景，但"存活 <1 采样周期且未再出现"的连接流量只能体现在网卡级差分中，进程归因缺失。
3. **IPv6 线路**：ForceBindIP 仅绑 IPv4；应用若走原生 IPv6（本机有公网 v6），其"线路"不在绑定语义内。v1 只标注提示，字节计数 v2（GetPerTcp6ConnectionEStats）扩展。
4. **绑定的"因果"**：我们只能观测连接本地 IP 归属，无法观测应用是否真的被 ForceBindIP 注入成功——如果应用因权限/兼容原因绕过绑定，恰好就是本功能要抓的 WRONG_IFACE；反之若应用缓存连接在绑定前建立（如浏览器常驻进程），首秒窗口可能看到"旧连接"，判定按"当前事实"展示，不做因果推断。
5. **计数起点**：会话累计从 monitor 启动/连接首次 enable 起算，不是"应用启动起"的历史总量。
6. **ESTATS 在未来 Windows 版本的变化**：ROD 尺寸/布局可能再变（本机 96 vs 文档 56 已是实例），运行时探测 + 闸门 + 全局降级兜底，最坏退化为"无字节但仍有走线判定"。

**待用户/产品明确**：
1. 告警是否需要系统托盘气泡/声音？（v1 仅应用内横幅 + 置顶，成本低）
2. 是否需要历史持久化（跨会话累计/导出 CSV）？v1 仅内存 60 点环形缓冲 + 本次会话累计。
3. 监控视图是否默认开启采样（有 ~0.5% CPU 常驻成本）还是打开监控页才启动线程？（建议：仅打开监控页时运行，关闭即停）
4. `WRONG_IFACE_IDLE`（走错线但 0 字节）是否也横幅？v1 设计为仅橙点行提示，避免噪音。

**实现风险**：
- `net_connections` 每秒调用在连接数 >500 的机器上可能升到 ~10ms+（本机 260 条 1.7ms）；超标时自动降节拍到 2s（自适应）。
- 进程名解析缓存（pid→name dict），避免每秒重复 `Process.name()`（实测 0.7ms/60 pid，缓存后趋零）。
- tkinter 主线程轮询而非线程回调 `after(0,...)`：避免事件队列风暴，保持现有 `_refresh_worker` 风格的一致性。

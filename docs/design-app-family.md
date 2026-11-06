# 设计文档：应用族（进程树）绑定 —— 双通道版

状态：设计稿 v2（按双通道实测修订） · 作者：software-architect-2 · 日期：2026-11-06
关联：`docs/design-monitor.md`、`relay.py`、`launcher.explain_route_mode()`、`storage.get_route/set_route`

> v1 的核心假设「给整棵进程树补注入 BindIP64.dll」**已被实测推翻**，本版整体改写。v1 中关于 BindIP 机制的证据保留（它解释了静默降级），但不再作为方案支点。

---

## 0. 结论摘要（≤200 字）

族绑定不再追求"给整棵树注入 DLL"，改为**按成员分通道**：Chromium/CEF 系成员走本地 SOCKS5 代理（代理天然覆盖 NetworkService 等全部子进程，零额外成本，网卡禁用即硬失败）；单进程成员各自走 ForceBindIP 注入（**尽力而为，无隔离保证**，BindIP 会吞 bind 失败静默走默认线）；WebView2 宿主单列为「需验证」，族卡展示验证状态而非假设成功。族只承担三件事：成员发现、通道分派、覆盖状态监测与告警。最大风险：WebView2 宿主与 SCM 服务进程无法被任何通道可靠覆盖，只能诚实标注。

---

## 1. 为什么放弃「整树注入」（实测结论）

| 事实 | 影响 |
|---|---|
| ForceBindIP 注入主进程后，Chromium 的 `NetworkService` 子进程**不被注入**，流量走默认线甚至 IPv6 | 注入路线对多进程应用从根上无效 |
| 对注入版 Edge 补注入子进程 → **整树 1–2 分钟内崩溃**（两次复现） | "给每个子进程补注入"是死路，不得再作为 v1 主线 |
| 绑定网卡被禁用/地址消失时，BindIP **吞掉 bind 失败（WinError 10049）继续放行** | 注入通道**没有隔离性**，任何"绑定=隔离"的表述必须删除 |
| 代理通道实测：Edge 9 个进程零绕过直连，NetworkService 连接全部进代理 | 多进程场景用代理是正确解法 |

保留的机制证据（用于解释降级行为）：`BindIP64.dll` 无导出函数，在 DllMain 里用 `GetEnvironmentVariableW` 读 `FORCEDIP`，hook `bind/connect/sendto/WSAConnect/WSASendTo`；`ForceBindIP.exe` 用 `SetEnvironmentVariableW` 写该变量。hook 到 `bind` 失败时无返回值检查 → 静默降级。

---

## 2. 三条通道与诚实边界

| 成员类型 | 通道 | 子进程覆盖 | 网卡被禁用时 | 隔离保证 |
|---|---|---|---|---|
| Chromium / CEF 多进程（Edge/Chrome/豆包/千牛/微信内置浏览器） | `proxy`（`SocksRelay` + `--proxy-server`） | ✅ 全树自动覆盖（NetworkService 连接也进代理） | ✅ **硬失败**：上游 `bind` 10049 → 回 SOCKS 失败码 → 真的连不上 | **有** |
| 单进程应用 | `inject`（`launch_bound`） | ❌ 仅被启动进程，派生进程不覆盖 | ⚠️ **静默降级**：BindIP 吞错后走默认线 | **无（尽力而为）** |
| WebView2 宿主（目录含 `WebView2Loader.dll` / `Microsoft.Web.WebView2.Core.dll`） | `proxy` 尝试 + `verify` 状态 | ⚠️ Chromium 运行时在独立 `msedgewebview2.exe` 树中，强加 `--proxy-server` 大概率不作用于其网络进程 | 未知 | **需运行期验证，不假设** |
| Windows 服务（SCM 启动，如 `GameViewerServer.exe`） | `inject` 不适用（不受注入、不继承用户环境） | ❌ | — | **无**，仅监测告警 |

族绑定的价值因此变成：**把"该走哪条通道"一次性分派清楚，并把"没被覆盖的成员"如实暴露给用户**，而不是承诺"全族都不漏"。

---

## 3. 族级通道分派模型

```
应用条目 route（auto/inject/proxy，现有字段）
        │
        ├─ 族主程序条目 route 决定族的基准通道
        │
        └─ 每个族成员：member.route
             缺省（无键） = 跟随族
             "auto"       = 按成员 exe 类型判定（explain_route_mode）
             "inject"     = 强制注入
             "proxy"      = 强制代理
        ↓
  resolve_member_channel(member, app_route) → ChannelPlan
        ↓
  ChannelPlan = {mode, reason, coverage, isolation, verify_required}
```

`ChannelPlan.coverage`：`full`（代理，全树）/ `self`（注入，仅本进程）/ `unknown`（WebView2、服务）/ `none`（独立进程未被启动）。
`ChannelPlan.isolation`：`hard` / `none`。UI 与文案全部读这两个字段，**不允许别处硬编码"已隔离"**。

判定函数建议 `launcher.explain_route_mode()` 扩展出 `explain_member_channel(exe, app_route, member_route)`，WebView2 检测放在 `launcher`（与 Chromium marker 检测同处，复用目录扫描逻辑）。

---

## 4. 数据模型

### 4.1 兼容原则

- 现有 `{"<guid>": [app...], "__adapter_names": {...}}` 与 `route` 字段均不动；新增顶层保留键 `__families`。
- 应用条目新增可选 `family`（族 id）。
- 成员级 `route` 语义与 `storage.set_route` 对齐：**缺省即"跟随"，此时不写键**；显式写入时只接受 `inject`/`proxy`（`auto` 等价于删除键，由 `set_member_route` 负责 pop）。

### 4.2 Schema

```jsonc
{
  "<adapter-guid>": [
    { "name": "GameViewer", "exe_path": "D:\\G\\GameViewer.exe", "args": [],
      "family": "fam_a1b2" }                       // route 缺省 = auto
  ],
  "__adapter_names": { "<adapter-guid>": "以太网" },

  "__families": {
    "fam_a1b2": {
      "schema": 1,
      "id": "fam_a1b2",
      "name": "GameViewer",
      "icon_exe": "D:\\G\\GameViewer.exe",
      "main_exe": "d:\\g\\gameviewer.exe",
      "members": [
        { "match": "path",  "value": "d:\\g\\gameviewer.exe",
          "label": "GameViewer 主程序", "source": "user",
          "confidence": "high", "enabled": true,
          "route": "proxy" },                        // 显式覆盖（可选键）

        { "match": "name",  "value": "gameviewerserver.exe",
          "label": "GameViewerServer（含 WebView2）", "source": "same_dir",
          "confidence": "high", "enabled": true },   // route 缺省 = 跟随族

        { "match": "service", "value": "GameViewerSvc",
          "label": "Windows 服务 GameViewerSvc", "source": "service",
          "confidence": "medium", "enabled": true }
      ],
      "created": 1773000000,
      "updated": 1773000000
    }
  }
}
```

匹配规则（沿用 v1，未变）：`path` / `prefix` / `name` / `cmdline` / `service`；成员字段 `source`（发现依据）+ `confidence`（high/medium/low）+ `enabled`。

`storage.py` 新增纯函数（不动 `load_config`/`save_config`）：`load_families` / `save_family` / `delete_family` / `get_member_route(member) -> "family"|"inject"|"proxy"` / `set_member_route(member, route)`（`"family"`/`"auto"` 时 `pop("route")`）。

---

## 5. 自动发现算法（沿用 v1，仅补 WebView2 归类）

S1 主程序登记 → S2 同目录扫描（噪音名/系统目录排除）→ S3 PE 版本信息比对 → S4 数字签名比对 → S5 `Win32_Service` 扫描 → S6 运行期子进程树 → S7 运行期连接活跃度。

新增 **S8 通道预判**（发现阶段即完成，不再留到启动）：

- 主 exe 命中 Chromium marker（`chrome_elf.dll`/`icudtl.dat`/`chrome_100_percent.pak`）或版本信息 → 该成员 `proxy`。
- 目录含 `WebView2Loader.dll` / `Microsoft.Web.WebView2.Core.dll`，或存在 `Microsoft\EdgeWebView\Application\*` → `verify`（尝试 proxy，标记"需验证"）。
- 其余 → `inject`。
- `explain_route_mode` 返回的 reason 直接作为 UI 上的依据文案。

置信度分级与默认勾选不变：高=实测子进程/同目录同发布者/同目录服务（勾选）；中=签名一致但无版本信息等（勾选并标"待确认"）；低=仅同目录（折叠不勾）。未运行过走静态 S1–S5 + S8 退化路径，运行期再由哨兵补发现。

---

## 6. UI 设计

### 6.1 流程（Mermaid）

```mermaid
flowchart TD
    A[拖入图标到网卡卡片] --> B[解析 .lnk → 主 exe]
    B --> C[后台: 发现 S1–S7 + 通道预判 S8]
    C --> D{有候选成员?}
    D -- 无 --> E[仅绑定主程序, 卡片无族徽标]
    D -- 有 --> F[族确认卡: 成员 + 依据 + 拟用通道 + 勾选]
    F -->|保存并绑定| G[写 __families; 应用条目挂 family]
    F -->|取消| H[仅绑定主程序, 不建族]
    G --> I[启动主程序: 按 ChannelPlan 分派]
    I --> J{主程序通道}
    J -- proxy --> K[launch_proxied: SocksRelay + 代理参数<br/>全树自动覆盖]
    J -- inject --> L[launch_bound: 仅本进程<br/>尽力而为, 无隔离保证]
    K --> M[运行期哨兵: 枚举族内新进程]
    L --> M
    M --> N{该进程已被覆盖?}
    N -- 父进程走代理 --> O[已覆盖, 不动作]
    N -- 独立进程/未覆盖 --> P[按其 route 处理]
    P -- 无法覆盖且在联网 --> Q[族告警: 'X 未受绑定保护, 正从 Y 网卡联网']
    M --> R[监控: 族聚合状态, 最差成员上浮]
```

### 6.2 族确认卡（首次拖入，含通道列）

```
┌──────────────────────────────────────────────────────────────────┐
│  [icon] GameViewer 可能还包含这些一起工作的程序                   │
│         绑定「以太网」时，勾选的程序会尽量走同一条线路。          │
│                                                                   │
│  ☑ [icon] GameViewer           主程序 · 代理通道 · 可靠          │
│           └ 依据：检测到 Chromium 特征，子进程自动走代理           │
│  ☑ [icon] GameViewerServer     组件 · 注入通道 · 仅本进程        │
│           └ 依据：同目录同一发布者；派生进程无法保证              │
│  ☑ [icon] GameViewerUpdateSvc  服务 · 仅监测                     │
│           └ 依据：系统服务，无法绑定，出错时会提醒               │
│  ☐ [icon] QtWebEngineProcess   待确认 · 代理                     │
│           └ 依据：同一安装目录（发布者不同）                      │
│                                                                   │
│  ▸ 更多可能的程序 (3)          ▸ 为什么有"仅本进程"？             │
│                                                                   │
│      [ 全部勾选 ]  [ 取消 ]   [ 保存并绑定 (3) ]                  │
└──────────────────────────────────────────────────────────────────┘
```

文案规则：
- 每个成员**必须**显示"拟用通道 + 覆盖范围"（代理/注入/仅监测/待验证），用户保存前就知道保障级别。
- 不使用"封号/危险/失败"；用"仅本进程""无法保证""会提醒"。
- "为什么有'仅本进程'？"展开一段 ≤40 字说明：该程序不走浏览器内核，系统只能约束它自己的连接，它启动的其他程序无法保证。
- 默认动作 `保存并绑定 (N)` 显示勾选数；低置信度默认不勾。

### 6.3 族卡片（常驻）

```
┌─ 网卡「以太网」────────────────────────────────────────────┐
│  [icon] GameViewer   代理通道   ▶ 启动      ⋯              │
│  ── 应用族 · 3 个程序 ─────────────────────────────────── │
│   ● GameViewer          代理 · 全树覆盖   ✓ 走「以太网」    │
│   ● GameViewerServer    注入 · 仅本进程   ✓ 走「以太网」    │
│   ⚠ GameViewerUpdateSvc 服务 · 无法绑定   正从「WLAN」联网   │
│   ＋ 管理族成员…                                           │
└────────────────────────────────────────────────────────────┘
```

- 状态聚合沿用"最差成员上浮"；但**告警等级区分**：`服务/未覆盖` 为黄色提醒，`走错线且有流量` 为红色。
- 每个成员行常驻通道标签（代理/注入/仅监测），避免用户误以为整族同等可靠。
- "网卡已禁用"时：代理成员整族断连属正常硬失败，卡片提示"网卡不可用，代理已断开"，不得报"绑定失效"。

---

## 7. 运行期哨兵（职责重定义）

哨兵**不再做 DLL 注入**，只做"覆盖核对"：

1. 每 1s 枚举族内进程（Job Object PID 列表 ∪ psutil 进程树；Job 仍用于生命周期与孤儿进程枚举）。
2. 对每个新进程判定覆盖来源：
   - 它是某个"代理通道进程"的后代 → 视为**已覆盖**（代理天然覆盖整树，无需动作）；
   - 是族成员且有自己的 route（inject）→ 标记"仅本进程覆盖"，不补注入；
   - 不是任何被启动进程的后代（用户手动启动/SCM 启动）→ 标记 `none`。
3. 对 `coverage in (self, unknown, none)` 且检出外网连接的成员 → 产出族级告警（`Alert.family_id`），卡片给出"了解风险 / 移出族"操作，**不提供"一键修复"**（无可靠修复手段，避免假承诺）。
4. 发现未在族内的陌生联网子进程 → 卡片角标"发现新关联程序 1 个"，点击可纳入族（走 §6.2 卡片，新成员先做 S8 通道预判）。

---

## 8. 验证方案

### 8.1 机制级

| 用例 | 通过标准 |
|---|---|
| V1 代理覆盖 Chromium 全树 | 启动 Edge 后，`msedge.exe` 全部 9 个进程（含 NetworkService）连接本地 IP 均属绑定网卡，无直连旁路 |
| V2 代理硬失败 | 禁用绑定网卡 → 族内代理成员全部断连（页面报错），**不允许**出现走默认线的连接 |
| V3 注入尽力而为（如实记录） | 单进程成员走 `launch_bound`，源地址验证有效；**同时**禁用网卡复现静默降级（BindIP 吞 10049）→ 记为已知缺陷，UI 标注 |
| V4 WebView2 需验证 | 宿主启动后检查其 `msedgewebview2.exe` 树连接是否经代理；未覆盖 → 该成员状态置 `unknown` 并告警，不得显示成功 |
| V5 服务进程 | SCM 启动的成员检出联网且 coverage=none → 族告警 |
| V6 生命周期 | 杀 NetPicker → 代理端口释放；Job 收尾族内注入成员 |

### 8.2 用户级验收

1. 拖入 → 族卡 ≤3s 呈现，每个成员显示通道与覆盖范围；高/中置信度默认勾选。
2. 族内**每个有外网连接的进程**，其全部非环回连接的本地 IP 都属于绑定网卡（复用 `sampler.judge()`，判定粒度 exe→族）——**该条仅对 coverage=full 的成员作为硬性要求**；注入成员按"尽力而为"记录，不通过即告警。
3. **隔离性验收**：禁用绑定网卡 → 族内代理成员必须 100% 断连（硬失败）；注入成员允许出现"静默走默认线"，但必须在 2s 内被监控告警。
4. 回归：无 `family` 字段的旧配置行为与现在完全一致（现有测试全绿）。

---

## 9. 任务分解（按新现实重排）

| ID | 任务 | 涉及文件 | 依赖 | 验收 |
|---|---|---|---|---|
| T01 | 族数据模型：`__families` 读写、成员匹配求值、`get_member_route/set_member_route`（缺省/auto 即 pop 键） | `storage.py`、新增 `family.py`、`tests/test_family.py` | 无（可立即并行） | 新旧配置互读不丢字段；route 三态语义单测 |
| T02 | 通道分派器（替代原注入器）：`explain_member_channel(exe, app_route, member_route)` 返回 `ChannelPlan(mode, reason, coverage, isolation, verify_required)`；WebView2 marker 检测 | `launcher.py`、新增 `family_route.py`、`tests/test_route_plan.py` | T01；**复用已落地** `explain_route_mode`/`relay.py` | 对 Edge/单进程/WebView2 三类样本输出正确 coverage 与 isolation |
| T03 | 发现引擎：S1–S8（含通道预判）、置信度分级、噪音排除 | 新增 `discovery.py`、`tests/test_discovery.py` | T01 T02 | 真实应用候选合理；分级单测 |
| T04 | Job Object 包装（可选增强）：PID 枚举 + KILL_ON_JOB_CLOSE | `launcher.py`、新增 `family_job.py` | 无（可并行） | 杀 NetPicker 后族内注入成员退出 |
| T05 | 覆盖哨兵：枚举族内新进程 → 判定 coverage → 族告警事件（**不注入**） | 新增 `family_sentinel.py` | T02 T04 | `none/self` 且联网 2s 内告警 |
| T06 | 族级监控：`ProcTraffic.family_id`、族聚合取最差、`Alert.family_id` + 严重度区分 | `monitor/sampler.py`、`tests/test_monitor.py` | T01 | 族内一成员走错线 → 族告警，severity 正确 |
| T07 | 族确认卡（含通道列/依据/低置信度折叠）接入拖入链路 | `app.py`、新增 `family_ui.py` | T02 T03 | GUI 冒烟覆盖拖入路径 |
| T08 | 族卡片：成员通道标签、最差上浮、告警操作、陌生进程角标 | `app.py`、`monitor/ui.py` | T06 T07 | 手测：断网卡 → 代理成员断连提示正确 |
| T09 | 回归与验收（§8.2 四条，含隔离性专项） | `tests/` 全部 | T01–T08 | 现有测试全绿 + 验收清单通过 |

并行度：T01、T04 可立即并行；T01→T02→T03/T05 串行主线；T06 与 T03 可并行；T07 依赖 T02+T03；T08 依赖 T06+T07。
**依赖已落地件**：`relay.SocksRelay`、`launcher.explain_route_mode/detect_route_mode/launch_proxied/LaunchHandle`、`storage.get_route/set_route`、`theme.ROUTE_LABEL`、`app.on_set_route` 的右键菜单——T02/T07/T08 只做扩展，不重写。

---

## 10. 类图

```mermaid
classDiagram
    class AppFamily {
        +str id
        +str name
        +str icon_exe
        +str main_exe
        +FamilyMember[] members
        +match(proc) bool
    }
    class FamilyMember {
        +MatchKind match
        +str value
        +str label
        +Source source
        +Confidence confidence
        +bool enabled
        +str route   %% 缺省=跟随族; inject/proxy
    }
    class FamilyStore {
        +load_families(config)
        +save_family(config, family)
        +delete_family(config, id)
        +get_member_route(member)
        +set_member_route(member, route)
    }
    class RouteResolver {
        +explain_member_channel(exe, app_route, member_route) ChannelPlan
        -is_chromium(dir) bool
        -is_webview2(dir) bool
    }
    class ChannelPlan {
        +Mode mode        %% proxy/inject/verify
        +str reason
        +Coverage coverage %% full/self/unknown/none
        +Isolation isolation %% hard/none
        +bool verify_required
    }
    class Discovery {
        +discover(exe) Candidate[]
        -scan_same_dir()
        -read_version_info()
        -compare_signature()
        -scan_services()
        -walk_child_tree(pid)
        -predict_channel(member)
    }
    class CoverageSentinel {
        +start_watching(family, job)
        -poll_pids()
        -classify(proc) Coverage
        +events Queue
    }
    class JobWrapper {
        +assign(pid)
        +query_pids()
    }
    class SocksRelay {
        +start() int
        +stop()
        +stats() dict
    }
    class Sampler {
        +judge_by_family(families, procs) FamilyStatus[]
    }
    class FamilyStatus {
        +str family_id
        +RiskLevel worst
        +MemberStatus[] members
    }

    AppFamily "1" *-- "1..n" FamilyMember
    FamilyStore ..> AppFamily
    Discovery ..> FamilyMember
    RouteResolver ..> ChannelPlan
    Discovery ..> RouteResolver
    CoverageSentinel --> JobWrapper
    CoverageSentinel --> RouteResolver
    CoverageSentinel ..> AppFamily
    SocksRelay ..> ChannelPlan : proxy 执行者
    Sampler ..> AppFamily
    Sampler ..> FamilyStatus
```

# 设计文档：应用族（进程树）绑定

状态：设计稿 v1 · 作者：software-architect-2 · 日期：2026-11-06
关联文档：`docs/design-monitor.md`（监控/判定引擎）

---

## 0. 结论摘要（≤200 字）

推荐路线：**v1 = Job Object 圈树 + 轮询发现子进程 + 远程注入 BindIP64.dll + 出口连接验证告警兜底**。关键证据：BindIP64.dll 无导出函数，在 DllMain 中通过 `GetEnvironmentVariableW` 读取环境变量 **`FORCEDIP`** 取 IP 并 hook `bind/connect/sendto/WSAConnect/WSASendTo`；ForceBindIP.exe 正是用 `SetEnvironmentVariableW` 写入该变量。由于子进程继承父进程环境块，**后注入（CreateRemoteThread + LoadLibraryW）无需 ForceBindIP 参与、无需修改 DLL 即可生效**。最大风险：Chromium sandbox 子进程与服务进程（不继承环境或拒绝注入）可能注入失败，必须以路线 d（连接级检测告警）兜底，WFP 驱动方案（v2）仅在 v1 实测失败率高时启动。

---

## 1. 问题陈述

- 用户绑定 `GameViewer.exe` 后，其关联子进程/服务（如 `GameViewerServer.exe`）未被 ForceBindIP 注入（ForceBindIP 只注入被启动的那一个进程），流量从默认网卡出去，走错线路可能带来封号级风险。
- 普通用户只认识图标，不知道一个应用会派生哪些子服务；要求"拖一个图标 = 整个应用族都绑定"。
- Chromium 系应用（Edge/Chrome/CEF 系）把网络栈放在 `--type=utility --utility-sub-type=network.mojom.NetworkService` 独立子进程，父进程注入对其无效（已实测：17 个 msedge.exe 无一加载 BindIP）。

---

## 2. BindIP64.dll 机制逆向证据（实测，2026-11-06）

对 `assets/BindIP64.dll` / `assets/BindIP.dll` / `assets/ForceBindIP64.exe` 做 PE 导入表与字符串分析：

| 对象 | 证据 | 结论 |
|---|---|---|
| BindIP64.dll 导出表 | export_rva=0x0，无任何导出函数 | 纯 DllMain 自启动式注入 DLL，无 API 可显式调用 |
| BindIP64.dll 导入表 | `GetEnvironmentVariableW`（kernel32）、`bind/connect/sendto/WSAConnect/WSASendTo`（WS2_32.dll）、`GetProcAddress` | 启动时读环境变量取 IP，并 hook Winsock 收发/连接函数 |
| BindIP64.dll 宽字符串 | `FORCEDIP`（UTF-16LE） | **环境变量名为 `FORCEDIP`** |
| ForceBindIP64.exe 导入表 | `SetEnvironmentVariableW` + 同样的 `FORCEDIP` 字符串 | ForceBindIP 启动目标前写 `FORCEDIP=<ip>` 到环境块 |

行为模型（据此确认）：

```
ForceBindIP64.exe <ip> <exe>
  └─ SetEnvironmentVariableW("FORCEDIP", ip)
  └─ CreateProcess(<exe>)            ← 子进程继承环境块（含 FORCEDIP）
       └─ 注入 BindIP64.dll → DllMain:
            ip = GetEnvironmentVariableW("FORCEDIP")
            hook bind/connect/sendto/WSAConnect/WSASendTo → 强制 bind(ip)
```

**对后注入路线的决定性推论**：任何由被绑定主进程派生的子进程，其环境块里**天然带有正确的 `FORCEDIP`**（环境继承）。因此：

1. 后注入只需 `CreateRemoteThread(LoadLibraryW, "...\BindIP64.dll")`，DLL 加载后自己读 `FORCEDIP`，**不需要知道 IP、不需要 ForceBindIP 参与、不需要改 DLL**；
2. `bind()` hook 是每次调用生效，晚注入只影响注入前已建立的连接，之后的连接全部被接管；
3. 32 位子进程注入 `BindIP.dll`，64 位注入 `BindIP64.dll`（按 PE 头选择，复用 `launcher.get_bitness` 逻辑）。

**无法覆盖的两种情况**（设计必须兜底）：

- **服务进程**：由 SCM 启动的服务不继承用户会话进程的环境，环境块中无 `FORCEDIP`，注入后 hook 到空 IP（DLL 大概率跳过绑定）。
- **拒绝注入的进程**：Chromium sandbox（restricted token / lowbox）、受保护进程等，`OpenProcess`/`CreateRemoteThread` 可能失败或加载即被拦截。

---

## 3. 可行性评估与路线推荐

### a) 轮询发现子进程 + 远程注入 BindIP64.dll —— ✅ 推荐（v1 核心）

- **可行性**：上述证据表明注入生效条件仅为"目标环境块有 FORCEDIP" + "能 OpenProcess/CreateRemoteThread"。管理员权限下对同用户普通进程基本必成。
- **实现**：NetPicker 侧自建注入器（`ctypes` + kernel32/ntdll，无需第三方依赖）。启动时主进程已在 `FORCEDIP` 环境下；监控线程周期（500ms~1s）扫描进程树，对新出现的族内进程执行注入。
- **环境校验**：注入前用 `NtQueryInformationProcess(ProcessEnvironmentBlock)` 读目标环境块确认 `FORCEDIP` 存在；缺失（服务进程等）则不注入、转告警。避免盲注造成"假绑定"。
- **代价**：约 300–500 行 Python + 严格测试；风险是注入时序（极早起连的子进程首连可能漏绑，但 bind hook 对后续所有连接生效，Chromium network service 会重建连接，实际影响小）。
- **失败面**：sandbox 子进程注入失败 → 由路线 d 告警暴露，用户可感知。

### b) Job Object 圈进程树 —— ✅ 推荐（v1 辅助，与 a 组合）

- 只解决**生命周期与枚举**：`KILL_ON_JOB_CLOSE` 保证主进程退出时族内进程一并收尾；`JobObjectBasicProcessIdList` 给出**准确的实时进程树成员清单**（比 psutil `ppid` 可靠——ppid 会因父进程退出/进程名伪装而失真，且 Job 能捕获"父进程已死但子进程仍在"的孤儿成员）。
- 不解决注入，本身不碰网络。约 100 行代码，低风险。**必须配合 `JOB_OBJECT_EXTENDED_LIMIT_INFORMATION` 并在创建时设置 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`**。
- 注意：FBI 包装进程是启动入口，Job 应包裹 FBI 进程；部分应用（Chromium）自己创建 Job，Windows 不允许进程同时属于两个 Job（Win8+ 嵌套 Job 可缓解），需要容错：加入 Job 失败仅记录，不阻断启动。

### c) WFP 按进程绑定出口 —— ❌ 不推荐（v2 备选，仅当 a 实测失败率不可接受）

- 需要内核态 callout 驱动或 WFP 重定向层：C/C++ 驱动开发、**WHQL/attestation 签名（EV 证书 + 微软门户提交）**、HVCI 机器上无签名驱动直接拒绝加载、每装一次驱动都是系统级风险。
- 工程量数月级，与当前"纯 Python + tkinter、免安装"的产品形态冲突。
- 结论：**v1 不做**。若 v1 上线后注入成功率 < 90% 或用户反馈 sandbox 应用普遍失守，再立项 v2（届时优先评估现成开源 WFP 重定向驱动如 `Windivert`/`Proxifier` 类方案的授权与形态）。

### d) 应用族判定 + 出口告警（不改变绑定能力）—— ✅ 推荐（v1 兜底，永远在场）

- 已有能力：`monitor/sampler.py` 按"连接本地 IP 归属网卡"判定真实出口（`judge()`，无需管理员）。把判定粒度从"单 exe"升级为"族"即可。
- 兜底触发条件（满足任一即该成员标记为"未能绑定，仅告警"）：
  1. 注入器 `OpenProcess`/`CreateRemoteThread`/`LoadLibraryW` 任一步失败；
  2. 目标环境块无 `FORCEDIP`（服务进程、独立启动）；
  3. 注入成功但监控发现其仍有连接走错网卡（注入未生效或 hook 被绕过）；
  4. 族成员不是由 NetPicker 启动链派生的（用户手动启动了主 exe）。
- **路线组合结论**：**v1 = a + b + d**；**v2（备选）= c**。d 是永久的正确性保险，不是临时降级。

---

## 4. 数据模型

### 4.1 设计原则

- **不破坏现有 config.json**：现有结构 `{"<guid>": [app...], "__adapter_names": {...}}` 原样保留；新增顶层保留键 `__families`。加载旧配置无需迁移。
- 族成员用**匹配规则**而非只有路径：子服务可能从不同路径启动、可能是服务、可能改名，只有"规则"能在运行期匹配到。
- 每个成员记录**来源与置信度**：UI 展示"为什么推荐它"，也是后续静默发现的审计依据。

### 4.2 JSON Schema（`__families`）

```jsonc
{
  // ……现有结构不动……
  "<adapter-guid>": [ { "name": "GameViewer", "exe_path": "D:\\G\\GameViewer.exe", "args": [], "family": "fam_a1b2" } ],
  "__adapter_names": { "<adapter-guid>": "以太网" },

  "__families": {
    "fam_a1b2": {
      "schema": 1,
      "id": "fam_a1b2",                    // "fam_" + 8 位随机 hex
      "name": "GameViewer",                // 用户可见的族名（默认取主 exe 描述）
      "icon_exe": "D:\\G\\GameViewer.exe", // 取图标用的 exe
      "main_exe": "d:\\g\\gameviewer.exe", // 主程序（小写，冗余存便于校验）
      "members": [
        {
          "match": "path",                 // path|prefix|name|cmdline|service
          "value": "d:\\g\\gameviewer.exe",
          "label": "GameViewer 主程序",
          "source": "user",                // user|child_tree|same_dir|service|signature|version_info
          "confidence": "high",            // high|medium|low
          "enabled": true,
          "origin_exe": "d:\\g\\gameviewer.exe"   // 发现时的参照主程序
        },
        {
          "match": "name",
          "value": "gameviewerserver.exe",
          "label": "GameViewerServer 服务进程",
          "source": "child_tree",
          "confidence": "high",
          "enabled": true,
          "origin_exe": "d:\\g\\gameviewer.exe"
        },
        {
          "match": "service",
          "value": "GameViewerSvc",
          "label": "Windows 服务 GameViewerSvc",
          "source": "service",
          "confidence": "medium",
          "enabled": true,
          "origin_exe": "d:\\g\\gameviewer.exe"
        }
      ],
      "created": 1773000000,
      "updated": 1773000000
    }
  }
}
```

匹配规则语义（运行期按顺序尝试，命中即算族成员）：

| match | 语义 | 典型用途 |
|---|---|---|
| `path` | exe 绝对路径精确匹配（大小写不敏感） | 主程序、固定位置的服务 exe |
| `prefix` | exe 路径前缀（目录级）匹配 | 同目录组件（`value` 以 `\` 结尾） |
| `name` | 进程映像名匹配（如 `gameviewerserver.exe`） | 服务/组件可能被移动路径或从 bin\ 启动 |
| `cmdline` | 命令行包含子串（如 `--type=utility --utility-sub-type=network.mojom.NetworkService`） | 精确圈定 Chromium network service |
| `service` | Windows 服务名，解析 `Win32_Service.PathName` 得到二进制路径后按 path 处理 | SCM 启动的伴生服务 |

与绑定的关系：**族本身不直接持有网卡**。绑网卡仍挂在应用条目上（现有结构）；应用条目新增可选 `family` 字段引用族 id。同一族可被多张网卡上的多个应用条目引用（如用户在 A 卡绑了主程序、在 B 卡绑了另一个入口——不推荐但结构允许；UI 上引导"族只绑一张卡"）。启动任一含 `family` 的应用时，族逻辑激活。

`storage.py` 改动点：新增 `load_families(config)` / `save_family(config, family)` / `delete_family(config, family_id)` 三个纯函数，`load_config`/`save_config` 完全不动（`__families` 随 dict 整体读写）。

---

## 5. 自动发现算法

输入：用户拖入的 exe（可能经 .lnk 解析）。输出：按置信度分级的候选成员列表。

### 5.1 发现手段（按执行顺序）

```
S1 主程序自我登记        拖入的 exe 本身 → {match:path, confidence:high, source:user}
S2 静态同目录扫描        扫描主 exe 同目录及一级子目录的 *.exe
                         （跳过 uninstall/crash/updater/dotnet 等噪音名）
S3 PE 版本信息比对       读每个候选的 VS_VERSION_INFO：
                         CompanyName == 主 exe 的 CompanyName → 升级置信度
                         ProductName 相同或互为前缀 → 升级置信度
S4 数字签名比对          WinVerifyTrust / cryptography 取签名者 CN，
                         与主 exe 签名者一致 → 升级置信度
S5 Windows 服务扫描      Get-CimInstance Win32_Service（或 OpenSCManager 枚举），
                         PathName 中的二进制落在主目录 / 同签名者 / 同发布者 → 候选 {match:service}
S6 运行期子进程树        若主程序正在运行：psutil.Process.children(recursive=True)，
                         每个子进程记 exe 路径、映像名、cmdline（Chromium network service
                         靠 cmdline 特征识别）→ {confidence:high, source:child_tree}
S7 运行期连接归属        对 S6 的每个子进程查现有连接（psutil.net_connections），
                         有外网连接的子进程标记 "活跃"，UI 置顶展示
```

### 5.2 置信度分级与默认勾选

| 置信度 | 判定条件（满足其一） | 默认勾选 |
|---|---|---|
| **高** | S6 实测子进程树成员；或 S2+S3（同目录且 CompanyName 一致）；或 S5 服务且二进制同目录 | ✅ 勾选 |
| **中** | S5 服务但二进制不在主目录且签名一致；S2+S4（同目录同签名但无版本信息）；主 exe 的兄弟目录且父目录名与产品相关 | ✅ 勾选但 UI 标注"待确认" |
| **低** | 仅 S2 同目录、发布者信息不一致；文件名与主程序同前缀但无其他佐证 | ❌ 不勾选，折叠进"更多可能的程序" |

噪音排除规则：`uninstall/unins/setup/update/upgrade/crash/report/dotnet/vc_redist/setup64` 等名字的 exe 永不进入候选；系统目录（`C:\Windows\`）下的 exe 永不进入候选。

### 5.3 未运行过的应用（退化路径）

S6/S7 不可用时：仅执行 S1–S5 静态发现。此时：
- 高置信度成员（同目录同发布者、服务）照常推荐；
- 对话框明确告知"当前只扫描了安装目录，部分子程序可能在运行后才会出现"；
- **运行期补发现**：族激活后的 10 分钟内，启动器持续用 S6 观察新子进程；命中族匹配规则的自动纳入（`enabled=true, source=child_tree`），仅记录不弹窗；未命中规则的"陌生子进程"若出现外网连接，触发一次轻量提示（见 §6），由用户决定是否纳入族。

---

## 6. UI 交互设计

### 6.1 交互流程（Mermaid）

```mermaid
flowchart TD
    A[用户拖入图标到网卡卡片] --> B{解析 .lnk → 主 exe}
    B --> C[后台线程运行发现算法 S1–S7<br/>主界面立即显示启动中，不阻塞]
    C --> D{发现候选成员?}
    D -- 无 --> E[照旧：仅绑定主程序<br/>卡片不显示族徽标]
    D -- 有 --> F[弹出'应用族'确认卡<br/>列出成员: 图标+名字+依据+勾选<br/>高/中置信度默认勾选]
    F -->|一键全绑| G[保存 __families + 应用条目带 family 字段]
    F -->|用户取消| H[仅绑定主程序, 不建族<br/>下次拖入不再弹]
    G --> I[启动器: Job Object 圈住进程树]
    I --> J[子进程哨兵: 每 0.5s 扫描族成员新进程]
    J --> K[注入 BindIP64.dll<br/>环境校验 FORCEDIP → 注入 → 记录结果]
    K -- 成功 --> L[监控: 族视图全绿]
    K -- 失败/走错线 --> M[族告警: 'GameViewerServer 的流量正从 X 网卡发出'<br/>附一键重试注入按钮]
    J -->|发现陌生联网子进程| N[卡片角标'发现新关联程序 1 个'<br/>点击可纳入族]
```

### 6.2 确认对话框线框（首次拖入）

```
┌─────────────────────────────────────────────────────────────┐
│  [icon]  GameViewer 可能还包含这些一起工作的程序              │
│          绑定网卡「以太网」时，勾选的程序会使用同一条线路。    │
│                                                              │
│  ☑ [icon] GameViewer           主程序              已选      │
│  ☑ [icon] GameViewerServer     随主程序一起启动     高       │
│           └ 依据：运行时由 GameViewer 启动               │
│  ☑ [icon] GameViewerUpdateSvc  Windows 服务        中       │
│           └ 依据：系统服务，程序来自同一目录             │
│  ☐ [icon]   QtWebEngineProcess 待确认                     │
│           └ 依据：同一安装目录（发布者不同）             │
│                                                              │
│  ▸ 更多可能的程序 (3)          ← 低置信度折叠               │
│                                                              │
│      [ 全部勾选 ]  [ 取消 ]   [ 保存并绑定 (3) ]            │
└─────────────────────────────────────────────────────────────┘
```

文案原则：
- **不吓用户**：全文不出现"封号""危险""失败"等词；用"一起工作的程序""同一条线路"。
- **依据可见**：每个成员都给一句人话依据（"运行时由 XX 启动"/"系统服务"/"同一安装目录"），这是用户建立信任的关键。
- **默认动作安全**：`保存并绑定 (N)` 显示勾选数；"全部勾选"只勾高/中置信度，低置信度需用户展开后手动勾。

### 6.3 族卡片（绑定后的常驻管理入口）

```
┌─ 网卡「以太网」───────────────────────────────────────┐
│  [icon] GameViewer          ▶ 启动        ⋯          │
│  ── 应用族 · 3 个程序 ─────────────────────────────  │
│   ● GameViewer          走「以太网」 ✓               │
│   ● GameViewerServer    走「以太网」 ✓               │
│   ⚠ GameViewerUpdateSvc 走了「WLAN」 ✗ [重试绑定]     │
│   ＋ 管理族成员…                                       │
└───────────────────────────────────────────────────────┘
```

- 族状态取**成员最差值**（有 ⚠ 整族显示 ⚠），点击成员行展开连接明细（复用 monitor/ui.py 的连接列表组件）。
- "管理族成员…" 重新打开 §6.2 对话框（可增删、改勾选、删除整个族）。
- 角标提示"发现新关联程序"用非模态小气泡，避免打断。

---

## 7. 验证方案

### 7.1 机制级验证（开发期）

| 用例 | 步骤 | 通过标准 |
|---|---|---|
| V1 后注入生效 | 用 ForceBindIP 启动记事本类工具（如多进程 wget 替身/自写 echo_server.py），对其子进程注入 | 注入后 `listdlls`/`psutil.Process(pid).dll_maps()`（或加载标志轮询）可见 BindIP64.dll；新连接的本地 IP == FORCEDIP |
| V2 Chromium 子进程 | 经 NetPicker 启动 Edge，注入 network service 子进程 | 新建连接走绑定网卡；记录注入成功率（目标 >90%） |
| V3 服务进程 | 构造 SCM 服务伴生进程 | 环境校验发现无 FORCEDIP → 不注入、转告警（d 路线） |
| V4 Job 树收尾 | 启动族 → 杀 NetPicker | 族内进程全部退出（KILL_ON_JOB_CLOSE） |
| V5 孤儿进程 | 父进程退出后子进程仍活 | Job PID 列表仍能枚举到该子进程并完成注入 |

### 7.2 用户级验收标准（上线判定）

1. 拖入图标 → 出现族确认卡，高/中置信度成员默认勾选，≤3 秒内呈现（静态发现为主）。
2. 启动后 60 秒内，族内**每一个**有外网连接的进程，其全部非环回连接的本地 IP 都属于绑定网卡（复用 `sampler.judge()`，判定单位从 exe 升级为族）；达到此标准的族显示"全部走指定线路"。
3. 任何族成员出现走错线连接，1 个采样周期（≤2s）内产生族级告警（`Alert` 扩展 `family_id` 字段），并给出可操作按钮（重试注入/移出族）。
4. 回归：不含 `family` 字段的旧配置行为与现在完全一致（现有 `tests/test_netpicker.py` 全绿）。

---

## 8. 任务分解（按实现顺序）

| ID | 任务 | 涉及文件 | 依赖 | 验收 |
|---|---|---|---|---|
| T01 | 族数据模型与存储：`__families` 读写、`AppFamily`/`FamilyMember` dataclass、匹配规则求值纯函数 | `storage.py`、新增 `family.py`、`tests/test_family.py` | 无 | 单测：新旧配置互读不丢字段；match 五种规则求值正确 |
| T02 | Job Object 包装器：启动后圈树、PID 枚举、KILL_ON_JOB_CLOSE | `launcher.py`（`launch_bound` 后挂 Job）、新增 `family_job.py` | 无 | 手测 V4；单测 mock ctypes 路径 |
| T03 | 发现引擎：S1–S7 静态+运行期发现、置信度分级、噪音排除 | 新增 `discovery.py`、`tests/test_discovery.py` | T01 | 对本机真实应用（Edge/千牛）产出合理候选；单测覆盖分级与噪音表 |
| T04 | 注入器：ctypes OpenProcess/VirtualAllocEx/WriteProcessMemory/CreateRemoteThread(LoadLibraryW)、PE 位数判别（复用 `launcher.get_bitness`）、FORCEDIP 环境校验（读 PEB） | 新增 `injector.py`、`tests/test_injector.py`（mock 层） | 无 | 手测 V1–V3；注入结果结构化返回（成功/无环境/拒绝访问） |
| T05 | 子进程哨兵线程：0.5s 轮询 Job PID 列表 ∪ psutil 进程树，命中族规则 → 调注入器；失败 → 生成告警事件 | 新增 `family_sentinel.py` | T02 T04 | 手测 V5；连续 1h 无句柄/内存泄漏 |
| T06 | 族级监控判定与告警：`ProcTraffic` 增加 `family_id`，`judge()` 结果按族聚合取最差值，`Alert` 增加 `family_id` 与"可重试"标记 | `monitor/sampler.py`、`tests/test_monitor.py` | T01 | 单测：族内一成员走错线 → 族告警；验收 §7.2-3 |
| T07 | 族确认对话框与管理面板（§6.2/§6.3），拖入链路接入发现引擎 | `app.py`（`on_drop_files`/`AdapterCard`）、新增 `family_ui.py` | T03 T06 | GUI 冒烟：`tests/gui_smoke.py` 扩展拖入路径 |
| T08 | 卡片族视图与告警操作（重试注入、纳管新子进程角标） | `app.py`、`monitor/ui.py` | T07 | 手测：告警行点重试后转绿 |
| T09 | 回归 + 验收测试：旧配置兼容、全流程验收（§7.2 四条） | `tests/` 全部 | T01–T08 | 现有测试全绿 + 新验收清单通过 |

依赖链：T01 → (T03, T06, T07)；T02+T04 → T05 → T08。T01/T02/T04 可并行启动。

---

## 9. 类图

```mermaid
classDiagram
    class AppFamily {
        +str id
        +str name
        +str icon_exe
        +str main_exe
        +FamilyMember[] members
        +match(proc) bool
        +enabled_members() FamilyMember[]
    }
    class FamilyMember {
        +MatchKind match   % path/prefix/name/cmdline/service
        +str value
        +str label
        +Source source     % user/child_tree/same_dir/service/signature/version_info
        +Confidence confidence
        +bool enabled
    }
    class FamilyStore {
        +load_families(config) dict
        +save_family(config, family)
        +delete_family(config, id)
    }
    class Discovery {
        +discover(exe_path) Candidate[]
        -scan_same_dir()
        -read_version_info()
        -compare_signature()
        -scan_services()
        -walk_child_tree(pid)
    }
    class Injector {
        +inject(pid, dll_path) InjectResult
        -check_forcedip_env(pid) bool
        -get_bitness(exe) int
    }
    class FamilySentinel {
        +Thread thread
        +start_watching(family, job)
        -poll_job_pids()
        -on_new_pid(pid)
        +events Queue
    }
    class JobWrapper {
        +assign(pid)
        +query_pids() int[]
        +close kills tree
    }
    class Sampler {
        +ProcTraffic[] procs
        +judge_by_family(families, procs) FamilyStatus[]
    }
    class FamilyStatus {
        +str family_id
        +RiskLevel worst
        +MemberStatus[] members
    }

    AppFamily "1" *-- "1..n" FamilyMember
    FamilyStore ..> AppFamily : 序列化到 config.json
    Discovery ..> AppFamily : 生成候选
    FamilySentinel --> JobWrapper : 轮询 PID
    FamilySentinel --> Injector : 注入新进程
    FamilySentinel --> AppFamily : 按规则匹配
    Sampler ..> AppFamily : 族聚合判定
    Sampler ..> FamilyStatus : 产出
```

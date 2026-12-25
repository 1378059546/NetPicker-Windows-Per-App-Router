# NetPicker — Windows 按应用分流与断网工具（WFP 内核驱动）

**简体中文** | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md)

Windows 平台基于 **WFP（Windows Filtering Platform）内核驱动** 的按应用分流与断网工具：为不同应用指定出口网卡，规则在内核层生效；目标网卡不可用时 fail-closed 直接阻断，绝不回落到默认网卡。界面使用 PySide6 + Qt Quick（FluentWinUI3 深色主题）。可作为 ForceBindIP 的开源替代方案。

> 当前为 **测试签名版**：驱动未经过 Microsoft 正式签名/WHQL，仅适合个人或内部测试机器使用；安装前需要关闭 Secure Boot 并开启 Windows 测试模式。详见[安全说明与已知限制](#安全说明与已知限制)。

## 目录

- [功能亮点](#功能亮点)
- [界面预览](#界面预览)
- [快速开始](#快速开始)
- [使用指南](#使用指南)
- [环境配置与源码运行](#环境配置与源码运行)
- [构建与打包](#构建与打包)
- [目录结构](#目录结构)
- [常见问题](#常见问题)
- [安全说明与已知限制](#安全说明与已知限制)
- [相关文档](#相关文档)
- [许可证](#许可证)

## 功能亮点

- **内核级按应用分流**：WFP `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` + `ALE_AUTH_CONNECT` 阻断 + 出站守卫；不依赖代理、回环转发或常驻监控。UDP 绑定改写与 TCP 连接改写均在内核完成。规则按完整规范路径匹配，同名 exe 位于其他目录不会误伤。
- **内核级应用断网**：零目标 strict 规则配合 `FwpsFlowAbort0`，既阻断新连接，也立即中止已建立的 TCP/UDP 连接。
- **Fail-closed 不回退**：目标网卡掉线、禁用、缺少对应地址族或新流程本地地址不匹配时只阻断绑定应用，绝不回落到默认网卡；未绑定应用不受影响。
- **关联进程自动打包**：绑定或断网主程序时递归扫描整个产品安装根目录中的更新器、辅助程序、服务与子进程（不再限制 8 个，仅受 512 条规则剩余预算约束；系统自带的 %SystemRoot% 二进制永不自动加入）；运行期间持续发现新出现的关联进程并自动回填规则。列表默认折叠为“N 关联”，支持整组切换模式/改绑/恢复，也可单独操作某个关联行。
- **应用选择窗口**：左侧列出本机已安装应用（解析开始菜单/桌面快捷方式）与运行中应用，支持搜索、全部/运行中/已安装筛选和多选；右侧显示已选列表；支持 Windows 系统原生文件选择窗口手动添加任意 `.exe`/`.lnk`。
- **按目标网卡过滤列表**：分流列表只显示绑定到当前所选目标网卡的应用；其他网卡的应用隐藏并提示数量，切换网卡不会改动已有绑定。
- **多语言界面**：在「设置 → 界面语言」中即时切换 简体中文 / English / 日本語 / Deutsch / Français / Español / Italiano / 한국어；立即生效并保存到 `settings.json`，重启后保持。
- **实时监控**：逐应用上下行速率（管理员权限下的 TCP ESTATS）、网卡实时速率/近 60 秒曲线、按网卡累计流量（可重置，跨重启保存）、活跃连接列表。
- **托盘与自启**：单实例、规则持久化并自动加载；退出释放驱动规则但保留配置；支持关闭到托盘驻留与高权限开机自启任务。
- **规则预算**：分流与断网共享最多 512 条内核规则，关联进程同样占用名额。

## 界面预览

![应用分流](docs/images/screenshot-split.png)

*应用分流：列表只显示当前目标网卡的应用，“添加应用”位于列表卡片标题栏；关联进程默认收起为“N 关联”。*

![添加应用](docs/images/screenshot-picker.png)

*添加应用：搜索/筛选/多选本机应用，右侧确认已选列表，可调用系统原生文件选择窗口。*

![应用断网](docs/images/screenshot-block.png)

*应用断网：从运行中应用拖入右侧，或使用“选择应用”/“手动选择”添加程序。*

## 快速开始

### 系统要求

- Windows 10 22H2 / Windows 11（64 位；已在 Windows 10 22H2 VM 与 Windows 11 宿主机验证）
- 具有管理员权限的账户
- **Secure Boot 已关闭**（测试签名驱动限制）
- **Windows 测试模式（testsigning）已开启**（安装脚本会处理，需要重启）
- 若开启 BitLocker/设备加密，请先备份恢复密钥或暂停保护
- 最终用户只需分发包中的 `NetPicker.exe`，无需安装 Python 或运行库

### 安装测试版

1. 获取测试版分发包（例如 `NetPicker-friend-test.zip`），**完整解压**到固定目录（如 `D:\NetPicker`），不要只复制 `NetPicker.exe`。包内包含 `NetPicker.exe`、`tools\rulectl\wfp_setup.exe`、`build\poc0\NetPickerWfp.sys`、`NetPickerWfp.inf`、测试证书及安装/卸载脚本。
2. 双击 `1-安装测试版.cmd`，在 UAC 提示中点击“是”。脚本会：
   - 检查 Secure Boot 是否已关闭，未关闭时提示先进入 BIOS/UEFI 关闭；
   - 将测试证书导入“本地计算机\受信任的根证书颁发机构”和“受信任的发布者”；
   - 执行 `bcdedit /set testsigning on` 开启测试模式，并提示立即或稍后重启；
   - 重启后再次双击 `1-安装测试版.cmd`：注册并启动内核驱动服务 `NetPickerWfpPoc0` 和过滤服务 `NetPickerWfpAgent`，随后启动 `NetPicker.exe`。
3. 桌面右下角出现“测试模式”水印属于正常现象。安装完成后不要重新开启 Secure Boot，否则驱动无法加载。
4. NetPicker 启动时会自动请求管理员权限；同一时间只允许运行一个实例，重复启动会激活已有窗口。

### 卸载与恢复

双击 `2-卸载恢复.cmd`，按提示关闭 NetPicker、删除驱动与过滤服务、移除测试证书并关闭测试模式（通常需要重启）；重启后按需进入 BIOS 重新开启 Secure Boot。

### 手动检查驱动/服务（可选）

若只是替换新版 `NetPicker.exe`，保留原有驱动和服务，退出旧 GUI 后替换并重新启动即可。以管理员身份执行：

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

如需重载驱动：先停止 `NetPickerWfpAgent`，再停止 `NetPickerWfpPoc0`（否则 `sc stop` 会返回 1051），然后依次启动；驱动卸载时会清理流上下文并注销 callout，重载后 `rulectl.py status` 应显示 `bfeReady: 1`。若驱动或服务尚未安装，请先按[安装测试版](#安装测试版)完成，或参考 [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md)。

## 使用指南

### 应用分流

1. **选择目标网卡**：在右侧“目标网卡”卡片顶部下拉选择出口网卡（USB / 有线 / Wi-Fi 等），点击刷新按钮可重新枚举网卡。卡片下方显示网卡状态、实时速率、近 60 秒曲线及累计上下行流量；点击“重置”可清零全部网卡的累计统计（不影响实时速率、连接与规则）。
2. **添加应用**：
   - 点击“已绑定应用”列表卡片标题栏右侧的“添加应用”按钮（位于列表正上方）；
   - 或者直接把 `.exe` / `.lnk` 从资源管理器拖到列表区域。
   - 选择窗口左侧列出本机应用：已安装应用来自开始菜单/桌面快捷方式解析，并与当前运行中的应用合并；支持搜索以及“全部 / 运行中 / 已安装”筛选，点击即可多选；右侧“已选应用”可在确认前逐个移除。窗口顶部显示当前目标网卡。
   - 点击“浏览文件…”打开 Windows 系统原生文件选择窗口添加列表中没有的程序；点击“确定绑定”后立即绑定到当前目标网卡并返回分流页。`.lnk` 会自动解析为真实 `.exe` 路径。
3. **列表按当前网卡过滤**：左侧“已绑定应用”只显示绑定到当前所选目标网卡的应用；绑定在其他网卡的应用会隐藏，并在卡片副标题、底部提示条或空状态中显示隐藏数量。切换目标网卡只切换显示的列表，不会改动已有绑定关系。
4. **严格 / 兼容模式**：每条规则可点击“模式”切换（对主程序操作会同步整组关联规则）：
   - **严格（默认）**：改写通配绑定与显式单播绑定（适合 TIM、QQ、游戏等显式绑定本地网卡的 UDP 应用）；
   - **兼容**：只改写通配绑定，显式绑定到非目标地址的连接会被 fail-closed 阻断而不会回落默认网卡。
   - 两种模式都不会在失败时回退默认网卡。
5. **关联进程自动打包**：绑定主程序时递归扫描同一产品的整个安装根目录，把其中的更新器、辅助程序、包管理组件等一并绑定到当前目标网卡（不设 8 个上限，仅受 512 条规则剩余空间约束；%SystemRoot% 下的系统二进制不会自动加入）。运行期间后台持续检查新启动的辅助进程、子进程和 Windows 服务并自动回填缺失规则。列表默认只显示主程序行，主程序行显示“N 关联”胶囊，点击展开/收起该组关联程序（展开行带“关联”标记）。改绑主程序或切换模式会同步整组；删除主程序会移除整组，单独删除关联行只移除它；已经单独断网的关联程序保持断网；空间不足会优先保障主程序并提示。
6. **实时数据与连接**：规则行显示目标地址、协议、状态与实时上下行速率；下方“实时连接”卡片显示已绑定应用的活跃套接字，并列出尚未被规则覆盖、且有非回环流量的进程/服务（区分主程序、服务、辅助程序、子进程及系统程序/预算不足原因）；绑定应用的本地源地址不是目标地址的旧连接会被标记，可点“断开旧连接”让它们按当前规则重连。逐应用速率依赖管理员权限下的 TCP ESTATS（IPv4 TCP 连接）；纯 UDP、仅 IPv6 或空闲连接可能显示 `0 B/s`；网卡级实时速率来自系统计数器。
7. **规则生效时机**：新添加的分流规则默认使用严格模式并立即生效；打开软件会自动加载 `rules.json` 并重新下发。添加、改绑或切换模式后，应用已建立的老连接/旧 socket 可通过“实时连接”卡片的“断开旧连接”中止（驱动 `FwpsFlowAbort0` + IPv4 TCP `SetTcpEntry` 兜底），或完全退出并重启对应程序，从而按新规则重新连接；重启/中止前不会回落到默认网卡（严格模式下旧源地址会被内核守卫阻断）。

### 应用断网

- 左侧“本机应用”列出正在运行的桌面应用（可搜索）；把应用拖到右侧“已断网应用”即可立即切断其全部联网；也可以点击顶部“选择应用”或左侧“手动选择”打开 Windows 原生文件选择窗口添加 `.exe`/`.lnk`，或把外部文件直接拖入右侧卡片。
- 内核使用零目标 strict 规则配合 `FwpsFlowAbort0`：既中止已建立的 TCP/UDP 连接，也在 `ALE_AUTH_CONNECT` 拦截新连接。
- 加入断网时同样递归扫描整个产品安装根目录（不设 8 个上限，仅受 512 条规则剩余空间约束；%SystemRoot% 下的系统二进制不会自动加入）；列表默认折叠关联行，主程序行显示“N 关联”；拖回主程序或点击“恢复”会连同关联进程整组恢复，单独恢复关联行只恢复它；右侧“全部恢复”可清空断网列表。
- 断网列表保存在 `C:\ProgramData\NetPicker\blocked_apps.json`，与分流规则合并后在驱动中生效（每个断网应用对应一条零目标 strict 规则，与分流合计最多 512 条；空间不足时优先保障主程序并提示部分关联程序未加入）。
- **断网优先**：同一应用同时命中分流和断网时以断网规则为准；解除断网后，如果其分流规则仍然存在则自动恢复分流。
- **注意**：关联进程中可能包含被其他软件共用的组件（如 `WindowsPackageManagerServer.exe`、`winget.exe`），断网后本机同名程序的联网也会受影响；不需要时可在右侧列表展开主程序的“N 关联”后单独“恢复”。

### 设置与托盘

- **开机自启**：创建高权限登录计划任务 `NetPickerAutostart`，登录后以 `--minimized` 启动到托盘；取消勾选即删除任务。
- **关闭窗口时最小化到托盘**：勾选后点击关闭仅隐藏到托盘，规则继续生效；左键/双击托盘图标显示主界面，右键可选择“显示主界面”或“退出并释放规则”。
- 未勾选时关闭会弹出确认并退出；退出（或托盘“退出并释放规则”）会清空驱动规则与持久化规则 blob，但保留 `rules.json` / `blocked_apps.json`，下次打开会自动加载并恢复。
- **界面语言**：在「设置」页“界面语言”下拉框选择 简体中文 / English / 日本語 / Deutsch / Français / Español / Italiano / 한국어，界面立即切换并自动保存，重启后保持当前语言。
- “设置”页可查看内核引擎状态、驱动版本、规则数量、改写/阻断计数以及开机自启与托盘状态。

### 数据与状态文件

| 路径 | 说明 |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | 分流规则（目标网卡地址、模式、关联组信息） |
| `C:\ProgramData\NetPicker\blocked_apps.json` | 断网应用列表（含关联组） |
| `C:\ProgramData\NetPicker\settings.json` | 自启、关闭到托盘、界面语言等偏好设置 |
| `C:\ProgramData\NetPicker\traffic_stats.json` | 各网卡累计上下行字节数（跨重启累加，可在界面重置） |
| `C:\ProgramData\NetPicker\icons\` | 应用图标缓存 |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | 驱动/服务持久化的规则 blob，`NetPickerWfpAgent` 在重启/BFE 重启后自动重放 |

备份或迁移时复制前四个 JSON 文件即可；规则总数上限为 512 条（分流与断网共享）。

## 环境配置与源码运行

### 开发环境要求

| 组件 | 版本 / 说明 |
| --- | --- |
| 操作系统 | Windows 10/11 x64（管理员权限） |
| Python | 3.12 x64（已验证 3.12.3） |
| GUI 运行时 | PySide6 6.12.1（Qt Quick / FluentWinUI3）、shiboken6 6.12.1 |
| 系统 / COM | psutil（已验证 7.2.2，>=5.9）、pywin32（已验证 312，>=306） |
| 打包（可选） | PyInstaller（已验证 6.22.3） |
| 驱动构建（可选） | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK、测试签名工具 |

当前 GUI 是自包含的 PySide6 应用；最终用户只需要分发包中的 `NetPicker.exe`，无需安装 Python。

### 获取源码并安装依赖

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

可选构建依赖：

```powershell
pip install pyinstaller
```

> 若通过代理访问 GitHub / PyPI，请先配置 `HTTP_PROXY` / `HTTPS_PROXY` 或 pip 镜像源。

### 运行源码 GUI

确保驱动与过滤服务已经安装并运行（参见[快速开始](#快速开始)与[驱动构建与安装](docs/wfp-poc0-build.md)），然后在仓库根目录执行：

```powershell
python netpicker_main.py
```

- 普通权限启动时会自动请求管理员权限并重启自身；单实例互斥 `Global\NetPickerGuiSingleton_v1`，重复启动会激活已有窗口。
- 启动后自动加载 `C:\ProgramData\NetPicker` 下的规则并下发驱动；使用 `--minimized` 可直接隐藏启动到托盘。
- **演示模式**：不读写真实规则、不触碰 WFP 驱动，适合界面调试与截图：

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2` 分别对应 应用分流 / 应用断网 / 设置。

### 检查驱动与规则状态

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

`status` 预期返回 `driverVersion: 2`、`bfeReady: 1`、`rulesLoaded: 1`（已下发规则时），`packetsRewritten` / `packetsBlocked` 会随流量增长。

### 驱动构建、安装与过滤服务（进阶）

- `scripts\build-poc0.ps1` 使用 MSVC `cl.exe` / `link.exe` 编译 `driver\driver.c` 与 `driver\callout.c`，生成测试签名驱动 `build\poc0\NetPickerWfp.sys` 并复制 `NetPickerWfp.inf`。脚本默认路径为 VS2019 Build Tools（MSVC 14.29）与 Windows Kits 10.0.19041.0；如本机版本不同，请调整脚本路径或打开 `driver\NetPickerWfp.vcxproj` 使用 Visual Studio + WDK 构建。
- 完整步骤与注意事项见 [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md)。常用管理员命令：

```powershell
# 开启测试模式（Secure Boot 需已关闭，重启后生效）
bcdedit /set testsigning on

# 注册并启动内核驱动服务
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# 安装并启动用户态过滤服务（NetPickerWfpAgent，自动重放规则）
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- 修改 `callout.c` 中的 WFP 层/回调后，需要同步重建 `tools\rulectl\wfp_setup.c` → `wfp_setup.exe`（编译命令见 `docs/wfp-poc0-build.md`）。

## 构建与打包

仓库提供 `packaging/NetPicker.spec`，将 QML 界面、图标和 PySide6 QML 运行时打入单个 `NetPicker.exe`。在仓库根目录执行：

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

输出为 `build\gui-dist\NetPicker.exe`。分发包还需要包含驱动/服务文件（见[安装测试版](#安装测试版)的完整目录），仅复制单个 exe 无法安装内核驱动。

## 目录结构

```text
NetPicker/
├─ netpicker_main.py         # Qt GUI 入口、单实例、管理员重启、--demo/--screenshot
├─ netpicker_qt.py           # Qt Quick 后端（属性/槽、采样、托盘、规则下发）
├─ netpicker_core.py         # 规则/断网持久化、合并、关联进程扫描、看门狗
├─ adapters.py / launcher.py # 网卡枚举与 .lnk 快捷方式解析
├─ qml/                      # Main.qml、pages/、components/（AppPicker、NpCard 等）
├─ driver/                   # WFP callout 驱动（driver.c/callout.c/.inf/.vcxproj）
├─ tools/rulectl/            # rulectl.py 与 wfp_setup.c/exe
├─ monitor/                  # TCP ESTATS 统计模块
├─ scripts/                  # 驱动构建、安装与卸载脚本
├─ packaging/NetPicker.spec  # PyInstaller 打包配置
├─ requirements.txt          # Python 运行依赖
├─ docs/                     # WFP 设计文档、兼容性矩阵、构建文档
└─ assets/                   # 应用图标
```

## 常见问题

**Q：为什么必须关闭 Secure Boot / 开启测试模式？**

A：当前驱动使用本地测试证书签名，未经过 Microsoft 正式签名/WHQL；Secure Boot 开启时测试签名驱动无法加载。桌面出现“测试模式”水印是正常现象。公开发行需要 EV 代码签名证书与 Microsoft attestation/WHQL。

**Q：启动后没有窗口，或重复启动没反应？**

A：先检查是否已有实例在运行（单实例会激活已有窗口），并确认以管理员权限运行；首次启动需要数秒加载驱动与规则。可查看 `%TEMP%\netpicker-qml.log` 与 `%TEMP%\netpicker-crash.log`。

**Q：为什么分流列表看不到刚添加的应用？**

A：列表只显示绑定到当前所选目标网卡的应用。请切换到对应目标网卡，或查看卡片副标题/底部提示中的“其他网卡 N 个已隐藏”。

**Q：为什么应用实时速率显示 0 B/s，但程序实际在联网？**

A：逐应用速率依赖管理员权限下的 Windows TCP ESTATS，只统计 IPv4 TCP 连接的字节增量；纯 UDP、仅 IPv6、未建立 TCP 连接或空闲应用会显示 `0 B/s`。网卡级实时速率与累计流量来自系统计数器，可用于判断整体流量。若应用排在多条规则之后而一直为 0，请更新到最新版本（已修复采样截断问题）。

**Q：为什么断网某个程序后，其他软件也断网了？**

A：可能自动打包了共用组件（如 `WindowsPackageManagerServer.exe`、`winget.exe`、通用更新器）。在“已断网应用”列表展开主程序的“N 关联”，单独“恢复”对应关联行即可。

**Q：网卡掉线或 IP 变化后，被绑定应用会走默认网卡吗？**

A：不会。分流规则 fail-closed：目标网卡不可用、缺少地址族目标或新流程本地地址不是目标地址时，只阻断该应用，不回退默认网卡；未绑定应用不受影响。网卡恢复或 IP 变化时，看门狗（约 0.18 秒）会自动跟随新主 IP 并恢复放行；旧连接可在“实时连接”卡片点“断开旧连接”中止，或重启应用。

**Q：修改规则、模式或网卡后，为什么老程序还走旧线路？**

A：Windows 在连接建立时选定出口，已有 socket/连接不会自动改绑。可在“实时连接”卡片点“断开旧连接”中止绑定应用的旧连接（驱动跟踪流 + IPv4 TCP 兜底），或完全退出并重启对应程序；中止/重启前旧源地址会被内核守卫阻断，不会回落到默认网卡。

**Q：支持 UWP 应用或所有游戏吗？**

A：UWP / AppContainer 包身份匹配尚未实现，且不在自动添加列表中；可尝试拖拽或浏览文件添加，但可能无法拦截其网络。部分反作弊/受保护进程也可能限制或拒绝测试签名驱动运行。

## 安全说明与已知限制

- 测试签名驱动与安装脚本仅用于受信任的个人或内部测试机；不要在存放敏感数据、受公司安全策略管理或开启 BitLocker 又不方便重启的电脑上安装；共享/多用户机器不要安装（PoC 阶段的 IOCTL 安全描述符较宽松）。
- UWP / AppContainer 包族匹配尚未实现；安装目录之外的系统服务或 COM 代理会在运行时按可执行文件/服务/子进程发现并报告，但 %SystemRoot% 下的系统二进制永不自动加入，仅在其拥有非回环流量时列为未覆盖项。
- 关联进程打包可能包含产品目录内被其他软件共用的通用组件，可能影响本机其他调用者；可在列表中单独移除或恢复。%SystemRoot% 下的系统二进制不会自动加入。
- 规则生效前已创建的显式绑定 UDP 流（部分游戏/IM）可能不在驱动跟踪表内；可用“断开旧连接”（跟踪流由驱动中止，IPv4 TCP 由 `SetTcpEntry` 兜底）或重启应用使其按新规则重连，期间由 fail-closed 守卫防止回落默认网卡。
- 逐应用实时速率仅支持 IPv4 TCP ESTATS；纯 UDP 或 IPv6 连接的逐应用速率可能显示 `0 B/s`，不代表没有分流。
- 规则总数上限为 512 条（分流 + 断网共享，关联进程也占规则名额）。
- 当前仅在 Windows 10 22H2 VM（含驱动停止/重载）与 Windows 11 宿主机验证；其他 Windows 版本及 ARM64 未验证。公开发行前仍需完成驱动正式签名、IOCTL ACL 收紧与安装器打包。

## 相关文档

- [docs/wfp-plan.md](docs/wfp-plan.md) — WFP 方案与总体设计
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — 兼容性矩阵、实现细节与验证记录
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — 驱动构建、安装与调试

## 许可证

本项目代码采用 MIT 许可证，详见 [`LICENSE`](LICENSE)。第三方组件（PySide6、psutil、pywin32 等）遵循各自许可证。

---

**简体中文** | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md) · [回到顶部](#netpicker)

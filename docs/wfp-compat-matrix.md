# NetPicker WFP 兼容性矩阵（PoC-3）

> 状态：PoC-1/PoC-2/PoC-3 已闭环（显式 bind strict、TCP connect 重定向、IPv6 改写、服务化自启动）；2026-12-17 新增 **ALE_AUTH_CONNECT 层 fail-closed 阻断 + 内核出站守卫（零看门狗窗口）+ 旧目标地址阻断 + 每地址族 cutoff + GUI 180ms 看门狗 + 托盘驻留/开机自启/.lnk 解析**；2026-12-18 修复 **显式绑定 UDP（TIM 等）泄漏**（AUTH_CONNECT 本地地址必须等于目标 + GUI 默认 strict/模式切换），已在隔离 VM 与宿主机验证；UWP/AppContainer 仍待补齐；2026-12-25 完成 **无泄漏加固（完整路径匹配、全产品目录扫描、运行时覆盖/回填、旧连接检测与中止）与驱动卸载/重载修复（清理流上下文、callout 注销重试）**，并在 Hyper-V VM 与宿主机回归验证（8 种界面语言与测试签名驱动限制说明保持不变）。  
> 测试日期：2026-12-12（本机）、2026-12-14（Hyper-V VM）、2026-12-17（Hyper-V VM + 宿主机）、2026-12-18（Hyper-V VM + 宿主机）、2026-12-22（VM + 宿主机）、2026-12-25（Hyper-V VM + 宿主机）  
> 环境：Windows x64，testsigning on，BFE running，WDK 10.0.19041 + VS2019 BuildTools  
> 驱动：`build/poc0/NetPickerWfp.sys`（KMDF control device `\\.\NetPickerWfp`，`driverVersion=2`；2026-12-25 构建 38,280 字节，SHA-256 前缀 `FB566006B3752C46`）  
> WFP 对象：1 provider + 1 sublayer + **8 callout + 8 filter**（BindRedirect V4/V6、ConnectRedirect V4/V6、AuthConnect V4/V6、OutboundGuard V4/V6）  
> Filter 注入：`tools/rulectl/wfp_setup.exe install-service`（`NetPickerWfpAgent`，自动启动，随 BFE 重启自愈）或 `wfp_setup.exe add --wait`（动态会话）

## 已验证证据

| 场景 | 目标进程 | 目标 IP | 结果 | 证据 |
|---|---|---|---|---|
| TCP connect (Python) | `python.exe` | `192.168.2.47`（以太网，可达） | PASS | `local ('192.168.2.47', 2356)`，连接成功；`packetsRewritten` 增加 |
| TCP connect (Python) | `python.exe` | `192.168.224.1`（vEthernet，不可达公网） | PASS（证明改写） | 本地绑定变为 `('192.168.224.1', ...)`，随后 `WinError 10051`；`packetsRewritten` 增加 |
| UDP connect (Python) | `python.exe` | `192.168.2.47` | PASS | `udp_local ('192.168.2.47', 51037)` |
| UDP connect (Python) | `python.exe` | `192.168.224.1` | PASS（证明改写） | `OSError WinError 10051`，改写计数增加 |
| 规则表 set-rule (filename) | `python.exe` | `192.168.224.1` | PASS | `set-rule ... both` 后 TCP/UDP 均被改写，`rulesLoaded=1` |
| 规则表 set-rule (full path) | `C:\Windows\System32\curl.exe` | `192.168.224.1` | PASS | `curl http://1.1.1.1` 失败 `curl (7) Could not connect`；`packetsRewritten=1`，`rulesLoaded=1` |
| clear-rules | - | - | PASS | `rulesLoaded=0`，后续不再命中规则（计数不再因规则增长） |
| PoC-0 callout 命中观测 | 任意触发 bind 的进程 | N/A | PASS | 动态添加 BFE filter 后 `bindRedirectV4Hits` 从 0 增长 |

### 应用实测补充（2026-12-12）

| 场景 | 目标进程 | 目标 IP | 结果 | 证据 |
|---|---|---|---|---|
| Chrome（bad NIC） | `chrome.exe` (headless) | `192.168.224.1` | PASS（证明改写生效） | `net::ERR_ADDRESS_UNREACHABLE`；`bindRedirectV4Hits` 增长，`packetsRewritten` 增长（62+） |
| Chrome（good NIC） | `chrome.exe` (headless) | `192.168.2.47` | PASS（命中/改写观测） | 进程退出 0；同一会话 `packetsRewritten` 持续增长（123+）；页面内容受本机环境影响偶现 `ERR_BLOCKED_BY_CLIENT`，但未出现 bad-NIC 的不可达错误 |
| Edge（bad NIC） | `msedge.exe` (headless) | `192.168.224.1` | PASS（命中/改写观测） | 规则命中后 `bindRedirectV4Hits/packetsRewritten` 显著增长（216/143）；headless 页面结果受本机 Edge 策略影响，不作为唯一判据 |
| Edge（good NIC） | `msedge.exe` (headless) | `192.168.2.47` | PASS（命中/改写观测） | 同会话计数持续增长；清规则后停止 |
| TIM（真实进程，安全验证） | `TIM.exe`（已运行） | `192.168.2.47`（正常网卡） | PASS（命中观测） | 16 秒内 `bindRedirectV4Hits` 1→13（有 bind 事件命中）；目标为正常网卡且未见 `packetsRewritten` 增长（可能无 wildcard bind 触发改写） |
| TIM（真实进程，反向验证） | `TIM.exe`（已运行） | `192.168.224.1`（不可达公网网卡） | PARTIAL | 6 秒内 `bindRedirectV4Hits` 1→6，但 `packetsRewritten=0`；说明 TIM 有 bind 命中，但当前 PoC 仅改写 IPv4 wildcard bind（显式/非 wildcard bind 不改写）。测试后已清除规则。 |

### 隔离 VM 验证（2026-12-14）

环境：Hyper-V Gen1 `NetPickerTest-Gen1`，Windows 10 22H2（10.0.19045.2965），4 vCPU / 8GB，Default Switch（guest `192.168.227.173`，host `192.168.224.1`），testsigning on，PoC 驱动测试签名加载成功，`wfp_setup.exe add --wait` 常驻。

| 场景 | 目标进程 | 目标 IP | 结果 | 证据 |
|---|---|---|---|---|
| 基线连通 | `curl.exe` | 默认网卡 | PASS | `http://192.168.224.1:8000/` → `code=200`，exit 0 |
| 规则→本机 NIC IP | `curl.exe` | `192.168.227.173`（本机） | PASS | `code=200`，`rulesLoaded=1`，`bindRedirectV4Hits` 3→6 |
| 规则→不存在 IP | `curl.exe` | `192.168.227.99`（非本机） | PASS（证明改写生效） | `code=000`、exit 7（连接失败），`packetsRewritten=2` |
| clear-rules 恢复 | `curl.exe` | - | PASS | `rulesLoaded=0`，再次请求 `code=200` |
| TCP（第二应用） | `powershell.exe`（Invoke-WebRequest） | `192.168.227.99` | PASS | 基线 `200`；规则下 `WebException: 无法连接到远程服务器`，`packetsRewritten` 3→5 |
| UDP | `powershell.exe`（UdpClient） | `192.168.227.99` | PASS | 基线收到 `ECHO:vmtest`；规则下 `Send` 报“无效的参数”，`packetsRewritten` 5→6 |
| 真实浏览器（GUI） | `msedge.exe` | `192.168.227.99` | PASS | 打开 `http://192.168.224.1:8000/` 后 `bindRedirectV4Hits` 587→664、`packetsRewritten` 6→83 |

结论：驱动/IOCTL/BFE 动态过滤/规则匹配/改写/清理全链路在干净 Win10 22H2 上可复现；已用 `curl.exe`（TCP）、`powershell.exe`（TCP+UDP）、`msedge.exe`（真实浏览器 GUI）三类应用验证按进程改写生效。VM 内 Edge headless 无法输出 DOM（`lines=0`，与 WFP 无关），后续真实应用请用 GUI 或换 Chrome/TIM。

### PoC-3：显式 bind + TCP connect 重定向（2026-12-14，VM）

本轮新增两件事：

1. `SET_RULES` 的 `mode` 生效：`compat` 只改写 wildcard bind（0.0.0.0），`strict` 连显式单播 bind 一起改写（loopback/组播/广播/链路本地一律跳过）。
2. 新增 `ALE_CONNECT_REDIRECT_V4` callout：对匹配规则的应用，在 TCP 建连时把 **源地址** 改成规则 IP（不改远端，不需要代理）。用于从不显式 bind 的应用（浏览器、IM 等）。

探针：`tools/rulectl/explicit_bind_test.py`（先 `bind(good_ip,0)` 再连接；可 tcp/udp）。

| 场景 | 规则 | 探针结果 | 计数变化 | 结论 |
|---|---|---|---|---|
| TCP 基线（显式 bind 本机 IP） | 无 | `bound 192.168.227.173` → `CONNECT_OK 200` | rewrites 0 | 基线正常 |
| TCP 显式 bind + `compat` → 不存在 IP | `python.exe → 192.168.227.99` | bind 成功，connect 报 `WinError 10049`（地址无效） | `connectHitsV4` +1，rewrites +1 | **connect 重定向单独生效**，未动显式 bind |
| TCP 显式 bind + `strict` → 不存在 IP | 同上 | bind 阶段直接失败（无 `bound`） | `bindHitsV4` +1，rewrites +1 | **strict 改写显式 bind 生效** |
| TCP `strict` → 本机 IP | `python.exe → 192.168.227.173` | `CONNECT_OK 200` | rewrites 不变 | 目标=现有源地址时幂等、不影响连通 |
| UDP 显式 bind + `compat` → 不存在 IP | 同上 | `UDP_REPLY ECHO:probe` | rewrites 不变 | UDP 不走上层 connect 重定向，compat 保持原 bind |
| UDP 显式 bind + `strict` → 不存在 IP | 同上 | `UDP_FAIL WinError 10049` | `bindHitsV4` +1，rewrites +1 | UDP 分流需 strict |
| Edge GUI + `compat` → 不存在 IP | `msedge.exe → 192.168.227.99` | 访问 `http://192.168.224.1:8010/?edge=bad123`，宿主 HTTP 日志**无该请求** | `connectHitsV4` 29，rewrites 90 | 真实浏览器被改写到坏网卡，请求发不出去 |
| Edge GUI + `compat` → 本机 IP | `msedge.exe → 192.168.227.173` | 访问 `?edge=good456`，宿主日志出现 `192.168.227.173 ... "GET /?edge=good456" 200` | 计数正常增长 | 源 IP 明确是 guest 网卡，链路真实可用 |

结论：`compat`/`strict` + bind/connect 两条路径语义符合预期；真实浏览器（不显式 bind）走 connect 重定向，显式 bind 应用（TIM 类）可用 strict 覆盖。host HTTP access log 提供了“请求是否真的出去”的独立判据，比仅看计数更硬。

### PoC-3 扩展：服务化 + 真实 IM + IPv6 改写（2026-12-14，VM）

本轮目标：把 PoC 从“手工挂 filter”推进到“可开机自启动的服务 + 多规则持久化”，并补上 IPv6 改写与 TIM 实测。

#### 1) 服务化（`NetPickerWfpAgent`）

`wfp_setup.exe install-service` 创建 `NetPickerWfpAgent`（AUTO_START，依赖 `NetPickerWfpPoc0` 驱动服务），服务内保持一个动态 BFE 会话，并每 15s 检查 sublayer 是否存在（BFE 重启后自动重建）。规则表由 `rulectl.py` 同时写入 `HKLM\SOFTWARE\NetPicker\RuleSetV1`，服务启动时自动重放。

| 场景 | 操作 | 结果 |
|---|---|---|
| 安装服务 | `wfp_setup.exe install-service` | `service created/started`，`sc qc` 显示 `AUTO_START` + `DEPENDENCIES: NetPickerWfpPoc0` |
| filter 存活 | 关闭所有 `wfp_setup add --wait` 进程 | `netsh wfp show state` 中 `NetPickerWfp Filter` 命中 8 项（provider/sublayer/4 callout/4 filter），状态接口 `bfeReady=1` |
| 多规则 UX | `add-rule python.exe 192.168.227.99 tcp compat` + `add-rule python.exe 2001:db8::99 both compat` → `list-rules` | 2 条规则，最多 32 条；按 `app+proto` 去重 |
| 服务重启自愈 | `Restart-Service NetPickerWfpAgent` 后立即探测 | 规则从注册表重放，探测仍被改写（`packetsRewritten` 继续增长） |
| 开机自启动 | 带 1 条规则重启 guest | `NetPickerWfpAgent`/`NetPickerWfpPoc0` 均 Running，`rulesLoaded=1`；探测 `CONNECT_FAIL WinError 10049`，`packetsRewritten` +1（规则已自动生效） |
| 删除规则 | `remove-rule python.exe` | `list-rules` 为空，`rulesLoaded=0`，系统恢复默认 |

#### 2) TIM 实测（服务路径）

| 场景 | 规则 | 结果 |
|---|---|---|
| TIM → 不存在 IP | `TIM.exe → 192.168.227.99 both compat` | 25s 内 TIM 进程在，但 `Get-NetTCPConnection` 的 Established = **0** |
| TIM → 本机 IP | `TIM.exe → 192.168.227.173 both compat` | 25s 内 Established = **7**（443/80/8080 多连接），链路正常 |

结论：TIM 可以在无 strict 的情况下被 connect 重定向抑制/放行；坏网卡规则会让它完全连不上，符合“按应用切网”的预期。

#### 3) IPv6 改写

驱动新增 `ALE_BIND_REDIRECT_V6` / `ALE_CONNECT_REDIRECT_V6` 的源地址改写（与 v4 同语义）。测试用文档前缀 `2001:db8:1::/64`：host vEthernet `2001:db8:1::1`，guest `2001:db8:1::10`，host 上 `python -m http.server 8011 --bind ::` 提供 IPv6 HTTP。

| 场景 | 规则 | 探针结果 | 计数变化 | 结论 |
|---|---|---|---|---|
| 基线（显式 bind v6） | 无 | `bound 2001:db8:1::10` → `CONNECT_OK 200` | rewrites 不变 | v6 链路正常 |
| wildcard bind v6 → 坏 v6 | `python.exe → 2001:db8::99 both compat` | `CONNECT_FAIL WinError 10049` | `bindHitsV6` +1，rewrites +1 | v6 wildcard bind 改写生效 |
| 显式 bind v6 + `compat` → 坏 v6 | 同上 | `bound 2001:db8:1::10` 保留，connect 失败 | `connectHitsV6` +1，rewrites +1 | v6 connect 重定向单独生效 |
| 显式 bind v6 + `strict` → 坏 v6 | 同上 | 无 `bound` 行，bind 阶段失败 | `bindHitsV6` +1，rewrites +1 | v6 strict 改写显式 bind 生效 |
| `strict` → 自身 v6 | `python.exe → 2001:db8:1::10` | `CONNECT_OK 200` | rewrites 不变 | 幂等，不误伤 |
| 清规则后 | - | `CONNECT_OK 200` | 不再增长 | 可恢复 |

链路本地（`fe80::/10`）显式 bind 在 strict 下仍被跳过（无 scope id 时改写无意义），需要分流时请用全局/ULA 地址或走 connect 重定向。

结论：IPv4/IPv6 的 bind + connect 两条路径均已可用；服务化后规则可持久化并开机重放。剩余边界集中在游戏/UWP、DNS 与发布签名。

### PoC-3 扩展：真实游戏实测 + loopback 修复（2026-12-14，VM）

样本：DDNet 20.2.1（Teeworlds 系；UDP 游戏流量 + HTTPS 主列表/信息抓取），装于 guest `C:\Games\DDNet\DDNet-20.2.1-win64\DDNet.exe`。宿主 `game_sink.py` 监听 UDP 8303 并回显/记录源地址，作为“报文是否真的出去”的独立判据；每次运行前删除 `%APPDATA%\DDNet\ddnet-cache.sqlite3*` 强制重新抓取主列表，日志写 `%APPDATA%\DDNet\ddnet.log`。

| 场景 | 规则 | 结果 |
|---|---|---|
| 基线 | 无 | `Get-NetUDPEndpoint` 本地地址 `0.0.0.0:...`；宿主 sink 收到握手 `10000001544b454effffffff` |
| 改写到坏地址 | `DDNet.exe → 192.168.227.99 both compat` | 本地端点不再是 `0.0.0.0`；宿主 sink **0 包**；HTTPS 全部 `libcurl error (7): Couldn't connect` |
| 改写到本机地址 | `DDNet.exe → 192.168.227.173 both compat` | 端点 `192.168.227.173:...`；sink 收到握手；`https://info.ddnet.org/...` 任务成功 |
| 仅 TCP 规则 | `DDNet.exe → 192.168.227.173 tcp compat` | 握手正常（UDP 走默认网卡）；HTTPS 抓取正常 |
| 仅 UDP 规则 | `DDNet.exe → 192.168.227.173 udp compat` | DNS/HTTPS 正常；UDP 握手被改写到目标地址 |

修复记录（由真实应用回归发现）：

- **TCP bind 不再在 bind 层改写**：`ALE_BIND_REDIRECT` 只处理 UDP，TCP 源地址完全交给 `ALE_CONNECT_REDIRECT`。此前 TCP 的隐式 bind（含 loopback）也会被改写，破坏 libcurl 线程解析器的 `127.0.0.1` socketpair，表现为 `getaddrinfo() thread failed to start`（`curl.exe` 8.0.1 与 DDNet 内置 libcurl 8.8.0 均可复现）。
- **connect 层跳过 loopback**：用 `FWPS_FIELD_ALE_CONNECT_REDIRECT_*_IP_LOCAL_ADDRESS` / `..._IP_REMOTE_ADDRESS` 判定 `127/8`、`::1`、`::ffff:127/8`（`FWPS_CONNECT_REQUEST0->remoteAddressAndPort` 在该层未填充，不可用；`..._FLAGS` 的 loopback 位也不可靠）。命中即不改写。

修复后回归：`curl.exe` 在 `tcp → 本机 IP` 规则下 `http=200`；坏规则下 DNS 正常、TCP 连接失败（exit 7，不再误报 DNS）；`127.0.0.1` / `::1` 连接在坏规则下仍可用；15 并发 TCP 连接全部成功；UDP wildcard bind 改写与 v6 bind/connect 语义不变。

### Fail-closed 阻断 + GUI 生命周期验证（2026-12-17，VM）

环境：Hyper-V Gen1 `NetPickerTest-Gen1`，Windows 10 22H2（10.0.19045），4 vCPU / 2GB，Default Switch（guest `172.24.106.146`，网关 `172.24.96.1`），testsigning on；全部操作经 PowerShell Direct 在 guest 内执行，**不改本机配置**。

本轮驱动/工具变更：
- `ALE_BIND_REDIRECT` / `ALE_CONNECT_REDIRECT` 层**无法阻断流**（返回 BLOCK 会被 WFP 忽略），改为只做改写；当规则 `cutoff=1` 或规则缺少当前地址族目标时，改写函数直接跳过。
- 新增 `ALE_AUTH_CONNECT_V4/V6` callout（专用阻止层）：仅当 `AppID` 命中规则且（`cutoff=1` 或该地址族无目标地址）时写 `FWP_ACTION_BLOCK` 并累加 `packetsBlocked`；其他流保持 `actionType` 不变（`FWP_ACTION_CONTINUE`），不影响 Windows 防火墙等其它过滤；loopback（`127/8`、`::1`、`::ffff:127/8`）永不阻断。
- 规则结构支持双栈目标（`ipVersion` 位掩码 + 同时填 `v4Addr`/`v6Addr`）；GUI 创建规则时若所选网卡有全局 IPv6 则一并填入，否则另一族由驱动按 fail-closed 阻断。
- GUI 修复：`refresh_all` 末尾启动 `_schedule()` 每秒 `_tick`（此前定时器从未启动，实时监控和 cutoff 同步都不刷新）；`_tick` 各步骤独立 try/except + `%ProgramData%\NetPicker\gui.log` 记录；`_sync_cutoff` 按 `(app, cutoff)` 快照去重并在下发失败时下一轮重试。
- Agent 修复：注册表规则回放在开机早期驱动设备未就绪时会失败且不再重试；`wfp_setup.c` 改为回放未成功前每 2s 重试，成功后恢复 15s 巡检。

| 场景 | 规则/操作 | 结果 | 证据（VM） |
|---|---|---|---|
| TCP 阻断 | `curl.exe → 172.24.106.146 cutoff=1`，访问 `http://223.5.5.5/` | PASS | curl `exit=7`；`packetsBlocked` 0→1 |
| 阻断解除 | 同规则 `cutoff=0` | PASS | curl `http exit=0 http=404`（`223.5.5.5` 返回 404 页面）；`packetsBlocked` 不增 |
| UDP 阻断 | `python.exe → 172.24.106.146 cutoff=1`，UDP/TCP 探测 `223.5.5.5` | PASS | TCP `PermissionError 10013`（WSAEACCES）；UDP 无响应超时；`packetsBlocked` 累计 +2；`cutoff=0` 时 TCP OK、UDP DNS 收到 93 字节 |
| 未绑定应用 | `curl.exe` 被阻断时运行复制体 `curl2.exe` | PASS | `curl2` 仍 `exit=0 http=404`，逐应用生效 |
| loopback 豁免 | `curl.exe` 规则 `cutoff=1`，访问本机 `http://127.0.0.1:8765/` | PASS | `http=200`，本地 IPC 不受影响 |
| 防火墙共存 | Windows 防火墙出站阻断 `223.5.5.5` + NetPicker `cutoff=0` 规则 | PASS | 防火墙阻断保持（curl `exit=7`）；其它 IP `223.6.6.6` 正常；删除防火墙规则后 curl 恢复 |
| IPv6 fail-closed（v4-only 规则） | 临时给 VM 网卡加 `2001:db8::10/64`；`python.exe` 仅 v4 目标 `cutoff=0` | PASS | IPv6 TCP connect 立即 `PermissionError 10013`；IPv6 UDP echo 无响应；`packetsBlocked` 增长 |
| IPv6 双栈放行/阻断 | 同应用规则同时带 v4 `172.24.106.146` + v6 `2001:db8::10` | PASS | `cutoff=0`：IPv6 UDP echo 收到 `b'pong:ping'`，IPv6 TCP 超时（未被阻断）；`cutoff=1`：TCP `10013`、UDP 无响应；测试后已删除临时 IPv6 地址 |
| 真实应用 Edge | `msedge.exe`（headless `--dump-dom http://223.5.5.5/`） | PASS | `cutoff=0`：`bindRedirectV4Hits` 96→147、`packetsRewritten` 13→64，页面成功；`cutoff=1`：`packetsBlocked` 5→65，流量被阻断 |
| GUI 启动自动加载 | 预置 `rules.json`（curl 规则），启动 `NetPicker.exe` | PASS | 无窗口交互（session 0）下进程存活、Tk 窗口存在；`rulesLoaded=1`，curl 走规则正常；无 `gui.log` 异常 |
| GUI 每 tick 同步 + NIC 禁用 | GUI 运行中 `Disable-NetAdapter` 再 `Enable-NetAdapter` | PASS | 禁用后 ~1s `rules.json` 出现 `"cutoff":1`；恢复后 ~1s 回到 `"cutoff":0`；绑定 curl 始终可用（IP 未变） |
| GUI 目标网卡不可用（互联网仍通） | 规则目标改为不存在的 `192.0.2.99`，真实网卡/互联网正常 | PASS | GUI 自动写 `cutoff=1` 并下发；绑定 curl `exit=7`，`packetsBlocked` 4→5；未绑定 `curl2.exe` 仍 OK；证明目标网卡缺失时不回落默认网卡 |
| GUI 关闭释放 | 向 Tk 窗口发 `WM_CLOSE` | PASS | 两个 NetPicker 进程均优雅退出；`rulesLoaded=0`；`rules.json` 保留；curl 立即恢复 `exit=0` |
| 重启回放 | 带 `cutoff=1` 规则重启 guest | PASS（修复后） | 启动后 `NetPickerWfpPoc0`/`NetPickerWfpAgent` Running，6 个 filter 存在，`rulesLoaded=1`，curl `exit=0`（注册表 blob 回放时 cutoff 归零）；修复前首次开机实测 `rulesLoaded=0`，根因是 agent 首次回放早于驱动设备就绪且不重试 |

说明：VM 只有一张上网网卡，无法构造“目标网卡禁用 + 另一张网卡仍可上网”的双网卡物理拓扑；上表用“规则目标为不存在地址（GUI 计算 cutoff=1）而真实互联网仍通”等价验证了不回落默认网卡。重启回放时注册表 blob 中的 `cutoff` 按既有设计归零，GUI 打开后会立刻重算并重新下发。

### 零窗口泄漏防护（出站守卫 + 旧目标阻断）+ 看门狗 + 托盘/自启/.lnk（2026-12-17，VM）

环境同上；双网卡：`以太网` ifIndex 14 / LUID `1689399632855040`（`172.24.106.146`，默认上网），`以太网 2` ifIndex 18 / LUID `1689399699963904`（`10.77.0.2/24`，隔离交换机 `NP_Isolated`，测试时加 `0.0.0.0/0 via 10.77.0.1` 与静态邻居）。探针 `C:\np_stage\NP_Probe_f30c.exe`（UDP 100pps 连续发送、`getsockname` 本地源地址），TCP 现网流用 `python.exe` 运行 `tcpflow_dns.py`（到 `223.5.5.5:53` 的持久 TCP DNS 查询，每 150ms 一次并统计应答数）。

本轮实现：
- **内核出站守卫**：新增 `FWPM_LAYER_OUTBOUND_IPPACKET_V4/V6` callout（`OutboundGuard V4/V6`，与驱动同版本 `wfp_setup.exe` 注册）。包完成路由后检查：源地址等于某条启用规则的目标地址（含每族），且该族 cutoff 或出站 `IP_LOCAL_INTERFACE` LUID 不等于规则 `ifLuid` → 直接丢弃；loopback/自连豁免。完全不依赖用户态轮询，**看门狗窗口为 0**，既有 UDP socket、已有 TCP 连接同样覆盖。
- **旧目标地址（stale）阻断**：`SET_RULES` 时同一 app 规则目标改变，驱动在 `NP_DEVICE_CONTEXT` 记录旧目标地址并绑定**新规则**的 `ifLuid`（新规则无 LUID 则 0 = 阻断所有出口）；旧源地址从其它网卡发出即被守卫阻断；规则绑回旧目标或 `ruleCount==0`/`CLEAR_RULES` 时清理；不改变规则结构体布局。
- **每地址族 cutoff**：规则 `cutoff` 为位掩码（bit0=V4，bit1=V6），旧规则 `cutoff=1` 兼容映射为两族；规则被阻断时保留目标地址供守卫识别既有流。
- **GUI 常驻看门狗**：独立线程每 180ms 快照网卡（`psutil` 快路径，不占 UI、不依赖“实时监控”开关；快照失败跳过本轮，避免瞬时报错把规则全阻断），与编辑/下发共用 `_ops_lock` 串行化，按规则签名比较避免无谓重推；同一网卡新主 IPv4/IPv6 自动跟随。
- **托盘/自启/.lnk**：`Shell_NotifyIcon` 托盘；勾选“关闭窗口时最小化到托盘”时点 X 仅隐藏、规则持续生效，托盘菜单可显示主界面/退出并释放规则；未勾选时关闭即释放。开机自启用高权限登录任务 `NetPickerAutostart`（`--minimized`），启动时核对任务真实存在并回写设置；`.lnk` 规则加载时解析为目标 exe 并修复历史 tuple 字符串。

| 场景 | 操作/规则 | 结果 | 证据（VM） |
|---|---|---|---|
| 每族 cutoff：仅禁 V6 | 规则 `cutoff_v6=1, cutoff_v4=0`，v4 目标有效 | PASS | v4 探针继续：`tx2 578→593`（+15/1.5s），`packetsBlocked` 不变；V6 单族阻断不误伤 V4 |
| 每族 cutoff：仅禁 V4 | 同上改为 `cutoff_v4=1` | PASS | `tx2` 持平在 594，`packetsBlocked 14→32`（+18/1.5s）；恢复 `cutoff=0` 后 `tx2` 继续增长 |
| 出站 LUID 不匹配（既有 socket） | 规则改绑 `10.77.0.9 / luid(NIC1)`，旧 socket 源 `10.77.0.2` 仍走 NIC2 | PASS | stale 旧源绑定新 `ifLuid=luid1`，NIC2 出口 `luid2≠luid1`：`tx2` 持平 1941，`packetsBlocked 110→121→138→153`；改绑回 `10.77.0.2 / luid2` 后 stale 被清、`tx2 1941→1951→1968`、`blk` 稳定 154 |
| 新规则无 LUID（0 = 全阻断） | 规则改绑 `10.77.0.9 / luid=0` | PASS | 旧源 `10.77.0.2` 全出口阻断：`tx2` 持平 1969，`packetsBlocked 162→178`（+16/1.5s）；恢复 `10.77.0.2/luid2` 后 `tx2 1969→1977→1992`，`blk` 稳定 178 |
| 既有 TCP 连接泄漏 | 持久 TCP 查询经 NIC1（源 `172.24.106.146`），规则从 `172.24.106.146/luid1` 改绑 NIC2 `10.77.0.2/luid2`，再绑回 | PASS | 正常：`replies 13→22`、`tx1 2157→2176`；改绑后守卫阻断：`replies` 冻结 24、`tx1` 持平 2177 两轮、`blk 181→184`；绑回后 stale 清除：`replies 25→64→74`、`tx1 2192→2213→2231`、`blk` 稳定 184 |
| 虚拟机网卡物理断开（宿主 `Disconnect-VMNetworkAdapter`） | 规则 `10.77.0.2/luid2 cutoff=0`，探针持续发送 | PASS | 断开 8s 期间 adapter `Disconnected`，`tx2` 增量为 0（探针源 `10.77.0.2` 无法从其它网卡漏出）；重连后 `tx2` 恢复增长，驱动/系统正常 |
| GUI 看门狗断链→恢复 | GUI 运行中宿主机断开再重连 VM 网卡 | PASS | 断链后首轮采样即 `rules.json cutoff=1, cutoff_v4=1`，`packetsBlocked` 从 61 持续增至 110；`tx2` 保持 1399；重连后 `cutoff=0/v4=0`，`tx2 1399→1592`，探针 `ok=230 fail=0`；无 `gui.log` |
| 同网卡 IP 变化自动跟随 | `10.77.0.2/24 → 10.77.0.9/24 → 10.77.0.2/24` | PASS | 变化后 ~1.2s 内 `rules.json` 的 `target/ipv4` 更新为 `10.77.0.9`、`cutoff=0`；新探针 `local=10.77.0.9`、`tx2 1696→1743`；改回 `10.77.0.2` 后同样 ~1.2s 跟随，探针 `local=10.77.0.2`、`tx2 1833→1860` |
| `.lnk` 规则修复 | `rules.json` 写入 `C:\np_stage\probe_link.lnk` 后启动 GUI | PASS | `rules.json` 自动改为 `C:\np_stage\NP_Probe_f30c.exe`，补全 `ifLuid=1689399699963904`、`rulesLoaded=1`；关闭后 `rulesLoaded=0` |
| 托盘关闭驻留 + 托盘退出 | `minimize_to_tray=true` 时发 `WM_CLOSE`，再发托盘命令 1002 | PASS | `WM_CLOSE` 后 NetPicker 进程存活、托盘消息窗口存在、`rulesLoaded=1`、探针 `tx2 1291→1305` 继续；托盘退出后进程清空、`rulesLoaded=0`、`rules.json`/`settings.json` 保留 |
| 托盘显示主界面 | 独立 Tk + `TrayIcon` 在宿主机 session 1 验证（不触碰驱动/规则） | PASS | `withdraw` 后 `viewable=0`；`WM_COMMAND 1001` 后 `viewable=1, state=normal`；`1002` 后 root 销毁、托盘线程退出 |
| 开机自启状态同步 | VM：手动建任务 + 设置 `autostart=false` 启动 GUI；再删任务 + 设置 `autostart=true` 启动 GUI | PASS | 第一次启动后 `settings.json autostart=true`（核对任务存在）；第二次启动后回写 `autostart=false` 且任务不存在；任务创建/删除用 `schtasks /Create /SC ONLOGON /RL HIGHEST --minimized` 验证通过，无残留任务 |
| 默认关闭释放 | `minimize_to_tray` 未启用时 `WM_CLOSE` | PASS | 两个 NetPicker 进程退出、`rulesLoaded=0`、`rules.json` 保留、探针继续走默认出口 |

说明：VM 无交互桌面（PowerShell Direct 运行在 session 0），窗口可见性/托盘显示在宿主机 session 1 用隔离的 Tk + `TrayIcon` 单测验证；未做真实注销/重启登录触发 `NetPickerAutostart` 的测试（计划任务已创建并核对命令行）。VM 隔离网卡无全局 IPv6 地址，出站守卫 V6 分支按与 V4 相同代码路径实现，未做真实 IPv6 流量泄漏测试（前轮已验证 IPv6 AuthConnect 阻断）。

### 宿主机（真机）安全验证（2026-12-17）

环境：Windows 11 Pro 10.0.26300，testsigning on，BFE Running；3 个在用网卡：
- `以太网`（Realtek PCIe GbE）`192.168.2.47/24`，默认路由 `192.168.2.1`（ifIndex 12）；
- `以太网 2`（Remote NDIS，USB 共享网络）`192.168.100.100/24`，默认路由 `192.168.100.1`（ifIndex 25）；
- `vEthernet (Default Switch)` `172.24.96.1/20`（Hyper-V 虚拟网卡）。

部署结果：驱动保持已验证的 `FCAFF7F5190C1EA3`（与 VM 同哈希，无需重装）；`wfp_setup.exe` 更新为 `2251679E9CF26F5E`（含开机回放重试修复），`NetPicker.exe` 更新为 `9AF7AC2BC233FB08`（12,806,294 字节），两处均同步到 `dist\NetPickerWFP\` 与 `dist\NetPicker-v2\`；旧文件备份在 `backup\host-20261217-0945\`。

安全约束与兜底（全程未禁用/修改任何真实网卡、IP、路由或防火墙）：
- 测试前清掉历史遗留规则（`C:\Python312\python.exe → 192.168.2.47`），驱动 `rulesLoaded=0`、注册表 blob 删除，网络正常。
- **唯一被绑定的进程**是 `curl.exe` 的独立副本 `C:\np_hosttest\NP_Probe_7c1e.exe`（唯一文件名，避免文件名兜底匹配到其它进程）；未绑定 `python.exe`、`curl.exe`、`explorer.exe`、浏览器等任何系统/常用程序。
- 独立本地看门狗 `build\poc0\host_watchdog.ps1` 每 1s 探测 `223.5.5.5:80` 与 `223.6.6.6:80`：连续 4 次失败或达到 600s 硬超时会自动杀 GUI、停止 `NetPickerWfpAgent`、对驱动发 `CLEAR_RULES`、停止 `NetPickerWfpPoc0`、删除 `RuleSetV1` 并把 `rules.json` 改名隔离，随后退出。看门狗正常心跳与 dry-run 故障触发均已自测通过；测试结束后通过 stop 文件正常停止（日志：`build\poc0\host_watchdog.log`）。
- fail-closed 用“规则目标改为不存在的 `192.0.2.99`”触发 `cutoff=1`，不拔插/禁用网卡，避免影响宿主机联网。

| 场景 | 规则/操作 | 结果 | 证据（宿主机） |
|---|---|---|---|
| 旧规则清理 | `rulectl.py clear-rules` 清除 python 规则 | PASS | `rulesLoaded=0`；`RuleSetV1` 删除；curl 与唯一副本均 `exit=0 http=404` |
| Agent 升级重启 | 停旧 agent → 更新两处 dist 的 `wfp_setup.exe` → 启动 agent | PASS | 6 个 filter 全部存在；新进程 PID 24988 运行 `dist\NetPickerWFP\tools\rulectl\wfp_setup.exe --service`；`rulesLoaded=0`；curl `404 exit=0` |
| GUI 启动自动加载 | 预置 `rules.json`（`NP_Probe_7c1e.exe → 192.168.2.47`），启动 `dist\NetPickerWFP\NetPicker.exe` | PASS | ~1.6s 后 `rulesLoaded=1`；session 1 出现可见且响应的 `TkTopLevel|NetPicker` 窗口；绑定副本 `exit=0 http=404`；未绑定 curl `exit=0`；无 `gui.log` |
| fail-closed（目标不存在，真机网络正常） | 将规则目标改为 `192.0.2.99` | PASS | ~1.4s 后 `rules.json` 写入 `cutoff=1` 并下发；绑定副本两次均 `exit=7 http=000`；`packetsBlocked` 0→2；未绑定 curl `exit=0 http=404`；Python urllib 能拿到 HTTP 404（网络正常） |
| 切换到 USB/RNDIS 网卡 | 规则目标改为 `192.168.100.100`（默认出口仍为 192.168.2.47） | PASS | ~0.7s 后 `cutoff=0` 并推送新目标；绑定副本 `exit=0 http=404`；`packetsRewritten` 1→2（发生源地址改写）；未绑定 curl 正常 |
| GUI 优雅关闭释放 | 向 Tk 窗口发 `WM_CLOSE` | PASS | 两个 NetPicker 进程 ~0.7s 内退出；`rulesLoaded=0`；注册表 blob 删除；`rules.json` 保留；绑定副本恢复可用；服务仍 Running；无 `gui.log` |
| 首次打开（无规则）+ 界面检查 | 删除 `rules.json` 后再次启动 GUI | PASS | `rulesLoaded=0`，状态栏显示“环境就绪，请选择网卡并添加应用”；截图确认界面紧凑：网卡列表显示 3 张网卡及实时速率、应用表、实时速率曲线、连接表、管理员/TestSigning/BFE/驱动/代理状态与计数；优雅关闭成功 |

宿主机验证后状态：驱动 `FCAFF7F5190C1EA3`、新 agent、新 GUI 已就位；`NetPickerWfpPoc0` / `NetPickerWfpAgent` Running（自动启动）；`rulesLoaded=0`，`RuleSetV1` 与 `rules.json` 均不存在；无残留 NetPicker 进程与看门狗进程；最终 curl `223.5.5.5` / `223.6.6.6` 均 `exit=0 http=404`。说明：宿主机测试未做“禁用网卡”动作（该转换已在 VM 验证）；未在宿主机重启（重启回放已在 VM 验证）。

### 显式绑定 UDP 泄漏修复（2026-12-18，VM + 宿主机）

真机现象：TIM 绑定到 USB 网卡（`192.168.100.100`，ifLuid `1689399699963904`）后禁用 USB 网卡，Edge 被阻断但 TIM 仍可发消息。
定位：`Get-NetUDPEndpoint` 显示 TIM（PID 8788）存在 `192.168.2.47:54271`（默认有线网卡显式源地址），而通配绑定在 PowerShell 中会显示 `0.0.0.0`（已用 Python UDP 对照验证：wildcard+connect 显示 `0.0.0.0`，显式 bind 显示具体 IP）。旧 GUI 新建规则固定 `compat`，`compat` 不改写显式 unicast bind，TIM 的 UDP socket 留在默认网卡；cutoff 前已授权的 UDP flow 不再触发 `ALE_AUTH_CONNECT`，出站守卫只匹配“源地址 == 目标地址（192.168.100.100）”，因此 `192.168.2.47` 的 TIM 包不被守卫命中。

修复：
- 驱动 `ALE_AUTH_CONNECT_V4/V6` 增加本地地址检查：规则族可用时，若流程本地地址不等于规则目标地址（V4 接受 host/network 两种字节序）则 `FWP_ACTION_BLOCK`。覆盖 `compat` 未改写的显式 UDP 绑定，以及目标网卡 cutoff 期间创建、恢复后仍绑定默认网卡的 socket。
- GUI 新建规则默认 `strict`；应用列表新增“模式”列（严格/兼容）与“切换严格/兼容”按钮；宿主 `rules.json` 4 条规则全部改为 `strict`。
- 构建产物：驱动 `NetPickerWfp.sys` SHA256 前缀 `94645EA59F03ACC6`；GUI `NetPicker.exe` `7BA9CB8F2BB80AC8`（12,827,470 字节），同步部署到 `dist\NetPicker-v2` 与 `dist\NetPickerWFP`；旧文件备份 `backup\host-20261218-1000\`。

| 场景 | 规则/操作 | 结果 | 证据（VM） |
|---|---|---|---|
| TCP 正常路径（本地==目标） | 规则 `python.exe → 172.24.106.146`（NIC1，真实上网）strict cutoff=0 | PASS | TCP 连接 `223.5.5.5:80` 成功，`local=172.24.106.146`，HTTP 响应 `HTTP/1.0 404` |
| TCP connect redirect 后本地==目标（NIC2 出口） | 规则 `python.exe → 10.77.0.2`（NIC2）strict + 默认路由临时指向 NIC2；非阻塞 connect 2s | PASS | `tx2 2065→2070`（SYN 从 NIC2 发出），`packetsBlocked 0→0`，证明 AUTH_CONNECT 看到的本地地址已是改写后的目标 |
| UDP 正常路径 | 规则 `python.exe → 172.24.106.146`（NIC1）strict；显式 bind NIC1、通配 bind | PASS | 两次 DNS 查询均 `recv 61` |
| `compat` 显式绑定错源（目标可用） | 规则 `python.exe → 10.77.0.2`（NIC2）compat cutoff=0；Python 显式 bind `172.24.106.146` 发 UDP DNS | PASS（被阻断） | DNS `TimeoutError`；`packetsBlocked +1`（显式 bind 与 sendto 各 +1），不再从默认网卡发出 |
| `strict` + cutoff 期间新流程（TIM 场景） | 规则 `python.exe` cutoff=v4 目标 `192.168.100.100` strict；显式 bind NIC1 发 UDP | PASS（被阻断） | DNS `TimeoutError`；`packetsBlocked 2→3`（+1） |
| strict 显式 bind 改写 | 规则 `python.exe → 10.77.0.2` strict cutoff=0；显式 bind `172.24.106.146` 后查 `Get-NetUDPEndpoint` | PASS | `getsockname`/endpoint 均变为 `10.77.0.2`；compat 下保持 `172.24.106.146`；通配绑定两种模式均改写 |
| 回归 `vm_guard1.ps1` | 新驱动下 NIC2 禁用/恢复探针测试 | PASS | NIC2 断开期间 `tx2=0`、无探针从 NIC1 漏出；恢复后 `tx2 0→16→40→51`，探针继续成功 |

宿主机部署后状态（2026-12-18 09:58）：驱动 `94645EA59F03ACC6` 与 GUI `7BA9CB8F2BB80AC8` 已部署到两个 dist 目录；服务 Running；OutboundGuard V4/V6 filters 存在；新 GUI 自动加载 4 条规则 `mode=1`、`cutoff_v4=1`（USB 已禁用），注册表 blob 4 条 `mode 1`；`packetsBlocked` 持续增长（Edge 被阻断）；无 `gui.log`；默认路由/联网正常。TIM 旧进程（PID 8788，启动于 09:19）仍保留修复前创建的显式绑定 socket `192.168.2.47:54271`，需完全退出并重启 TIM 后按新规则阻断；未由脚本强制关闭用户 IM。

### 应用断网（FwpsFlowAbort）+ Qt/FluentWinUI3 GUI（2026-12-18，VM + 宿主机）

目标：Tkinter GUI 替换为商业级 Qt Quick（PySide6 6.12.1 + `FluentWinUI3` 深色主题，原生窗口边框，三页：应用分流 / 应用断网 / 设置）；新增“应用断网”Tab：把左侧“本机应用”拖到右侧“已断网应用”立即切断该应用全部联网（含已建立的 TCP/UDP 连接），拖回即可恢复；支持从资源管理器拖入 `.exe`/`.lnk` 与“手动选择”对话框。

实现：
- 驱动（`driver/callout.c` / `driver.c` / `driver.h`）：`SET_RULES` 接受零目标 strict 规则（`ifLuid=0`、v4/v6 目标为 0），`ALE_AUTH_CONNECT_V4/V6` 对零目标规则命中即 `FWP_ACTION_BLOCK`（新 TCP 连接被拒、新 UDP 首包被阻断）；`NpAbortBlockedFlows` 使用 `FwpsFlowAbort0` 对已跟踪的既有 TCP/UDP 流按应用中止；规则计数/状态统计正常。构建产物 `build\poc0\NetPickerWfp.sys` SHA256 前缀 `64F3C30C8C3EA1AF`。
- 用户态：`netpicker_core.py`（规则/断网持久化，`C:\ProgramData\NetPicker\blocked_apps.json`；`merge_rules` 将分流规则与断网零目标规则合并、上限 512 条、同应用以断网优先；看门狗 180ms；`TrayIcon`；`NetPickerAutostart` 计划任务 `--minimized`；网卡/IP 变化 `apply_cutoff` 自动跟随新主 IP）；`netpicker_qt.py`（`NetPickerBackend` 属性/槽；`QFileDialog` 2026-12-19 起恢复系统原生对话框，图标提取改用 `SHGetFileInfoW` + `QImage.fromHICON`，见下文）；`netpicker_main.py`（入口、QML 资源查找、管理员重启、单实例互斥 `Global\NetPickerGuiSingleton_v1`）；`qml/`（Qt Quick 界面，`SparkChart` 自绘曲线，不依赖 QtCharts）。
- 拖放：内部拖拽为 QML `Drag.Automatic` + `text/plain` 的 `np:block:`/`np:unblock:` 标记；外部文件 URL 由后端 `_urls_to_paths` 转为本地路径；`BlockPage.qml` 的 DropArea 同时接受外部 URL（`Qt.CopyAction`）与内部拖拽（`Qt.MoveAction`）。
- 打包：`build/gui-spec/NetPicker.spec` 打包 `qml/`、`assets/FBI.ico` 与 PySide6 `qml/` 模块；冻结产物 `build\gui-dist\NetPicker.exe` SHA256 前缀 `BDD4E17B46F669F6`（174,845,340 字节），部署到 `dist\NetPicker-v2\NetPicker.exe` 与 `dist\NetPickerWFP\NetPicker.exe`。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 应用断网（VM） | 先建立 TCP/UDP 流，再下发零目标规则 | PASS | 既有 TCP 被中止（`ConnectionResetError 10054`）；新 TCP `10013`；新 UDP 超时；既有 UDP 停止收发；解除断网后 TCP 恢复；`rulectl status` 计数正常 |
| 断网/分流合并逻辑 | 临时状态目录逻辑探针 | PASS | 2 条分流 + 2 条断网（含与分流重叠的 A）：A 仅保留零目标断网规则、C 保留分流，共 3 条；零目标规则序列化为 `ifLuid=0, v4=0, mode=1, proto=both` |
| Qt GUI 渲染 | 冻结 exe 从独立临时目录运行 `--demo --page 0/1/2 --screenshot` | PASS | 三页截图正常；`%TEMP%\netpicker-qml.log` 无 QML 警告 |
| Qt GUI 宿主机实跑 | 部署新驱动/新 exe 并启动 `dist\NetPicker-v2\NetPicker.exe` | PASS | 进程存活、无崩溃日志；`rulectl status` `rulesLoaded=1`（4 条规则，driverVersion 2）；界面加载 4 条 strict 规则、默认选中规则所用 USB 网卡 `192.168.100.100`、显示真实连接（msedge.exe 等）与实时速率曲线 |
| 拖拽交互（宿主机，真实鼠标事件） | `build\qt_drag_test.py`、`build\qt_drag_url_test.py`（demo 后端记录调用） | PASS | 左→右触发 `blockApp(<path>)`，右→左触发 `unblockApp(<path>)`；外部 `file:///` 文件拖到断网右侧触发 `blockApps(...)`、拖到分流列表触发 `addApps(...)` |
| 断网列表实机持久化 | 宿主通过界面断网 4 个 Adobe 后台服务后重启 GUI 到最终构建 | PASS | `blocked_apps.json` 4 条被自动加载并与 4 条分流规则合并为 8 条下发（`RuleSetV1.ruleCount=8`），界面显示 分流应用 4 / 断网应用 4 / 生效规则 8/32 |
| 关联进程自动打包 | 核心/后端测试（临时状态目录 + 真实 UniGetUI 安装目录只读扫描） | PASS | `find_related_executables` 对 `UniGetUI.Avalonia.exe` 检出 8 个关联程序（`pinget.exe`、`UniGetUI.exe`、`UniGetUI Elevator.exe`、`UniGetUI.Installer.exe`、`WingetUI.exe`、`winget.exe`、`WindowsPackageManagerServer.exe`、`UniGetUI Elevator (Legacy).exe`）；`_block_paths` 加入主程序时自动追加 8 个关联项（列表分组显示“关联 / 随主程序加入”），拖回主程序级联移除全部 9 项；规则接近 32 条时优先保障主程序并提示；Downloads 等共享目录不扫描避免误伤；`exclude_keys` 避免抢占已在分流列表中的 exe |
| 分流关联进程同步 | 后端测试（临时状态目录 + 模拟下发） | PASS | `addApps` 绑定 `UniGetUI.Avalonia.exe` 自动生成 9 条分流规则（主程序 + 8 个 `related/group` 关联规则，同一目标）；`toggleMode` 主程序同步切换 8 个关联规则为兼容；改绑另一网卡后 9 条规则目标全部更新；删除主程序级联删除 9 条；把该主程序加入断网时 8 个关联程序同样被断网（`merge_rules` 断网优先，解锁后分流规则恢复）；32 条预算下仅加主程序并提示；已独立断网的 `pinget.exe` 不被分流覆盖 |
| 手动选择对话框 | 源码全量 GUI 测试调用 `pickApps("split")` 并自动关闭 | PASS | 历史记录：`DontUseNativeDialog` 曾临时规避原生对话框触发的 `Windows fatal exception: code 0x8001010e`；2026-12-19 已定位根因（`QFileIconProvider.pixmap()`）并恢复系统原生对话框，零异常日志，见下文 |
| 单实例 | 进程 A 持锁时进程 B 调用 `_acquire_single_instance()` | PASS | B 返回 False 并立即找到已有窗口；`--demo`/`--screenshot` 不占用单实例锁 |

宿主机部署后状态（2026-12-18 11:42）：`NetPickerWfpPoc0` / `NetPickerWfpAgent` Running；驱动 `64F3C30C8C3EA1AF` 与 Qt GUI `BDD4E17B46F669F6` 已部署到两个 dist 目录（旧文件备份 `backup\host-20261218-1124\`）；`rules.json` 4 条 strict 分流规则保持不变，另有 4 条断网规则（Adobe 后台服务，界面操作写入 `blocked_apps.json`），合并后 8 条规则已下发（`RuleSetV1.ruleCount=8`），界面显示“分流应用 4 / 断网应用 4 / 生效规则 8/32”；无崩溃/QML 日志；宿主机网卡/路由/防火墙配置未改动。

### 关联行默认折叠与网卡累计流量（2026-12-19，Qt GUI）

改动：`qml/Grouping.js`（`collapse` / `toggle`，按规范化主程序路径折叠关联行并统计 `relatedCount`，孤儿关联行保留）；`SplitPage.qml` / `BlockPage.qml` 主程序行新增“N 关联”胶囊，点击展开/收起本组关联程序，关联子行带左侧连接线；`SplitPage.qml` “目标网卡”卡片底部新增“累计 ↑/↓ + 重置”行；`netpicker_core.py` 新增 `TRAFFIC_PATH`、`load_traffic_stats`、`save_traffic_stats`；`netpicker_qt.py` 按网卡累计 psutil 字节增量、每 5 秒及退出落盘，`traffic.nic` 增加 `totalUp/totalDown`，新增 `resetTrafficStats` 槽（清空全部网卡累计值并落盘）。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 折叠分组逻辑 | `build\grouping_logic_test.py`（QJSEngine 直接加载 `Grouping.js`） | PASS | 默认仅主程序+孤儿关联行；每主程序独立展开；路径大小写/斜杠规范化；无关联主程序忽略展开标记；`toggle` 不修改原 map；空/缺失输入不抛错 |
| 累计流量后端 | `build\traffic_stats_test.py`（临时状态目录 + 模拟 psutil 计数器） | PASS | 首采样只建基线不计数；后续增量按要求累加到对应网卡；5 秒节流落盘；重置清空内存与磁盘且之后继续正常计数；重载恢复；demo 种子累计值可重置且不写盘；损坏/缺失 JSON 容错 |
| 真实鼠标交互 | `build\qt_interact_test.py`（SplitPage/BlockPage，QtTest 点击胶囊、重置按钮） | PASS | 点击前仅主程序可见；点击胶囊后 `expanded` 置 True 并显示关联子行；点击“重置”后 `totalUp/totalDown` 1482000000/9360000000 → 0/0；再次点击胶囊收起；全流程 `%TEMP%\netpicker-qml.log` 无输出 |
| 冻结 exe 截图 | 依次运行 `--demo --page 0 --screenshot`、`--demo --page 1 --screenshot` | PASS | SplitPage 默认折叠且显示累计流量/重置按钮；BlockPage 默认折叠（Thunder 显示“2 关联”）；进程退出码 0；无 QML 警告/崩溃 |
| 宿主机部署实跑 | 替换 `dist\NetPicker-v2\NetPicker.exe` 等三处并重启 GUI（旧文件备份 `backup\host-20261219-0915\`） | PASS | 窗口在副屏正常显示；SplitPage 实机显示累计流量并按流量增长（`traffic_stats.json` 自动更新）；`RuleSetV1.ruleCount=17`、`rulesLoaded=1`；无新 QML/崩溃日志 |

宿主机验证后状态（2026-12-19 09:15）：驱动保持 `64F3C30C8C3EA1AF`，GUI 更新为 `9CB96F15ABAD59A4`（174,862,225 字节）并同步到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`；`rules.json` 4 条分流 + `blocked_apps.json` 13 条断网合并 17 条已下发；两默认路由（USB ifIndex 25 / 以太网 ifIndex 12）、三张网卡、防火墙三配置保持启用、外网访问 200；旧版文件与状态已备份。

### 应用选择窗口 + 系统原生文件对话框 + 按目标网卡过滤（2026-12-19，Qt GUI）

目标：分流页“添加应用”改为应用选择窗口（左侧本机应用列表可搜索/筛选/多选，右侧已选应用可移除，显示当前目标网卡，支持“浏览文件…”调用 Windows 原生文件选择窗口），确认后立即绑定并返回分流页；同时分流页“已绑定应用”只显示当前所选目标网卡的应用，避免切换网卡时误以为全部应用被改绑；断网页“手动选择”也恢复使用系统原生文件对话框。

改动：
- `netpicker_core.py`：新增 `list_installed_apps()`（只读扫描 `ProgramData`/`APPDATA` 开始菜单 Programs 与公共/用户桌面 `.lnk`，最多 4 层目录、3000 个快捷方式；经 `launcher.resolve_shortcut` 解析真实 exe；过滤卸载/帮助/说明/更新器/安装器/系统目录/不存在目标，按路径去重）与 `build_app_catalog()`（合并已安装应用与 `list_running_apps`，运行中优先、路径大小写/斜杠不敏感去重）。
- `netpicker_qt.py`：新增 `appCatalogChanged` 信号、`appCatalog` 属性、`refreshCatalog()` 槽（启动后 900ms 及每次打开选择窗口时后台扫描并更新缓存）；新增 `browseApps()` 槽返回原生对话框所选路径；`_pick_files_native()` 改用系统原生 `QFileDialog.getOpenFileNames`（移除 `DontUseNativeDialog`，保留 `NETPICKER_NON_NATIVE_DIALOG=1` 仅作测试兜底）；取消 `QFileIconProvider.pixmap()`，改用 `shell32.SHGetFileInfoW` 取 HICON + `QImage.fromHICON` 保存 PNG 图标。
  - **关键根因**：原生对话框打开后反复触发 `Windows fatal exception: code 0x8001010e`（`RPC_E_WRONG_THREAD` 首次机会异常）并非 `QFileDialog` 本身，而是 `QFileIconProvider.icon().pixmap()` 的副作用；替换图标提取后原生对话框全流程 faulthandler 日志 0 字节。
  - demo 种子新增“以太网 192.168.2.47”上的 Steam 分流规则与 11 个已安装应用，便于验证双网卡过滤与选择窗口。
- `qml/components/AppPicker.qml`（新增）：模态 Popup；左侧应用清单支持按名称/路径搜索及“全部 / 运行中 / 已安装”筛选、勾选多选、真实图标显示；右侧已选列表可逐个移除；顶部显示目标网卡，底部“浏览文件…”→`backend.browseApps()`，“确定绑定”→`backend.addApps(paths)` 并关闭；未选应用或未选网卡时禁用确认。
- `qml/Main.qml`：分流页“添加应用”改为打开 `AppPicker`（2026-12-19 后续已把按钮移到列表卡片标题栏，见下文）。
- `qml/pages/SplitPage.qml`：按当前 `selectedIp` 过滤 `splitRules` 后再交给 `Grouping.collapse`；卡片标题/副标题动态显示当前网卡与隐藏的其他网卡主程序数量；新增底部提示条；空状态按当前网卡与隐藏数量给出说明。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 已安装应用清单 + 合并 | `build\catalog_test.py`（临时目录 + 注入 resolver 单测，加宿主机只读扫描） | PASS | 重复快捷方式/跨目录去重；`uninstall`/`read me`/`updater.exe`/`unins*`/非 exe/系统目录/缺失目标被过滤；4 层目录包含、5 层剪枝；resolver 异常不抛出；catalog 运行中优先且合并字段正确；宿主机扫到 63 个已安装、77 个运行中进程、catalog 131 条 |
| 选择窗口源码全流程 | `build\app_window_test.py`（demo 后端 + QtTest 真实点击） | PASS | 默认 USB 目标仅显示 USB 应用（6 行，隐藏其他网卡 1 个）；切换以太网仅显示 `steam`（隐藏 4 个）；点击“添加应用”打开窗口（11 个 catalog、6 个运行中）；点击勾选 2 个、右侧移除 1 个、搜索 `steam` 勾选、点击“浏览文件…”追加自定义路径；点击“确定绑定”后窗口关闭且 `addApps` 收到 3 条路径 |
| 原生文件对话框（QML） | `build\native_qml_select_test.py` + `build\native_browse_test.py` | PASS | 点击“浏览文件…”打开真实 `#32770` 原生对话框；自动填入 `C:/Windows/System32/notepad.exe` 并确认后右侧已选列表出现 `notepad`，再点取消/确认路径正确；`faulthandler` 日志 0 字节（无 `0x8001010e`） |
| 原生对话框（旧测试） | `build\qt_full_picker_test.py` | PASS | `pickApps("split")` 打开原生对话框并关闭返回，faulthandler 日志 0 字节 |
| 回归测试 | `build\grouping_logic_test.py`、`related_logic_test.py`、`traffic_stats_test.py`、`related_backend_test.py`、`related_split_test.py`、`qt_interact_test.py`（page 0/1）、`qt_drag_test.py`、`qt_drag_url_test.py`（block/split） | PASS | 全部退出码 0；关联折叠/展开、重置累计流量、真实鼠标拖拽与外部 URL 拖入均正常 |
| 冻结 exe 截图 | `--demo --page 0/1/2 --screenshot`（`build\gui-dist\NetPicker.exe`） | PASS | 三页截图正常、退出码 0；分流页显示“仅显示绑定到 以太网 2（10.77.0.2）…其他网卡 1 个已隐藏”及底部提示；QML 日志无输出、崩溃日志无 fatal |
| 冻结 exe 原生选择 + 选择窗口 | `build\frozen_ui_test.py`（外部真实鼠标/窗口自动化，demo，仅取消不确认） | PASS | 点击“添加应用”打开选择窗口（11 个种子应用、真实图标正常）；点击“浏览文件…”打开真实 `#32770` 对话框（截图 `build\frozen_ui_dialog.png`），自动选择 `chrome.exe` 后右侧显示 1 个已选、确认按钮可用（`build\frozen_ui_2_selected.png`），点击“取消”关闭且未改动规则；QML 日志增量 0、崩溃日志仅新增启动标记无 fatal |
| 宿主机部署 + 实机只读检查 | 替换三处 exe 并重启 GUI；`build\live_gui_check.py` 打开选择窗口后取消 | PASS | 新 GUI 进程存活；实机状态 12 条分流（USB 192.168.100.100：TIM/firefox/msedge；有线 192.168.2.47：GameViewer + 8 个关联折叠为“8 关联”）+ 13 条断网 = 25 条规则已下发；当前选中“有线 192.168.2.47”时列表仅显示 GameViewer，底部提示“另有 3 个应用绑定在其他网卡，已按当前目标网卡隐藏”；选择窗口显示实时扫描合并的约 130 个本机应用（真实图标、运行中/已安装标记）；取消后规则文件未变、无新 QML/崩溃日志（`build\live_0_home.png`、`build\live_1_picker.png`） |

宿主机验证后状态（2026-12-19 10:40）：驱动保持 `64F3C30C8C3EA1AF`，`NetPickerWfpPoc0` / `NetPickerWfpAgent` Running；GUI 更新为 `CA9FFC473B2E12ACD6C52556B7F7BABB8BC2D716CC9498F62B41534B13348DE1`（174,872,853 字节），同步到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`，好友包 `dist\NetPicker-friend-test.zip` 已重建（181,471,197 字节，SHA256 前缀 `195D9ABCBC04095E`，桌面副本已更新）；`rules.json` 12 条分流 + `blocked_apps.json` 13 条断网合并 25 条，`RuleSetV1` 头 `ruleCount=0x19(25)`，`rulesLoaded=1`；旧 exe/状态备份 `backup\host-20261219-1040\`；默认路由（USB ifIndex 25 / 以太网 ifIndex 12）、两张活动网卡、防火墙三配置启用、外网 HTTP 200 保持正常；使用说明与朋友安装指南已同步。

### Edge 实时速率修复 + “添加应用”移至列表上方 + 空网卡状态整理（2026-12-19，Qt GUI）

问题与根因：
- **Edge 分流生效但实时速率一直 0 B/s**：`NetPickerBackend._monitor_tick()` 对每条分流规则做 TCP ESTATS 字节采样时只遍历 `apps[:10]`（前 10 条规则）。实机 Edge 主程序位于 GameViewer 主程序 + 8 个关联规则之后（第 12 条），其后的 Edge 关联规则同样被截断，因此 `appRates` 从未包含 Edge，界面只能显示 0 B/s。修复：去掉 `[:10]` 上限，采样全部已绑定规则（规则总数本身受 32 条预算限制）。
- **所选网卡无绑定应用时的空状态显示**：提示中“点右上角「添加应用」”随按钮移动失效，且长句在 340px 宽度内自动换行把“隐藏”拆到两行。修复：`EmptyState.qml` 增加 `hintMaxWidth`（SplitPage 设为 470），空状态改为明确换行的居中说明并改为“点击列表上方「添加应用」”。

界面改动：
- `qml/components/NpCard.qml`：新增 `header` 插槽（卡片标题栏右侧控件区）。
- `qml/pages/SplitPage.qml`：新增 `addAppRequested()` 信号；“添加应用”按钮移入“已绑定应用”卡片标题栏右侧（列表正上方，空列表时也始终可见）；空状态标题/提示文案与最大宽度调整。
- `qml/Main.qml`：移除顶部栏“添加应用”按钮（保留暂停/启动），通过 `SplitPage { onAddAppRequested: appPicker.openPicker() }` 打开选择窗口。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 超过 10 条规则的实时采样 | `build\app_rates_test.py`（12 条分流规则，Edge 主程序放第 12 条，模拟连接字节递增） | PASS | 第 12 条 Edge 也被采样并进入 `appRates`，两轮采样后 `up/down > 0`（修复前 `apps[:10]` 会遗漏第 11 条及以后所有规则）；12 条规则全部有速率 |
| 实机监控循环 | 读取实机 19 条规则（含 15 条关联），真实调用 `get_connections_snapshot` + `sample_app_bytes` 两轮 | PASS | `msedge.exe` 进入 `appRates` 且返回非零（实测 37 B/s ↑、6.2 KB/s ↓，随连接流量变化）；TIM/GameViewer 按实际连接状态返回 |
| 界面回归 | `build\app_window_test.py`、`native_qml_select_test.py`、`native_browse_test.py`、`qt_full_picker_test.py`、`qt_interact_test.py`（page 0/1）、`qt_drag_url_test.py`（block/split）、`netpicker_main.py --demo --screenshot` | PASS | 新位置“添加应用”按钮可打开选择窗口；原生选文件、勾选/移除/确定/取消、折叠展开、重置累计、外部拖拽全部通过；QML 日志 0 字节 |
| 空状态布局 | 源码/冻结 demo 截图（选择无规则网卡 WLAN 192.168.1.23） | PASS | 卡片标题栏右侧显示“添加应用”；空状态三行居中展示“当前目标网卡 / 点击列表上方「添加应用」… / 绑定在其他网卡的 N 个应用已隐藏…”，无拆词或截断；`build\shot_empty_new.png` |
| 冻结 exe | `--demo --page 0/1/2 --screenshot` + `build\frozen_ui_test.py`（真实鼠标点击新位置按钮→选择窗口→原生对话框选入 Chrome→取消） | PASS | 三页截图正常、退出码 0、QML/崩溃日志干净；原生对话框选择流程正常且未改动规则 |
| 宿主机实机验证 | 部署新 exe 重启 GUI；`build\live_gui_check.py`（新位置按钮打开选择窗口后取消）；`build\live_edge_rate_check.py`（headless Edge 加载页面产生真实流量并截屏） | PASS | 顶部栏不再有“添加应用”，列表卡片标题栏按钮可用；选择窗口显示约 130 个应用；真实 msedge 流量时实机界面 `msedge` 行显示 `↑ 13.2 KB/s / ↓ 785.2 KB/s`（`build\live_edge_3.png`）；QML 日志无输出、崩溃日志无 fatal；`rules.json` 19 条分流 + `blocked_apps.json` 13 条断网合并 32 条，`RuleSetV1` 头 `ruleCount=0x20(32)` |

宿主机验证后状态（2026-12-19 11:07）：驱动保持 `64F3C30C8C3EA1AF`，`NetPickerWfpPoc0` / `NetPickerWfpAgent` Running；GUI 更新为 `294EE2EA76AC9EBBABA114D4279B0E135D4D5FA03D76FD63EEB413B181431F60`（174,872,355 字节），同步到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`；`rules.json` 19 条分流（4 主程序：TIM / Firefox / GameViewer+8 关联 / Edge+7 关联，均在 USB 192.168.100.100；Edge 组投用后由用户在界面切为严格）+ `blocked_apps.json` 13 条断网合并 32 条；旧 exe/状态备份 `backup\host-20261219-1105\`；好友包 `dist\NetPicker-friend-test.zip` 已重建（181,471,091 字节，SHA256 前缀 `E5CC9FD146583014`，桌面副本更新）；使用说明与朋友安装指南的按钮位置文案已同步。

### 软件多语言配置（简体中文 / English / 日本語，2026-12-19，Qt GUI）

改动：
- 新增 `netpicker_i18n.py`：以简体中文源串为键的 English / 日本語翻译表，支持 `{name}` / `{1}` 占位符、`normalize_language()`（`zh*→zh-CN`、`en*→en`、`ja*→ja`）与全局当前语言（供核心层复用）；缺失翻译自动回退中文。
- `netpicker_qt.py`：新增 `languageChanged` 信号、`language` / `languages` 属性、`i18n(text, lang)` 槽与 `setLanguage(code)` 槽（非 demo 时写入 `settings.json` 的 `language` 字段、更新托盘语言、按当前状态重新生成本地化状态文案，并触发 `languageChanged` / `splitRulesChanged` / `stateChanged`）；`_rules_view()` 的规则状态与严格/兼容标签按当前语言输出；原生文件对话框标题/过滤文案、添加/移除/模式/断网/恢复/托盘自启/流量重置/错误提示等后端消息全部接入翻译；demo 模式默认中文且切换不写真实设置。
- `netpicker_core.py`：`TrayIcon` 支持 `language` 构造参数与 `set_language()`（`NIM_MODIFY` 更新托盘提示，右键菜单“显示主界面/退出并释放规则”按当前语言生成）；驱动/规则上限等异常文案本地化。
- `netpicker_main.py`：单实例激活窗口由原先精确匹配中文标题改为枚举可见窗口并匹配 `NetPicker` 前缀，兼容任意界面语言下的窗口标题。
- QML：`Main.qml`、`SplitPage.qml`、`BlockPage.qml`、`SettingsPage.qml`、`AppPicker.qml`、`NpSelect.qml`、`SparkChart.qml` 全部可见文案改为 `tr("中文源串")` / `trf("模板 {1}", ...)`（通过 `backend.i18n(text, backend.language)` 读取，语言属性变化自动重算绑定）；`SettingsPage.qml` 新增“界面语言 / Language / 表示言語”卡片（`NpSelect`，选项 简体中文 / English / 日本語），切换即时生效；`SparkChart` 空数据文案随语言重绘；`AppPicker` 空已选提示增加 `wrapMode` 防止英文长句溢出。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 翻译覆盖 + 即时切换 | `build\i18n_test.py`（demo 后端加载真实 QML，读取全部 QML Text 文本与窗口标题） | PASS | 初始中文 174 条文本；`setLanguage("en")` 后窗口标题变为 `NetPicker · Split Routing & App Block`、出现 `Split Routing / App Blocking / Add Apps / Language / Kernel engine status` 且中文旧文案消失；打开选择窗口后弹层英文文本 55 条；`setLanguage("ja")` 后标题与页面全部切换为日文；切回中文恢复正常；`languageSelect.currentValue` 同步变化；QML warnings 为空 |
| 语言持久化 | `build\i18n_test.py`（mock `load_settings`/`save_settings`，非 demo 后端调用 `setLanguage`） | PASS | 选择 `en` 写入 `{"language": "en"}`，再切 `ja` 更新为 `{"language": "ja"}`，实例 `language` 属性同步 |
| 翻译键完整性 | 源码扫描（全部 `tr/trf/backend.i18n/self._t/i18n.tr` 调用） | PASS | EN / JA 缺失键 0，两表键集合一致；未使用的少量保留键不影响功能 |
| 回归测试 | `catalog_test.py`、`app_rates_test.py`、`grouping_logic_test.py`、`related_logic_test.py`、`traffic_stats_test.py`、`related_backend_test.py`、`related_split_test.py`、`app_window_test.py`、`native_qml_select_test.py`、`native_browse_test.py`、`qt_full_picker_test.py`、`qt_interact_test.py`（0/1） | PASS | 全部退出码 0；中文默认下状态/提示断言保持通过；QML 日志 0 字节 |
| 冻结 exe 实机切换 | `build\frozen_i18n_test.py`（`--demo --page 2`，外部真实鼠标点击设置页语言下拉框选择 English / 日本語 / 简体中文） | PASS | 窗口标题依次出现 `应用分流与断网` → `Split Routing & App Block` → `アプリ振り分けと遮断` → 中文；设置页、侧栏、引擎卡片、关于卡片即时切换；截图 `build\frozen_i18n_zh_settings.png`、`frozen_i18n_en_settings.png`、`frozen_i18n_ja_settings.png`；QML 日志增量 0，崩溃日志仅新增启动标记无 fatal |
| 冻结 exe 回归 | `build\frozen_ui_test.py`（选择窗口 + 原生文件对话框选入 Chrome→取消） | PASS | 默认中文下全部流程通过，无 fatal / QML 日志 |
| 宿主机部署实跑 | 替换三处 exe 并重启 GUI；`build\live_gui_check.py` 打开/取消选择窗口 | PASS | 新 GUI 进程存活，窗口正常，选择窗口/取消正常，规则文件与驱动保持不变；QML 日志无输出、崩溃日志无 fatal；`settings.json` 未改动（无 `language` 键时默认 `zh-CN`） |

宿主机验证后状态（2026-12-19 11:45）：驱动保持 `64F3C30C8C3EA1AF`，`NetPickerWfpPoc0` / `NetPickerWfpAgent` Running；GUI 更新为 `B931363D82B8FE3A36307774A54CECE1510AD83837181ECE52E62531DE14D4B7`（174,895,381 字节），同步到 `dist\NetPicker-v2`、`dist\NetPickerWFP`、`build\friend_pkg\NetPicker`；旧 exe/状态备份 `backup\host-20261219-1143\`；`rules.json` 19 条分流 + `blocked_apps.json` 13 条断网合并 32 条，`RuleSetV1` 头 `ruleCount=0x20(32)`；好友包 `dist\NetPicker-friend-test.zip` 已重建（181,493,524 字节，SHA256 前缀 `BC4B083BA1DC51C3`，桌面副本更新）；README 三语言文档与使用说明/朋友安装指南已补充界面语言切换说明。

### 规则上限 32 → 512 升级（2026-12-22，VM + 宿主机）

- 驱动：`NETPICKER_MAX_RULES` 提升到 512，内核规则表与断网中止匹配暂存数组改为按需池分配（`ExAllocatePool2`）；用户态 `rulectl.MAX_RULES` / `netpicker_core.MAX_RULES` 同步为 512，分流与断网仍共享预算且断网优先。
- VM 容量边界：33 条推送成功，`RuleSetV1` 长度 36,184；512 条推送成功，`RuleSetV1` 长度 561,168（`16 + 512 × 1096`）、`count=512`；用户态 513 条被拒 `too many rules: 513 (max 512)`；绕过用户态直接 IOCTL 推 513 条被驱动拒绝 `err=87`，驱动保留原 512 条；清空后 `rulesLoaded=0`，注册表值移除。
- VM 功能回归（新驱动 `B79D16DC7B1DDC3A`）：512 条规则下严格分流（`packetsRewritten 0→1`，NIC2 发送计数增加）、断网连接被拒 `10013` 且 `packetsBlocked +1`、既有连接被中止 `10054`、失效 LUID fail-closed `10013`、清空后直连恢复；写入 512 条后优雅重启，服务自动运行并回放 `rulesLoaded=1` / `count=512`，python 分流规则继续生效。
- VM GUI 冒烟（新冻结 exe `7E13EDF9AEC98457`）：预置 50 条规则（40 分流 + 10 断网，超过旧上限 32）启动后全部加载，`RuleSetV1 count=50`，第 40 位 python 规则功能生效，托盘退出后清理规则与注册表回放；预置 523 条时启动被拒并写入 `gui.log`，驱动保持 `rulesLoaded=0`，进程可正常退出。VM 为 session 0 无交互桌面（窗口 `vis=0`），图形渲染未人工目视确认。
- 宿主机（2026-12-22 11:17）：驱动 `B79D16DC7B1DDC3A`、冻结 exe `7E13EDF9AEC98457`；`rules.json` 新增 `opencode.exe` 严格分流规则（目标 `192.168.100.100` / USB），与 13 条断网合并 33 条，`RuleSetV1` 长度 36,184、`count=33`；`opencode` 进程观测到 `192.168.100.100:443` 已建立连接，常规直连 `223.5.5.5` 与 GitHub API 正常。好友包重建为 181,444,424 字节（SHA256 前缀 `FD6317EF98FA7628`），内含新 exe、新驱动、512 版 `rulectl.exe`（`F850B1F15362819C`）与更新后的使用说明。

## 关键实现说明（影响可用性）

- `ALE_BIND_REDIRECT` 需要 **可写层数据**：使用 `FwpsAcquireClassifyHandle0` + `FwpsAcquireWritableLayerDataPointer0` + `FwpsApplyModifiedLayerData0`。直接写 `LayerData` 不生效（已修复）。
- bind 改写范围：`compat` 仅 wildcard bind（`0.0.0.0` / `::`）；`strict` 额外改写显式单播 bind（v4 跳过 `127/8`、组播、广播、`169.254/16`；v6 跳过 `::1`、`ff00::/8`、`fe80::/10`）。**bind 层仅处理 UDP**：TCP 的 bind（尤其是隐式 loopback bind）不改写，避免破坏进程内 socketpair。
- `ALE_CONNECT_REDIRECT` 只改本地源地址（`FWPS_CONNECT_REQUEST0->localAddressAndPort`），远端不动，因此不需要代理/redirect handle；只对 TCP 生效，承担全部 TCP 源地址选择。loopback 流（本地或远端为 `127/8`、`::1`、`::ffff:127/8`）直接放行不改写。V4/V6 同语义。
- **Fail-closed 在 `ALE_AUTH_CONNECT_V4/V6` 落地**：重定向层不能阻断；命中规则的绑定应用在 `cutoff=1`（目标网卡不可用）、规则缺少对应地址族目标、或新建流程的本地地址不等于规则目标地址时被阻断（TCP `connect` / UDP 首包），不会回落到默认网卡。非绑定应用、loopback 以及防火墙决定都不受影响（未阻断时不改 `actionType`）。`strict` 负责把显式 UDP bind 改写到目标地址；`compat` 不改写显式 bind，但错源流程会被本地地址检查阻断（fail-closed 而非回退）。GUI 新建规则默认 `strict`，并支持在应用列表切换严格/兼容。
- Qt GUI 后台看门狗（180ms，与编辑/下发共用 `_ops_lock`）驱动实时监控 + `apply_cutoff`：目标地址消失/网卡禁用 → 对应地址族 cutoff 下发阻断；恢复 → `cutoff=0`；网卡主 IP 变化时自动跟随新地址；规则/断网列表变化仅签名不同才重推，失败自动重试。关闭窗口按设置驻留托盘或确认退出，退出时清空驱动规则与注册表 blob（保留 `rules.json` / `blocked_apps.json`）。
- 服务化：`wfp_setup.exe install-service` 注册 `NetPickerWfpAgent`（LocalSystem、自动启动、依赖驱动服务），服务内保持动态 BFE 会话（注册 8 个 callout + 8 个 filter）并在 BFE 重启后自愈；规则表同时持久化到 `HKLM\SOFTWARE\NetPicker\RuleSetV1`，开机自动重放（回放失败每 2s 重试，直到驱动设备就绪）。
- 匹配支持（2026-12-25 起）：文件名（大小写不敏感）或**完整规范路径**匹配。内核维护驱动器盘符映射（`\??\X:`、`\Device\HarddiskVolumeN\...` 统一规范化为 DOS 路径 `X:\...`），在 `SET_RULES` 时预计算完整路径/文件名哈希，逐包仅规范化并哈希一次后比对；显式文件名规则（不含路径分隔符）按基名匹配，`*` 匹配全部；不再使用可能串匹配同后缀路径的旧后缀比较。`IOCTL_NETPICKER_ABORT_APP`（`rulectl.abort_app_flows` / `rulectl.py abort-app <full-path>`）按完整路径中止该应用被跟踪的全部流（`FwpsFlowAbort0`）。
- 规则控制面：`rulectl.py add-rule/remove-rule/list-rules/refresh`，状态在 `%ProgramData%\NetPicker\rules.json`；`refresh` 重新解析接口别名对应的 IPv4（NIC 变更后手动触发）。
- 当前规则来源：`SET_RULES`（最多 512 条，首条命中即应用）+ `SET_TARGET_V4`（PoC-1 兼容回退）。
- `wfp_setup.exe` 需与驱动同版本重建：新增 connect redirect / ALE_AUTH_CONNECT / outbound guard 的 callout/filter 注册；旧版 `wfp_setup.exe` 只挂 bind 层。断网规则为零目标 strict 规则（`ifLuid=0`、v4/v6 目标 0），与分流规则共用 `SET_RULES`（上限 512 条），驱动在 `ALE_AUTH_CONNECT` 阻断新流并用 `FwpsFlowAbort0` 中止已跟踪的既有流。
- 驱动卸载/重载（2026-12-25 修复）：`NpEvtDriverUnload` 在 PASSIVE_LEVEL 调用 `NpWfpUnregister`，先清理全部跟踪流上下文（包括 `NpTrackFlow` 槽位复用前的旧流上下文，避免 `FwpsFlowRemoveContext0` 遗漏）再注销 8 个 callout；注销返回 `STATUS_DEVICE_BUSY` 时以 1 ms 间隔重试（最多 200 次），`NpWfpRegister` 部分注册失败会回滚已注册 callout。WDF 随后自动调用 `NpEvtDeviceCleanup`。停止驱动前须先停止 `NetPickerWfpAgent`，否则 `sc stop NetPickerWfpPoc0` 返回 1051（依赖服务运行中）。

## 待测矩阵（未完成）

| 类别 | 样本 | 预期 | 状态 | 备注 |
|---|---|---|---|---|
| TCP 游戏/启动器 | DDNet 20.2.1 | 出站走目标网卡 | DONE（VM） | HTTPS 主列表 + TCP 改写在 `both/tcp` 规则下通过；坏规则 HTTPS 全失败 |
| UDP 游戏 | DDNet 20.2.1 | 出站走目标网卡 | DONE（VM） | 宿主 sink 判据：坏规则 0 包，本机地址规则收到握手 |
| UWP | 待选（如设置/商店/某 UWP） | 可观测/可控或明确限制 | TODO | 需确认 AppContainer 路径/标识形态 |
| 显式 bind 应用 | `explicit_bind_test.py` / TIM 类 | 默认放行；严格模式覆盖 | DONE（VM，strict/compat 均已验证） | `strict` 改写；`compat` 保持原 bind |
| 真实 IM | `TIM.exe` | 按规则放行/阻断 | DONE（VM，服务路径） | 坏 IP 0 连接；本机 IP 7 条 Established |
| IPv6 | 任意 IPv6 连接 | 改写/放行策略明确 | DONE（VM，v4/v6 同语义） | `2001:db8:1::/64` 实测 bind/connect strict/compat |
| 服务化/持久化 | 重启、服务重启 | 规则自动恢复 | DONE（VM） | 注册表重放 + 服务自启动 + BFE 自愈 |
| 未绑定应用 | 任意非规则进程 | 行为不变 | DONE（VM） | `curl2.exe`/PowerShell 在绑定应用被阻断时仍正常 |
| Fail-closed（网卡不可用/目标缺失） | 绑定应用 | 不回落默认网卡，直接阻断 | DONE（VM） | `cutoff=1` 或目标地址不存在：TCP `10013`/curl `exit=7`，`packetsBlocked` 增长；未绑定应用不受影响 |
| DNS 行为 | 系统解析/应用内置 DoH | 记录影响 | PARTIAL（VM） | libcurl 线程解析器在 TCP 规则下的 loopback 冲突已修复；curl 坏规则 DNS 正常、仅连接失败；DNS 由 Dnscache/svchost 发出，不随绑定应用改写 |
| NIC 变更/下线 | 切换网卡/IP、禁用/启用 | 规则自动 fail-closed，恢复后自动放行 | DONE（VM，GUI） | GUI 每秒检测目标地址：禁用网卡 ~1s 写 `cutoff=1`，启用后 ~1s 写 `cutoff=0`；`rules.json` 为持久判据 |
| 开机回放 | 重启 guest | 规则自动恢复 | DONE（VM，修复后） | 注册表 blob 回放 `rulesLoaded=1`；修复前开机首次回放可能因驱动设备未就绪而丢失 |
| 完整路径匹配 + 单应用中止 | 同基名不同目录 A/B、仅文件名规则、`ABORT_APP` | 路径规则只命中目标，同名不误伤；仅中止目标应用 | DONE（VM，2026-12-25） | 规则 A 仅 A 被重定向（`ERR:10051`）、B 走默认源 `172.17.102.155`；反向规则仅 B；文件名规则两者都命中；`ABORT_APP(A)` 中止 A 的保持连接而 B 保持存活；A 新连接继续按规则重定向 |
| 旧连接中止兜底 | 驱动已跟踪流 + 未跟踪/驱动前流 | 两者都被中止并按规则重连 | DONE（VM，2026-12-25） | 直接 `SetTcpEntry rc=0`、子进程 `ConnectionResetError`；未跟踪流驱动 `ABORT_APP` 无操作（`rc=0`）后兜底 `SetTcpEntry rc=0`、子进程 `ConnectionResetError` |
| 驱动停止/重载 | `NetPickerWfpAgent` → `NetPickerWfpPoc0` 停止后重启 | 重载成功、`bfeReady=1`、规则路径可用 | DONE（VM，2026-12-25） | 修复前注销 AUTH_CONNECT callout 返回 `STATUS_DEVICE_BUSY` 且下次加载 `STATUS_FWP_ALREADY_EXISTS`；修复后 stop/start 四步进入 Running/`bfeReady=1`，规则与过滤路径正常 |
| Win10 22H2/Win11 23H2+ | - | 行为一致 | TODO | 当前已覆盖 Win10 22H2 VM |

## 已知限制

- 规则携带具体地址：Qt GUI 看门狗会在网卡主 IP 变化后把规则目标自动更新为新地址并恢复放行（旧源地址的旧连接会被守卫阻断，“实时连接”卡片会标记本地源地址不等于目标地址的旧连接并提供“断开旧连接”）；`rulectl.py refresh` 仅用于无 GUI 时的接口别名刷新。
- 双栈规则需要同时带 v4/v6 目标；只有一族的规则会让另一族被 fail-closed 阻断（这是有意行为，避免从默认网卡泄漏）。
- 链路本地 IPv6（`fe80::/10`）显式 bind 在 strict 下不改写（scope id 处理未实现）；全局/ULA 地址与 connect 重定向可用。
- connect 级重定向仅 TCP；UDP 出口依赖 bind（显式 bind 需 `strict`）。
- 无 UWP/AppContainer 包身份匹配（`MATCH_UWP_PFN` 结构已预留，未实现）；UWP 真实校验需要交互桌面。
- 未做签名/发布级安装包（当前 test-sign + 手工 `sc create` + `install-service`）；IOCTL 安全描述符仍为 PoC 宽松策略。驱动为测试签名：须关闭 Secure Boot 并开启 Windows 测试模式（`testsigning on`），不得用于生产、共享或含敏感数据的机器；GUI 支持 8 种界面语言（简体中文、English、日本語、Deutsch、Français、Español、Italiano、한국어）。
- 应用断网的“既有流中止”仅覆盖驱动已跟踪的流（建立/授权时记入流表）；已存在但未被跟踪的流由 GUI 先用 `IOCTL_NETPICKER_ABORT_APP` 请求驱动中止，再对 IPv4 TCP 使用 `SetTcpEntry` 兜底；仍无法覆盖的 UDP 流要到下一次首包/授权才被阻断（fail-closed 守卫保证不会回落到默认网卡）；断网列表与分流规则合计上限 512 条。绑定或断网主程序时会递归扫描整个产品安装根目录，不设 8 个上限，仅受 512 条规则剩余预算约束；`%SystemRoot%` 下的系统自有二进制永不自动加入，仅在其拥有非回环流量时作为未覆盖项报告。
- Qt GUI 的拖拽/对话框交互已在宿主机通过真实鼠标事件与源码全量测试验证（VM 无交互桌面），未在 VM session 0 中自动化；VM 验证覆盖驱动零目标规则阻断、既有流中止、解除恢复与持久化合并逻辑。
- 重启回放时注册表 blob 的 `cutoff` 按设计归零，开机到 GUI 打开之间不会保持“网卡不可用即阻断”；GUI 打开后立即重算。

### 官方 Logo 统一与 8 语言界面（2026-12-24，Qt GUI）

- 品牌：`assets/FBI.ico` 与官网同源深色圆角图标；`assets/logo.png` 与官网 `site/assets/img/logo.png` 相同（256×256 透明官方 Logo）；`qml/Main.qml` 侧栏品牌区由占位渐变 “N” 方块改为官方 Logo；`packaging/NetPicker.spec` 打包整个 `assets/`，冻结 exe 从 `_MEIPASS/assets/logo.png` 读取。
- 语言：`netpicker_i18n.py` 在原有 zh-CN / en / ja 基础上新增 de / fr / es / it / ko 翻译表（每表 226 键，占位符、换行与前导空格与英文一致），`LANGUAGES`、`normalize_language()`、`translate()`、`missing_translations()`、`validate_tables()` 均覆盖 8 种语言；`netpicker_qt.py` 扩展 `_DEMO_LABELS`；设置页语言下拉框列出全部 8 项并持久化到 `settings.json`。
- 布局：侧栏副标题、设置页引擎状态与指标标签、`NpButton` 文案支持换行/省略，德/法/西长文本不再重叠溢出。
- 文档：新增 `README.de.md`、`README.fr.md`、`README.es.md`、`README.it.md`、`README.ko.md`（与 `README.en.md` 同为 304 行，截图复用 `docs/images/en/`），8 份 README 顶部/底部切换器均覆盖 8 种语言；重新生成 `docs/images/{,en/,ja/}screenshot-*.png` 与官网 `site/assets/img/screens/{en,ja,zh}/*.webp`（新 Logo 与 512 规则上限）；`使用说明.txt`、`朋友安装指南.txt` 同步 8 种界面语言说明。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 翻译表完整性 | `build\check_i18n.py`（源码扫描 + 8 表校验） | PASS | 218 个使用键在 8 张表缺失均为 0；`validate_tables()` 与 `missing_translations()` 均为空 |
| 8 语言源界面 | `build\i18n_all_test.py`（真实 QML，逐语言切换并检查标题/页面/选择器/持久化） | PASS | 8 种语言标题与文本全部通过，无未翻译回退，QML warnings 为空；`setLanguage("ko")` 写入 `{"language": "ko"}`；截图 `build\l10n_shots\<code>_{home,settings,block}.png` |
| 8 语言冻结 exe | `build\frozen_i18n_all_test.py`（真实鼠标展开设置页下拉框，依次切换 de/fr/es/it/ko/en/ja/zh） | PASS | 8 种语言窗口标题与设置页即时切换，截图 `build\l10n_shots\frozen_l10n_<code>_settings.png`；QML 日志增量 0，崩溃日志无 fatal |
| 冻结 exe 回归 | `build\frozen_ui_test.py`（选择窗口 + 原生文件对话框选入 Chrome→取消） | PASS | 默认中文流程通过，QML 日志增量 0、无 fatal |
| README 校验 | `build\check_readmes.py` | PASS | 8 份 README 均 304 行、29 个标题；切换器、内部锚点、截图路径、代码块全部通过 |
| 新冻结包 | `pyinstaller packaging\NetPicker.spec` 生成 `build\gui-dist\NetPicker.exe`，重建 `dist\NetPicker-friend-test.zip` | PASS | exe 174,979,918 字节，SHA-256 `A8FA85767AE0D6A363F6B079DCD95DD1DBF05D291DBB2F7F06A0B2E9B24EEBCF`；zip 181,726,909 字节，SHA-256 `4D15E8FEEF41DD3C26A65887AE14A0500F55DE455714C61574D803519F59DF82`（16 项，`testzip None`），`dist\SHA256SUMS.txt` 同步 |

### 无泄漏加固与驱动重载修复（2026-12-25，Hyper-V VM + 宿主机）

范围：四项用户可见的零泄漏加固 + 驱动卸载/重载根因修复。所有驱动运行验证只在隔离 VM `NetPickerTest-Gen1` 进行，未改动宿主机网络/驱动/服务；GUI 版本升为 2.7；界面语言保持 8 种（zh-CN、en、ja、de、fr、es、it、ko）。

**改动**
- **完整路径内核匹配**：内核维护驱动器盘符映射，把 `\??\X:` 与 `\Device\HarddiskVolumeN\...` 统一规范化为 DOS 路径 `X:\...`；`SET_RULES` 时预计算完整路径/基名哈希，逐包仅规范化并哈希一次后比对。含路径分隔符的规则只匹配完整规范路径；显式文件名规则按基名匹配；`*` 匹配全部；不再用后缀字符串比较（避免 `C:\Other\app.exe` 误命中 `C:\Tools\app.exe`）。
- **关联进程扫描不再设 8 个上限**：绑定或断网主程序时递归扫描整个产品安装根目录，结果按完整规范路径去重，仅受 512 条规则总预算约束；不依赖默认网卡的系统自有二进制（`%SystemRoot%` 下）永不自动加入。
- **运行时覆盖/回填**：后台持续检查新启动的辅助进程、子进程与 Windows 服务，自动补齐缺失规则；对尚未被规则覆盖的进程/服务，只有在其拥有非回环本地 IP 的流量时才报告，并区分角色（应用/服务/辅助/子进程）与原因（系统自有/规则预算不足）。
- **旧连接检测与中止**：绑定应用的活跃 socket 若本地源地址不等于规则目标地址则标记为旧连接；`实时连接` 卡片提供“断开旧连接”按钮。依次调用驱动 `IOCTL_NETPICKER_ABORT_APP`（按完整路径对已跟踪流执行 `FwpsFlowAbort0`）与 `netpicker_core.abort_tcp_connections`（IPv4 TCP `SetTcpEntry` 兜底），并在连接建立后继续强制按当前规则重连；`rulectl.py abort-app <full-path>` / `rulectl.abort_app_flows()` 提供等价 CLI/API。
- **驱动卸载/重载修复**：`NpTrackFlow` 在复用直接映射槽位前移除旧流上下文；`NpRemoveTrackedFlowContexts` 在注销前清理全部跟踪流上下文（`FwpsFlowRemoveContext0`），避免活跃流上下文使 `FwpsCalloutUnregisterById0` 返回 `STATUS_DEVICE_BUSY`、下次加载报 `STATUS_FWP_ALREADY_EXISTS`；`NpUnregisterCallout` 对 `STATUS_DEVICE_BUSY` 以 1 ms 间隔重试最多 200 次；`NpWfpRegister` 部分注册失败时回滚；`NpEvtDriverUnload` 在 PASSIVE_LEVEL 注销，随后由 WDF 调用 `NpEvtDeviceCleanup`。停止顺序：先 `NetPickerWfpAgent` 再 `NetPickerWfpPoc0`（否则 `sc stop` 返回 1051）。
- **界面/文档**：8 份 README（各 304 行/29 标题）、`docs/wfp-poc0-build.md`、`driver/README.md`、`使用说明.txt`、`朋友安装指南.txt` 同步上述行为；GUI 版本 `2.7`；所有发布说明保留 8 语言说明与测试签名驱动警告（须关闭 Secure Boot 并开启 Windows 测试模式，不得用于生产、共享或含敏感数据的机器）。

| 场景 | 操作 | 结果 | 证据 |
|---|---|---|---|
| 驱动修复构建 | `scripts\build-poc0.ps1` + 测试证书 `CN=NetPickerWfpTestCert` | PASS | `build\poc0\NetPickerWfp.sys` 38,280 字节，SHA-256 前缀 `FB566006B3752C46`，证书指纹 `BD21D9AF64B4CFC0E5DED1B3E523994806548CAB`；VM 验证使用同源码测试构建（部署名 `C:\NetPicker\build\poc0\NetPickerWfp_fix2.sys`），随后发布前用 `build-poc0.ps1` 重新签名生成当前 `FB566006B3752C46` |
| 完整路径 + 驱动中止 | `build\poc0\vm_fullpath_abort_test.py`（外部 `223.5.5.5:80` 判别源地址） | PASS（`VM FULLPATH/ABORT OK`） | A 路径规则：A 连接 `ERR:10051`（`WSAENETUNREACH`）、B 源地址 `172.17.102.155`；A 访问目标 `10.77.0.1` 源为 `10.77.0.2`；反向规则仅 B 命中；仅文件名规则 A/B 均命中；`ABORT_APP(A)` 中止 A 的保持 TCP 而 B 存活，A 新连接继续按规则重定向，随后 `ABORT_APP(B)` 成功 |
| 未跟踪流中止兜底 | `build\poc0\vm_abort_fallback_test.py`（VM 本地 `KeepAliveServer` 于 `172.17.102.155`） | PASS（`VM ABORT FALLBACK OK`） | 直接兜底：`SetTcpEntry rc=0`，子进程 `ConnectionResetError`；驱动前/未跟踪流：驱动 `ABORT_APP` 无操作（`rc=0`），回退 `SetTcpEntry rc=0`，子进程 `ConnectionResetError` |
| 驱动停止/重载循环 | VM 管理员：停止 agent + 停止驱动 → 启动驱动 → 启动 agent；规则/过滤验证 | PASS | 驱动 `Running`/`bfeReady=1`，agent 启动后仍 `Running`/`bfeReady=1`，规则与过滤路径生效；测试结束规则已清空，外网连通 `net=True` |
| 宿主机回归 | `related_logic_test.py`、`rule_limit_test.py`、`related_backend_test.py`、`related_split_test.py`、`runtime_coverage_test.py`、`abort_api_test.py`、`check_i18n.py`、`i18n_all_test.py`、`check_readmes.py` | PASS | 全部退出码 0；完整路径/中止 API/覆盖回填/旧连接逻辑与 8 语言检查通过 |
| 8 语言冻结 exe | `build\frozen_i18n_all_test.py`（2.7 新 exe，真实鼠标依次切换 de/fr/es/it/ko/en/ja/zh） | PASS | 8 种语言标题与设置页切换正常，截图 `build\l10n_shots\frozen_l10n_<code>_settings.png`，QML 日志增量 0、无 fatal |
| 冻结 exe 回归 | `build\frozen_ui_test.py`（选择窗口 + 原生文件对话框选入 Chrome→取消） | PASS | 默认中文流程通过，QML 日志增量 0、无 fatal |

**发布记录（2026-12-25 重建）**：GUI 版本 `2.7`（8 种界面语言：简体中文 / English / 日本語 / Deutsch / Français / Español / Italiano / 한국어）；`NetPicker.exe` 175,004,752 字节，SHA-256 `E0B2C7D348B33D9F29FEB4436473FBE99E44235E02ACD733B9E036909D1F6F5`；驱动 `NetPickerWfp.sys` 38,280 字节，SHA-256 `FB566006B3752C4672DAEEE65FA20E5B7CB43949362F1EA9C5F2F454400B264B`；`rulectl.exe` 8,250,949 字节，SHA-256 `025BC0A42450D2867E9053211DF496550D49CC52DA536A50E3DAF9F9ADA47756`；好友包 `dist\NetPicker-friend-test.zip` 181,754,362 字节，SHA-256 `352179AE2FA2D7E37036A7AF83826CA16B10BBBA714C08B98AAC4F5061E0060C`（16 项，`testzip None`，桌面副本同步），`dist\SHA256SUMS.txt` 已同步。宿主机运行中的 `NetPickerWfpPoc0` 驱动路径（`dist\NetPicker-v2\build\poc0\NetPickerWfp.sys`）按安全约束未替换，VM 验证使用修复驱动副本；新驱动随好友包发布。所有发布材料保留测试签名驱动警告：须关闭 Secure Boot 并开启 Windows 测试模式，不得用于生产、共享或含敏感数据的电脑。

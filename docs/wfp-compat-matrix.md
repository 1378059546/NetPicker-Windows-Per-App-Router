# NetPicker WFP 兼容性矩阵（PoC-3）

> 状态：PoC-1/PoC-2/PoC-3 已闭环（显式 bind strict、TCP connect 重定向、IPv6 改写、服务化自启动）；游戏/UWP 仍待补齐。  
> 测试日期：2026-12-12（本机）、2026-12-14（Hyper-V VM）  
> 环境：Windows x64，testsigning on，BFE running，WDK 10.0.19041 + VS2019 BuildTools  
> 驱动：`build/poc0/NetPickerWfp.sys`（KMDF control device `\\.\NetPickerWfp`）  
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

## 关键实现说明（影响可用性）

- `ALE_BIND_REDIRECT` 需要 **可写层数据**：使用 `FwpsAcquireClassifyHandle0` + `FwpsAcquireWritableLayerDataPointer0` + `FwpsApplyModifiedLayerData0`。直接写 `LayerData` 不生效（已修复）。
- bind 改写范围：`compat` 仅 wildcard bind（`0.0.0.0` / `::`）；`strict` 额外改写显式单播 bind（v4 跳过 `127/8`、组播、广播、`169.254/16`；v6 跳过 `::1`、`ff00::/8`、`fe80::/10`）。**bind 层仅处理 UDP**：TCP 的 bind（尤其是隐式 loopback bind）不改写，避免破坏进程内 socketpair。
- `ALE_CONNECT_REDIRECT` 只改本地源地址（`FWPS_CONNECT_REQUEST0->localAddressAndPort`），远端不动，因此不需要代理/redirect handle；只对 TCP 生效，承担全部 TCP 源地址选择。loopback 流（本地或远端为 `127/8`、`::1`、`::ffff:127/8`）直接放行不改写。V4/V6 同语义。
- 服务化：`wfp_setup.exe install-service` 注册 `NetPickerWfpAgent`（LocalSystem、自动启动、依赖驱动服务），服务内保持动态 BFE 会话并在 BFE 重启后自愈；规则表同时持久化到 `HKLM\SOFTWARE\NetPicker\RuleSetV1`，开机自动重放。
- 匹配支持：文件名（大小写不敏感）或完整路径/路径后缀匹配（兼容 `C:\...` 与 `\Device\HarddiskVolume...\...` 形态的后缀比对）；`*` 仅用于调试。
- 规则控制面：`rulectl.py add-rule/remove-rule/list-rules/refresh`，状态在 `%ProgramData%\NetPicker\rules.json`；`refresh` 重新解析接口别名对应的 IPv4（NIC 变更后手动触发）。
- 当前规则来源：`SET_RULES`（最多 32 条，首条命中即应用）+ `SET_TARGET_V4`（PoC-1 兼容回退）。
- `wfp_setup.exe` 需与驱动同版本重建：新增 connect redirect 的 callout/filter 注册；旧版 `wfp_setup.exe` 只挂 bind 层。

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
| DNS 行为 | 系统解析/应用内置 DoH | 记录影响 | PARTIAL（VM） | libcurl 线程解析器在 TCP 规则下的 loopback 冲突已修复；curl 坏规则 DNS 正常、仅连接失败 |
| NIC 变更/下线 | 切换网卡/IP | 规则刷新后生效 | PARTIAL | `rulectl.py refresh` 可重解析别名；无自动跟随 |
| Win10 22H2/Win11 23H2+ | - | 行为一致 | TODO | 当前已覆盖 Win10 22H2 VM |

## 已知限制

- 无自动 NIC IP 跟踪：规则携带具体地址；NIC 变更后需 `rulectl.py refresh`（仅接口别名规则）或重下发。
- 链路本地 IPv6 显式 bind 在 strict 下不改写（scope id 处理未实现）；全局/ULA 地址与 connect 重定向可用。
- connect 级重定向仅 TCP；UDP 出口依赖 bind（显式 bind 需 `strict`）。
- 无 UWP/AppContainer 包身份匹配（`MATCH_UWP_PFN` 结构已预留，未实现）。
- 未做签名/发布级安装包（当前 test-sign + 手工 `sc create` + `install-service`）；IOCTL 安全描述符仍为 PoC 宽松策略。

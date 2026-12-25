# NetPicker — Windows Per-App Split Routing & Network Blocker (WFP)

[简体中文](README.md) | **English** | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md)

A Windows per-app split-routing and internet-cutoff tool powered by a **WFP (Windows Filtering Platform) kernel driver**: bind different applications to a specific outbound NIC while rules are enforced in the kernel. If the target NIC is unavailable the app is **fail-closed** (blocked) and never falls back to the default route. The GUI is built with PySide6 + Qt Quick (`FluentWinUI3` dark theme). It is an open-source ForceBindIP alternative.

> This is a **test-signed build**: the driver is not officially signed/WHQL-certified by Microsoft and is intended only for personal or internal test machines. Secure Boot must be disabled and Windows test signing enabled before installation. See [Security & known limitations](#security--known-limitations).

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Quick start](#quick-start)
- [Usage guide](#usage-guide)
- [Environment setup & running from source](#environment-setup--running-from-source)
- [Build & packaging](#build--packaging)
- [Repository layout](#repository-layout)
- [FAQ](#faq)
- [Security & known limitations](#security--known-limitations)
- [Related documents](#related-documents)
- [License](#license)

## Features

- **Kernel-level per-app split routing**: WFP `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` + `ALE_AUTH_CONNECT` blocking + outbound guard. No proxy, loopback relay or resident monitor is needed. Both UDP bind rewriting and TCP connect rewriting happen in kernel. Path rules match the complete canonical executable path, so a same-named exe in another folder is not affected.
- **Kernel-level app cutoff**: zero-target strict rules combined with `FwpsFlowAbort0` block new connections and immediately tear down established TCP/UDP flows.
- **Fail-closed by design**: when the target NIC is down/disabled, an address family is missing, or a new flow's local address does not match the target, only the bound app is blocked. Traffic never leaks to the default route; unbound apps are unaffected.
- **Automatic related-process bundling**: binding or blocking a main app recursively scans the entire product install root for updaters, helpers, services and child processes (no 8-item cap; bounded only by the remaining 512-rule budget; OS-owned binaries under %SystemRoot% are never auto-added); newly appearing related processes are back-filled automatically at runtime. Rows are collapsed by default as an `N related` pill and can be expanded; mode changes/rebinds/removals apply to the whole group, and individual related rows can still be managed separately.
- **App picker**: the left side lists installed apps (resolved from Start Menu/Desktop shortcuts) merged with running apps, with search and All/Running/Installed filters plus multi-select checkboxes. The right side shows the selected tray. A native Windows file dialog is available for adding any `.exe`/`.lnk`.
- **Per-NIC split list**: the split list shows only apps bound to the currently selected target NIC. Apps bound to other NICs are hidden with a visible hidden count; switching the target NIC does not rebind existing apps.
- **Multilingual UI**: switch between Simplified Chinese / English / Japanese / German / French / Spanish / Italian / Korean immediately in Settings → Language; the choice is saved to `settings.json` and persists across restarts.
- **Live monitoring**: per-app upload/download rates (TCP ESTATS under admin), NIC real-time rate and 60-second chart, per-NIC cumulative traffic (resettable, persisted across restarts), and active connection list.
- **Tray & autostart**: single instance, persistent rules auto-loaded at startup; exiting releases driver rules but keeps saved configuration; optional minimize-to-tray and elevated logon autostart task.
- **Rule budget**: split and block share at most 512 kernel rules (related helpers also consume rule slots).

## Screenshots

![Split routing](docs/images/en/screenshot-split.png)

*Split routing: only apps for the selected target NIC are listed; the "Add app" button sits in the list card header; related helpers are collapsed as "N related".*

![App picker](docs/images/en/screenshot-picker.png)

*App picker: search/filter/multi-select local apps on the left, review selected apps on the right, or open the native file picker.*

![App cutoff](docs/images/en/screenshot-block.png)

*App cutoff: drag running apps to the right, or use "Select app" / "Manual select" to add programs.*

## Quick start

### System requirements

- Windows 10 22H2 / Windows 11 (64-bit; verified on a Windows 10 22H2 VM and a Windows 11 host)
- Administrator account
- **Secure Boot disabled** (required by the test-signed driver)
- **Windows test signing enabled** (handled by the installer; reboot required)
- If BitLocker/device encryption is enabled, back up the recovery key or pause protection first
- End users only need `NetPicker.exe` from the package; no Python or runtime installation is required

### Install the test build

1. Obtain the test package (e.g. `NetPicker-friend-test.zip`) and **extract the whole folder** to a fixed location (e.g. `D:\NetPicker`). Do not copy only `NetPicker.exe`. The package contains `NetPicker.exe`, `tools\rulectl\wfp_setup.exe`, `build\poc0\NetPickerWfp.sys`, `NetPickerWfp.inf`, the test certificate and install/uninstall scripts.
2. Double-click `1-*.cmd` (the install test build script) and accept the UAC prompt. The script will:
   - check that Secure Boot is disabled (and instruct you to disable it in BIOS/UEFI if not);
   - import the test certificate into Local Machine `Trusted Root Certification Authorities` and `Trusted Publishers`;
   - run `bcdedit /set testsigning on` and ask you to reboot now or later;
   - after reboot, run `1-*.cmd` again: it registers and starts the kernel driver service `NetPickerWfpPoc0` and the filter service `NetPickerWfpAgent`, then launches `NetPicker.exe`.
3. The "Test Mode" watermark in the lower-right desktop corner is normal. Do not re-enable Secure Boot after installation, otherwise the driver cannot load.
4. NetPicker requests administrator privileges automatically. Only one instance may run at a time; launching again activates the existing window.

### Uninstall / restore

Double-click `2-*.cmd` (the uninstall/restore script) and follow the prompts to close NetPicker, remove the driver/filter services and test certificate, and turn off test signing (usually requires a reboot). Re-enable Secure Boot in BIOS/UEFI afterwards if desired.

### Check driver/services manually (optional)

To upgrade only `NetPicker.exe`, keep the existing driver/services, exit the old GUI, replace the exe and start it again. Run as administrator:

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

To reload the driver, stop `NetPickerWfpAgent` first, then `NetPickerWfpPoc0` (otherwise `sc stop` returns error 1051), and start them again; the driver removes tracked flow contexts and unregisters callouts on unload, and `rulectl.py status` should report `bfeReady: 1` afterwards. If the driver/services are not installed yet, follow [Install the test build](#install-the-test-build) or see [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md).

## Usage guide

### Split routing

1. **Choose target NIC**: use the dropdown at the top of the "Target NIC" card on the right (USB / Ethernet / Wi-Fi etc.). The refresh button re-enumerates adapters. Below it are NIC status, real-time rate, 60-second chart and cumulative upload/download totals; "Reset" clears cumulative counters for all NICs without affecting live rates, connections or rules.
2. **Add apps**:
   - Click **Add app** at the right side of the "Bound apps" list card header (directly above the list);
   - Or drag `.exe` / `.lnk` files from Explorer onto the list area.
   - In the picker, the left side lists local apps: installed apps are resolved from Start Menu/Desktop shortcuts and merged with currently running apps. Search and filter by All / Running / Installed; click rows to multi-select. The right "Selected apps" tray lets you remove items before confirming. The current target NIC is shown at the top.
   - Click "Browse file…" to open the native Windows file dialog for apps not in the list. Click "Bind selected" to bind to the current target NIC and return to the split page. `.lnk` shortcuts are resolved to real `.exe` paths.
3. **List filtered by target NIC**: the left "Bound apps" list only shows apps bound to the selected target NIC. Apps bound to other NICs are hidden, with the hidden count shown in the card subtitle, bottom notice or empty state. Switching NICs changes the list only and never rebinds existing apps.
4. **Strict / Compat mode**: each row's "Mode" button toggles the rule (applying it to a main app updates the whole related group):
   - **Strict (default)**: rewrites both wildcard and explicit unicast binds (recommended for TIM, QQ, games and other UDP apps that explicitly bind a local NIC);
   - **Compat**: rewrites wildcard binds only; explicit binds to a non-target address are blocked by fail-closed and never fall back to the default NIC.
   - Neither mode falls back to the default NIC on failure.
5. **Automatic related-process bundling**: binding a main app recursively scans the entire product install root and adds updaters, helpers, package-manager components, etc. as related rules targeting the same NIC (no 8-item cap; bounded only by the remaining 512-rule budget; OS-owned binaries under `%SystemRoot%` are excluded). A runtime sweep keeps discovering newly started helpers, descendants and Windows services and back-fills missing rules. The list shows main rows by default, each with an `N related` pill to expand/collapse the group (child rows carry a "Related" badge). Rebinding or changing mode updates the whole group; removing a main app removes the group, while removing one child removes only that child. Helpers that are separately blocked stay blocked. When space is tight the main app has priority and a notice is shown.
6. **Live data and connections**: each rule row shows target address, protocol, status and live upload/download rates; the "Live connections" card below lists active sockets for bound apps and reports uncovered processes/services with non-loopback traffic (role: app/service/helper/descendant; reason: system-owned / rule budget). Sockets of bound apps whose local IP is not the rule target are flagged as stale and can be aborted with "Abort stale connections" so they reconnect under the current rule. Per-app rates rely on TCP ESTATS under administrator privileges (IPv4 TCP connections); UDP-only, IPv6-only or idle connections may show `0 B/s`. NIC-level live rates come from system counters.
7. **When rules take effect**: newly added split rules default to Strict and are applied immediately. On launch the app loads `rules.json` and pushes rules again. After adding/rebinding/toggling a rule, existing connections/old sockets can be aborted with "Abort stale connections" in the Live connections card (driver `FwpsFlowAbort0` plus IPv4 TCP `SetTcpEntry` fallback) or fully closed by restarting the app to reconnect under the new rule; until then they never leak to the default route (the kernel guard blocks old source addresses in Strict mode).

### App cutoff

- The left "Local apps" list shows running desktop apps (searchable). Drag an app to the right "Blocked apps" card to cut off all of its networking immediately. You can also click **Select app** in the top bar or **Manual select** on the left to open the native Windows file dialog and add `.exe`/`.lnk`, or drop external files onto the right card.
- The kernel uses zero-target strict rules + `FwpsFlowAbort0`: established TCP/UDP connections are aborted and new connections are blocked at `ALE_AUTH_CONNECT`.
- Blocking also recursively scans the entire product install root (no 8-item cap; bounded by the remaining 512-rule budget; OS-owned binaries under `%SystemRoot%` are excluded). Related rows are collapsed by default as an `N related` pill. Dragging the main app back or clicking "Restore" restores the whole group; restoring one child restores only it. "Restore all" clears the blocked list.
- The blocked list is stored in `C:\ProgramData\NetPicker\blocked_apps.json` and merged with split rules before pushing to the driver (one zero-target strict rule per blocked app; at most 512 rules shared with split; when space is tight the main app is kept and omitted helpers are noted).
- **Block wins over split**: if an app matches both split and block rules, the block rule applies. After unblocking, its split rule resumes automatically if still present.
- **Note**: bundled helpers may include components shared by other software (e.g. `WindowsPackageManagerServer.exe`, `winget.exe`). Blocking them affects other local callers of the same executable; expand the main row's `N related` pill and restore that child individually if not needed.

### Settings & tray

- **Start with Windows**: creates the elevated logon scheduled task `NetPickerAutostart`, which starts minimized to tray (`--minimized`). Unchecking removes the task.
- **Minimize to tray on close**: when checked, closing the window only hides it to the tray and rules stay active. Left-click/double-click the tray icon to show the main window; right-click offers "Show main window" or "Exit and release rules".
- When unchecked, closing prompts for confirmation and exits. Exiting (or tray "Exit and release rules") clears driver rules and the persisted rule blob, but keeps `rules.json` / `blocked_apps.json`, which are reloaded automatically on next launch.
- **Language**: choose Simplified Chinese / English / Japanese / German / French / Spanish / Italian / Korean from the "Language" dropdown on the Settings page; the UI updates immediately and the choice is saved automatically for future launches.
- The Settings page shows kernel engine status, driver version, rule counts, rewrite/block counters, autostart and tray state.

### Data & state files

| Path | Purpose |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | Split rules (target NIC address, mode, related-group info) |
| `C:\ProgramData\NetPicker\blocked_apps.json` | Blocked app list (with related groups) |
| `C:\ProgramData\NetPicker\settings.json` | Preferences such as autostart, minimize-to-tray and UI language |
| `C:\ProgramData\NetPicker\traffic_stats.json` | Cumulative per-NIC upload/download bytes (persisted across restarts, resettable in UI) |
| `C:\ProgramData\NetPicker\icons\` | Cached app icons |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | Persisted rule blob replayed by `NetPickerWfpAgent` after reboot/BFE restart |

To back up or migrate, copy the first four JSON files. Total rules are capped at 512 (shared by split and block).

## Environment setup & running from source

### Development requirements

| Component | Version / notes |
| --- | --- |
| OS | Windows 10/11 x64 (administrator privileges) |
| Python | 3.12 x64 (verified with 3.12.3) |
| GUI runtime | PySide6 6.12.1 (Qt Quick / FluentWinUI3), shiboken6 6.12.1 |
| System / COM | psutil (verified 7.2.2, >=5.9), pywin32 (verified 312, >=306) |
| Packaging (optional) | PyInstaller (verified 6.22.3) |
| Driver build (optional) | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK, test-signing tools |

The GUI is a self-contained PySide6 app; end users only need `NetPicker.exe` from the package and do not need Python installed.

### Clone and install dependencies

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Optional build dependency:

```powershell
pip install pyinstaller
```

> If you access GitHub/PyPI through a proxy, configure `HTTP_PROXY` / `HTTPS_PROXY` or a pip mirror first.

### Run the GUI from source

Make sure the driver and filter service are installed and running (see [Quick start](#quick-start) and [WFP build notes](docs/wfp-poc0-build.md)), then run from the repository root:

```powershell
python netpicker_main.py
```

- When launched without elevation it requests administrator privileges and relaunches itself (UAC). A single-instance mutex `Global\NetPickerGuiSingleton_v1` activates the existing window on duplicate launch.
- On startup it loads rules from `C:\ProgramData\NetPicker` and pushes them to the driver. Use `--minimized` to start hidden in the tray.
- **Demo mode** does not read/write real rules or touch the WFP driver, which is convenient for UI debugging and screenshots:

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2` selects Split / Block / Settings.

### Check driver and rule status

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

`status` is expected to report `driverVersion: 2`, `bfeReady: 1`, `rulesLoaded: 1` (when rules are loaded); `packetsRewritten` / `packetsBlocked` increase with traffic.

### Driver build, install and filter service (advanced)

- `scripts\build-poc0.ps1` compiles `driver\driver.c` and `driver\callout.c` with MSVC `cl.exe` / `link.exe`, produces a test-signed `build\poc0\NetPickerWfp.sys` and copies `NetPickerWfp.inf`. The script hard-codes VS2019 Build Tools (MSVC 14.29) and Windows Kits 10.0.19041.0 paths; adjust them for your installation or open `driver\NetPickerWfp.vcxproj` with Visual Studio + WDK.
- See [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md) for full steps and caveats. Common elevated commands:

```powershell
# Enable test signing (Secure Boot must be off; takes effect after reboot)
bcdedit /set testsigning on

# Register and start the kernel driver service
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# Install and start the user-mode filter service (NetPickerWfpAgent, replays rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- After changing WFP layers/callbacks in `callout.c`, rebuild `tools\rulectl\wfp_setup.c` → `wfp_setup.exe` as well (compile command in `docs/wfp-poc0-build.md`).

## Build & packaging

`packaging/NetPicker.spec` bundles the QML UI, icons and PySide6 QML runtime into a single `NetPicker.exe`. From the repository root:

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

The output is `build\gui-dist\NetPicker.exe`. A distribution package must also include the driver/service files (see [Install the test build](#install-the-test-build)); copying only the exe cannot install the kernel driver.

## Repository layout

```text
NetPicker/
├─ netpicker_main.py         # Qt GUI entry, single instance, elevation, --demo/--screenshot
├─ netpicker_qt.py           # Qt Quick backend (properties/slots, sampling, tray, rule push)
├─ netpicker_core.py         # Rule/block persistence, merging, related scan, watchdog
├─ adapters.py / launcher.py # NIC enumeration and .lnk shortcut resolution
├─ qml/                      # Main.qml, pages/, components/ (AppPicker, NpCard, ...)
├─ driver/                   # WFP callout driver (driver.c/callout.c/.inf/.vcxproj)
├─ tools/rulectl/            # rulectl.py and wfp_setup.c/exe
├─ monitor/                  # TCP ESTATS statistics module
├─ scripts/                  # Driver build/install/uninstall scripts
├─ packaging/NetPicker.spec  # PyInstaller spec
├─ requirements.txt          # Python runtime dependencies
├─ docs/                     # WFP design docs, compatibility matrix, build notes
└─ assets/                   # App icon
```

## FAQ

**Q: Why must Secure Boot be disabled and test signing enabled?**

A: The driver is signed with a local test certificate, not Microsoft's official/WHQL signature. With Secure Boot on, the test-signed driver cannot load. The "Test Mode" desktop watermark is expected. Public distribution requires an EV code-signing certificate and Microsoft attestation/WHQL.

**Q: No window after launch, or launching again does nothing?**

A: Check whether an instance is already running (single instance activates the existing window) and make sure you run as administrator. The first launch takes a few seconds to load the driver and rules. Logs are at `%TEMP%\netpicker-qml.log` and `%TEMP%\netpicker-crash.log`.

**Q: Why doesn't an app I just added appear in the split list?**

A: The list only shows apps bound to the currently selected target NIC. Switch to that NIC, or check the card subtitle/bottom notice stating "N apps on other NICs hidden".

**Q: Why do live app rates show 0 B/s even though the app is online?**

A: Per-app rates depend on Windows TCP ESTATS under administrator privileges and count byte deltas for IPv4 TCP connections only. UDP-only, IPv6-only, no-TCP-connection or idle apps show `0 B/s`. NIC-level rates and cumulative totals come from system counters and reflect overall traffic. If an app stays at 0 even after several rules, update to the latest version (a sampling truncation bug has been fixed).

**Q: Why did blocking one app also cut off other software?**

A: Shared components (e.g. `WindowsPackageManagerServer.exe`, `winget.exe`, generic updaters) may have been auto-bundled. Expand the main row's `N related` pill in the blocked list and restore the relevant child individually.

**Q: Will bound apps fall back to the default NIC when the NIC disconnects or the IP changes?**

A: No. Rules are fail-closed: when the target NIC is unavailable, an address-family target is missing, or a new flow's local address does not match, only that app is blocked; it never falls back to the default route, and unbound apps are unaffected. When the NIC recovers or its IP changes, the watchdog (~0.18 s) follows the new primary IP and resumes; old connections can be aborted via "Abort stale connections" or by restarting the app.

**Q: Why does an app still use the old route after changing rules, mode or NIC?**

A: Windows chooses the egress interface when a connection is established; existing sockets are not rebound automatically. Click "Abort stale connections" in the Live connections card to tear down the bound app's old connections (driver-tracked flows plus IPv4 TCP fallback), or fully exit and restart the app. Until then the kernel guard blocks old source addresses so they never fall back to the default NIC.

**Q: Are UWP apps or all games supported?**

A: UWP / AppContainer package-family matching is not implemented and such apps are not auto-listed. You can try dragging/browsing for them, but their networking may not be intercepted. Some anti-cheat/protected processes may also block or refuse to run alongside a test-signed driver.

## Security & known limitations

- The test-signed driver and installer are intended only for trusted personal/internal test machines. Do not install on machines holding sensitive data, managed by corporate security policies, or using BitLocker where reboots are inconvenient. Do not install on shared/multi-user machines (PoC IOCTL security descriptors are permissive).
- UWP / AppContainer package-family matching is not implemented; system services or COM brokers outside the install directory are discovered/reported at runtime by executable/service/process tree, but OS-owned `%SystemRoot%` binaries are never auto-added and are only listed as uncovered when they own non-loopback traffic.
- Auto-bundled related processes from the product tree may include generic components shared with other software; remove or restore them individually if needed. OS-owned `%SystemRoot%` binaries are never auto-added.
- Explicitly bound UDP flows created before a new rule is applied (some games/IM apps) may not be in the driver's tracked flow table; use "Abort stale connections" (tracked flows aborted by the driver, IPv4 TCP via `SetTcpEntry` fallback) or restart the app so they reconnect under the new rule; the fail-closed guard prevents fallback meanwhile.
- Per-app live rates support IPv4 TCP ESTATS only; UDP-only or IPv6-only connections may show `0 B/s` even though their traffic is split.
- Total rule limit is 512 (shared by split + block; related helpers consume slots).
- Verified only on a Windows 10 22H2 VM (including driver stop/reload) and a Windows 11 host; other Windows versions and ARM64 are untested. Public release still requires proper driver signing, tighter IOCTL ACLs and a packaged installer.

## Related documents

- [docs/wfp-plan.md](docs/wfp-plan.md) — WFP plan and overall design
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — compatibility matrix, implementation notes and verification records
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — driver build, install and debugging

## License

Project code is licensed under the MIT License; see [`LICENSE`](LICENSE). Third-party components (PySide6, psutil, pywin32, etc.) follow their own licenses.

---

[简体中文](README.md) | **English** | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md) · [Back to top](#netpicker)

# PoC-0 Build / Test (WFP skeleton)

> Test-signed builds only: Secure Boot must be disabled and Windows Test Mode (`testsigning`) enabled; do not use on production, shared or sensitive-data machines. The GUI ships with 8 UI languages (Simplified Chinese, English, Japanese, German, French, Spanish, Italian, Korean).

This is the minimal "driver loads + callout registers + IOCTL status works" checkpoint.

## Prereqs

- Windows 10/11 x64 test VM (recommended; do not develop kernel PoC on daily driver machine)
- Visual Studio 2019 (or newer) + WDK 10 (matching SDK)
- Enable test signing on the test VM (admin cmd):

```bat
bcdedit /set testsigning on
shutdown /r /t 0
```

- Ensure Base Filtering Engine is running: `sc query BFE`

## Build

Open `driver/NetPickerWfp.vcxproj` in Visual Studio (WDK-installed environment) and build `Debug|x64`.

Expected output (typical):
- `driver/x64/Debug/NetPickerWfp/NetPickerWfp.sys`
- `driver/x64/Debug/NetPickerWfp/NetPickerWfp.inf`

## Install / Start (test VM)

Ensure BFE is running (`sc query BFE`) and test signing is enabled, then run the elevated commands in the
Runtime section below (or use `1-安装测试版.cmd` from a release/friend package, which imports the test
certificate, creates the services and starts the GUI).

## Verify

```powershell
sc query NetPickerWfp
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py status
```

Expected:
- `version` returns driver version 2
- `status` returns `bfeReady=1` when registration succeeded
- `bindRedirectV4Hits`/`V6Hits` increase as connections/binds occur (observe-only)

## Debug logs

PoC-0 uses `KdPrintEx` (DbgPrint). View with:
- DebugView (Capture Kernel) on test machine, or
- WinDbg kernel debug session

## Uninstall

Stop and delete the `NetPickerWfpAgent` / `NetPickerWfpPoc0` services (for example with
`wfp_setup.exe uninstall-service`, `sc stop` / `sc delete`), and restore Secure Boot / test signing as needed.

## PoC-2 / PoC-3 build (actual working path)

The WDK MSBuild driver toolset is not available on this machine, so the driver is
built directly with `cl.exe`/`link.exe` and test-signed:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build-poc0.ps1
# -> build\poc0\NetPickerWfp.sys (signed), NetPickerWfp.inf
```

Rebuild the user-mode filter loader whenever callouts change (new layers must be
registered here or `FwpmCalloutAdd0` fails with FWP_E_CALLOUT_NOT_FOUND):

```powershell
$msvc = "C:\Program Files (x86)\Microsoft Visual Studio\2019\BuildTools\VC\Tools\MSVC\14.29.30133"
$kit  = "C:\Program Files (x86)\Windows Kits\10"; $v = "10.0.19041.0"
& "$msvc\bin\Hostx64\x64\cl.exe" /nologo /W3 /O2 /D_WIN32_WINNT=0x0A00 `
  "/I$msvc\include" "/I$kit\Include\$v\ucrt" "/I$kit\Include\$v\um" "/I$kit\Include\$v\shared" `
  tools\rulectl\wfp_setup.c /Fe:tools\rulectl\wfp_setup.exe /Fo:tools\rulectl\wfp_setup.obj `
  /link "/LIBPATH:$msvc\lib\x64" "/LIBPATH:$kit\Lib\$v\um\x64" "/LIBPATH:$kit\Lib\$v\ucrt\x64" `
  fwpuclnt.lib rpcrt4.lib
```

Runtime (test VM, elevated):

```powershell
sc create NetPickerWfpPoc0 type= kernel start= demand binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc start NetPickerWfpPoc0

# preferred: install the agent service (auto start, survives reboot, re-applies rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service

# or one-shot dynamic session (filters vanish when it exits)
# C:\NetPicker\tools\rulectl\wfp_setup.exe add --wait

python C:\NetPicker\tools\rulectl\rulectl.py status
python C:\NetPicker\tools\rulectl\rulectl.py add-rule msedge.exe 192.168.227.173 tcp strict
python C:\NetPicker\tools\rulectl\rulectl.py add-rule python.exe 192.168.227.173 both compat
python C:\NetPicker\tools\rulectl\rulectl.py list-rules
python C:\NetPicker\tools\rulectl\rulectl.py remove-rule msedge.exe
python C:\NetPicker\tools\rulectl\rulectl.py refresh        # re-resolve interface-alias rules
python C:\NetPicker\tools\rulectl\rulectl.py abort-app C:\Path\To\App.exe   # abort tracked flows for one full path
python C:\NetPicker\tools\rulectl\rulectl.py set-rule python.exe 2001:db8::99 both strict   # IPv6 target
```

To replace or reload the driver, stop the agent service first, then the driver
(`sc stop NetPickerWfpPoc0` alone returns error 1051 while the agent is running):

```powershell
sc.exe stop NetPickerWfpAgent
sc.exe stop NetPickerWfpPoc0
# overwrite build\poc0\NetPickerWfp.sys if upgrading
sc.exe start NetPickerWfpPoc0
sc.exe start NetPickerWfpAgent   # or: wfp_setup.exe install-service
python .\tools\rulectl\rulectl.py status   # expect bfeReady: 1
```

On unload the driver removes all tracked WFP flow contexts and unregisters its
callouts (with rollback/retry on `STATUS_DEVICE_BUSY`), so a stop/start cycle
reloads cleanly without `STATUS_FWP_ALREADY_EXISTS`. The agent replays the
persisted rule blob after it starts.

## Known PoC limits (PoC-3)

- Redirect works at `ALE_BIND_REDIRECT_V4/V6` (wildcard + optional explicit binds) and
  `ALE_CONNECT_REDIRECT_V4/V6` (TCP source address). IPv6 link-local explicit binds are
  skipped in strict mode (no scope-id handling yet).
- UDP source selection relies on the bind layer; explicit-bind apps need `strict`.
- `NetPickerWfpAgent` keeps the BFE session alive and re-applies the registry rule blob
  (`HKLM\SOFTWARE\NetPicker\RuleSetV1`) after start/reboot/BFE restart. The service does not
  yet own NIC→IP resolution (use `rulectl.py refresh`).
- Rules match the complete canonical full path (drive/device aliases normalized); filename-only rules match by base name and `*` matches all. `IOCTL_NETPICKER_ABORT_APP` aborts driver-tracked flows for one full path; the GUI additionally falls back to `SetTcpEntry` for untracked IPv4 TCP flows.
- IOCTL security descriptor is permissive for PoC; tighten before release.
- Test-signed driver only (`testsigning on`); no release signing/installer yet. Secure Boot must stay off and the build is not intended for production, shared or sensitive-data machines.

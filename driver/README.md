# NetPickerWfp Driver

Kernel-mode Windows Filtering Platform (WFP) callout driver for NetPicker.

## Responsibilities

- Exposes the control device `\\.\NetPickerWfp` with IOCTLs for version/status queries and rule push/clear (`NETPICKER_IOCTL_*` in `shared/netpicker_wfp_shared.h`).
- Registers ALE callouts/filters for:
  - `ALE_BIND_REDIRECT_V4/V6` (UDP bind rewriting)
  - `ALE_CONNECT_REDIRECT_V4/V6` (TCP source-address rewriting)
  - `ALE_AUTH_CONNECT_V4/V6` (fail-closed blocking and per-app cut-off)
  - outbound guard (prevents bound traffic leaking through other NICs)
- Accepts up to 512 rules per rule set, matches complete canonical paths
  (`\Device\HarddiskVolumeN\...` and `\??\X:\...` normalized to DOS paths;
  filename-only rules match by base name, `*` matches all), and aborts tracked
  flows for blocked apps or a specific full path with `FwpsFlowAbort0`
  (`IOCTL_NETPICKER_ABORT_APP`).
- Removes all tracked flow contexts and unregisters WFP callouts on unload
  (with rollback on partial registration), so stop/start reloads cleanly.
  Stop `NetPickerWfpAgent` before stopping the driver.

## Files

- `driver.c` / `driver.h` — KMDF entry, control device, IOCTLs and rule storage.
- `callout.c` — WFP provider/sublayer/callout/filter registration and classify callbacks.
- `NetPickerWfp.inf` / `NetPickerWfp.vcxproj` — driver package metadata and VS project.
- `../shared/netpicker_wfp_shared.h` — shared IOCTL and rule structures.

## Build and install

See [`../docs/wfp-poc0-build.md`](../docs/wfp-poc0-build.md). A quick build path is:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build-poc0.ps1
```

The driver is test-signed; Secure Boot must be disabled and Windows test signing enabled on the target machine.

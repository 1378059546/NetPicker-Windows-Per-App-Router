# NetPickerWfp Driver (PoC-0 skeleton)

This directory contains the **PoC-0** WFP callout driver skeleton for NetPicker.

## What PoC-0 does

- Creates a control device: `\\.\NetPickerWfp`
- Handles minimal IOCTLs:
  - `IOCTL_NETPICKER_GET_VERSION`
  - `IOCTL_NETPICKER_GET_STATUS`
  - `IOCTL_NETPICKER_SET_RULES` (stub)
  - `IOCTL_NETPICKER_CLEAR_RULES` (stub)
- Registers WFP provider/sublayer/callouts/filters for:
  - `FWPM_LAYER_ALE_BIND_REDIRECT_V4`
  - `FWPM_LAYER_ALE_BIND_REDIRECT_V6`
- Classify callbacks currently **observe only** (PERMIT + hit counters).

## What PoC-1 must add next

- Parse rule set from IOCTL and store versioned rule table.
- Match by normalized AppID/path.
- In bind-redirect v4 classify: rewrite local address to target NIC IPv4 when wildcard-bound.
- Add safe handling for existing non-wildcard binds, loopback exemption, and fail-open/closed mode.
- Tighten device ACL (currently permissive for PoC).

## Files

- `driver.c` / `driver.h` - KMDF entry, control device, IOCTLs
- `callout.c` - WFP registration and classify callbacks
- `NetPickerWfp.inf` - install INF (WFPCALLOUTS class)
- `NetPickerWfp.vcxproj` - VS/WDK project

See `../docs/wfp-poc0-build.md` for build/test steps.
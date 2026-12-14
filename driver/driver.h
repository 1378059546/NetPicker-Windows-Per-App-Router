#pragma once

#ifndef NDIS60
#define NDIS60 1
#endif

#include <ntddk.h>
#include <wdf.h>
#include <wdmsec.h>
#include <ws2def.h>
#include <ws2ipdef.h>
#include <fwpsk.h>
#include <fwpmk.h>

#include "..\shared\netpicker_wfp_shared.h"

#define NETPICKER_MAX_RULES 32

typedef struct _NP_RULE_ENTRY {
    UINT32 enabled;
    UINT32 matchType;      /* NETPICKER_MATCH_TYPE */
    UINT32 mode;           /* NETPICKER_RULE_MODE */
    UINT32 protocols;      /* bit0=tcp, bit1=udp */
    UINT32 ipVersion;      /* bit0=v4, bit1=v6 */
    UINT64 ifLuid;
    UINT32 v4Addr;         /* network byte order */
    UINT8  v6Addr[16];
    WCHAR  appPath[NETPICKER_MAX_PATH_CHARS];
} NP_RULE_ENTRY, *PNP_RULE_ENTRY;

typedef struct _NP_DEVICE_CONTEXT {
    WDFDEVICE WdfDevice;
    WDFDEVICE ControlDevice;
    HANDLE EngineHandle;

    /* callout/filter runtime ids */
    UINT32 CalloutIdV4;
    UINT32 CalloutIdV6;
    UINT32 CalloutIdConnectV4;
    UINT32 CalloutIdConnectV6;
    UINT64 FilterIdV4;
    UINT64 FilterIdV6;

    /* status counters */
    volatile LONG RulesLoaded;
    volatile LONG BfeReady;
    volatile LONG64 BindRedirectV4Hits;
    volatile LONG64 BindRedirectV6Hits;
    volatile LONG64 AuthConnectV4Hits;   /* connect-redirect V4 classify hits */
    volatile LONG64 AuthConnectV6Hits;   /* connect-redirect V6 classify hits */
    volatile LONG64 PacketsRewritten;    /* bind + connect rewrites */
    volatile LONG64 PacketsBlocked;

    /* PoC-1 compat (single target); also used as fallback. */
    UINT32 HardcodedEnabled;
    UINT32 HardcodedV4Addr; /* network byte order */
    WCHAR  HardcodedAppPath[NETPICKER_MAX_PATH_CHARS];

    /* PoC-2: simple rule table (guarded by RuleLock). */
    WDFSPINLOCK RuleLock;
    ULONG RuleCount;
    NP_RULE_ENTRY Rules[NETPICKER_MAX_RULES];
} NP_DEVICE_CONTEXT, *PNP_DEVICE_CONTEXT;

WDF_DECLARE_CONTEXT_TYPE_WITH_NAME(NP_DEVICE_CONTEXT, NpGetDeviceContext);

DRIVER_INITIALIZE DriverEntry;
EVT_WDF_DRIVER_DEVICE_ADD NpEvtDeviceAdd;
EVT_WDF_DRIVER_UNLOAD NpEvtDriverUnload;
EVT_WDF_IO_QUEUE_IO_DEVICE_CONTROL NpEvtIoDeviceControl;

EVT_WDF_OBJECT_CONTEXT_CLEANUP NpEvtDeviceCleanup;

NTSTATUS NpWfpRegister(_In_ PNP_DEVICE_CONTEXT Ctx, _In_ PDEVICE_OBJECT DeviceObject);
VOID NpWfpUnregister(_In_ PNP_DEVICE_CONTEXT Ctx);
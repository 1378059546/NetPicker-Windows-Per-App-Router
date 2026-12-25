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

#define NETPICKER_MAX_RULES 512
#define NETPICKER_MAX_STALE_TARGETS 16
#define NETPICKER_MAX_DRIVES 26
#define NETPICKER_MAX_DEVICE_PREFIX 64
/* Per-flow table used for "cut network now": every permitted outbound ALE
 * flow is remembered by a compact hash of its app path so that when a block
 * rule is pushed the kernel can abort flows that already existed. Direct
 * mapped; collisions simply evict the oldest entry (new flows are always
 * blocked at ALE_AUTH_CONNECT by the rule itself). */
#define NETPICKER_MAX_TRACKED_FLOWS 4096

typedef struct _NP_TRACKED_FLOW {
    UINT32 used;
    UINT32 generation;
    UINT64 flowId;
    UINT64 pathHash;    /* hash of complete canonical DOS path */
    UINT64 baseHash;    /* hash of base file name (filename-only rules only) */
    UINT8  family;      /* 4 or 6 */
    UINT8  proto;       /* IPPROTO_TCP / IPPROTO_UDP */
    UINT16 reserved;
} NP_TRACKED_FLOW, *PNP_TRACKED_FLOW;

/* Drive-letter <-> NT device path map built at PASSIVE_LEVEL (see
 * NpRefreshDriveMap).  Used to normalize \Device\HarddiskVolumeN\... app ids
 * into DOS paths so rules match the complete normalized path. */
typedef struct _NP_DRIVE_MAP_ENTRY {
    UINT32 valid;
    WCHAR  letter; /* 'A'..'Z' */
    USHORT prefixChars;
    WCHAR  prefix[NETPICKER_MAX_DEVICE_PREFIX]; /* e.g. \Device\HarddiskVolume3 */
} NP_DRIVE_MAP_ENTRY, *PNP_DRIVE_MAP_ENTRY;

/* Previously assigned target addresses remembered by the driver when a rule's
 * target IP changes (DHCP renew, NIC reconnect). Existing sockets keep the old
 * source address; the outbound guard blocks them while they egress a different
 * interface instead of letting them leak through the default NIC. */
typedef struct _NP_STALE_V4 {
    UINT32 valid;
    UINT64 ifLuid;
    UINT32 v4Addr; /* network byte order */
} NP_STALE_V4, *PNP_STALE_V4;

typedef struct _NP_STALE_V6 {
    UINT32 valid;
    UINT64 ifLuid;
    UINT8  v6Addr[16]; /* network byte order */
} NP_STALE_V6, *PNP_STALE_V6;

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
    UINT32 cutoff;         /* 1 = target NIC unavailable -> block the app */
    /* Precomputed at PASSIVE_LEVEL in SET_RULES (under RuleLock) from the
     * canonical full path so per-packet matching only normalizes/hashes the
     * app id once and compares hashes. */
    UINT64 appPathHash;    /* hash of complete canonical DOS path */
    UINT64 baseNameHash;   /* hash of canonical base file name */
    UINT8  hasSlash;
    UINT8  wildcard;
    UINT8  pathValid;
    UINT8  rulePad;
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
    UINT32 CalloutIdAuthV4;
    UINT32 CalloutIdAuthV6;
    UINT32 CalloutIdOutGuardV4;
    UINT32 CalloutIdOutGuardV6;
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

    /* PoC-2: simple rule table (guarded by RuleLock).
     * The table is allocated separately so the device context stays small
     * while the rule budget can grow well beyond the original 32 entries. */
    WDFSPINLOCK RuleLock;
    ULONG RuleCount;
    NP_RULE_ENTRY* Rules;
    ULONG StaleV4Count;
    ULONG StaleV4Next; /* ring insertion index */
    NP_STALE_V4 StaleV4[NETPICKER_MAX_STALE_TARGETS];
    ULONG StaleV6Count;
    ULONG StaleV6Next;
    NP_STALE_V6 StaleV6[NETPICKER_MAX_STALE_TARGETS];
    NP_DRIVE_MAP_ENTRY Drives[NETPICKER_MAX_DRIVES];
    NP_TRACKED_FLOW Flows[NETPICKER_MAX_TRACKED_FLOWS];
} NP_DEVICE_CONTEXT, *PNP_DEVICE_CONTEXT;

WDF_DECLARE_CONTEXT_TYPE_WITH_NAME(NP_DEVICE_CONTEXT, NpGetDeviceContext);

DRIVER_INITIALIZE DriverEntry;
EVT_WDF_DRIVER_DEVICE_ADD NpEvtDeviceAdd;
EVT_WDF_DRIVER_UNLOAD NpEvtDriverUnload;
EVT_WDF_IO_QUEUE_IO_DEVICE_CONTROL NpEvtIoDeviceControl;

EVT_WDF_OBJECT_CONTEXT_CLEANUP NpEvtDeviceCleanup;

NTSTATUS NpWfpRegister(_In_ PNP_DEVICE_CONTEXT Ctx, _In_ PDEVICE_OBJECT DeviceObject);
VOID NpWfpUnregister(_In_ PNP_DEVICE_CONTEXT Ctx);
VOID NpAbortBlockedFlows(_In_ PNP_DEVICE_CONTEXT Ctx);
VOID NpRefreshDriveMap(_In_ PNP_DEVICE_CONTEXT Ctx);
VOID NpPrepareRuleEntry(_In_ PNP_DEVICE_CONTEXT Ctx, _Inout_ PNP_RULE_ENTRY Rule);
VOID NpAbortAppFlows(_In_ PNP_DEVICE_CONTEXT Ctx, _In_ PCUNICODE_STRING AppPath);
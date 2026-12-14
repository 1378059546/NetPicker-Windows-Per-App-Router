#pragma once

/* Shared definitions between NetPickerWfp driver and user-mode components.
 * Version this header carefully; keep structs packed/stable.
 */

#ifdef _KERNEL_MODE
#include <ntddk.h>
#else
#include <windows.h>
#include <stdint.h>
#endif

#define NETPICKER_WFP_DEVICE_NAME      L"\\Device\\NetPickerWfp"
#define NETPICKER_WFP_DOS_NAME         L"\\DosDevices\\NetPickerWfp"
#define NETPICKER_WFP_USER_NAME        L"\\\\.\\NetPickerWfp"

#define NETPICKER_WFP_POOL_TAG         'pPtN' /* NtPp */
#define NETPICKER_WFP_VERSION          1

/* Callout keys (kernel registers; user-mode filters reference them) */
DEFINE_GUID(NETPICKER_CALLOUT_BIND_REDIRECT_V4,
    0x8d6f2a10, 0x9f2b, 0x4d2f, 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x21);
DEFINE_GUID(NETPICKER_CALLOUT_BIND_REDIRECT_V6,
    0x8d6f2a10, 0x9f2b, 0x4d2f, 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x22);
/* PoC-3: outbound connect redirect (source address selection without app bind). */
DEFINE_GUID(NETPICKER_CALLOUT_CONNECT_REDIRECT_V4,
    0x8d6f2a10, 0x9f2b, 0x4d2f, 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x23);
DEFINE_GUID(NETPICKER_CALLOUT_CONNECT_REDIRECT_V6,
    0x8d6f2a10, 0x9f2b, 0x4d2f, 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x24);
DEFINE_GUID(NETPICKER_PROVIDER,
    0x8d6f2a10, 0x9f2b, 0x4d2f, 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x10);

/* IOCTLs (METHOD_BUFFERED) */
#define NETPICKER_IOCTL_BASE           0x800
#define IOCTL_NETPICKER_GET_VERSION \
    CTL_CODE(FILE_DEVICE_NETWORK, NETPICKER_IOCTL_BASE + 0, METHOD_BUFFERED, FILE_READ_ACCESS)
#define IOCTL_NETPICKER_GET_STATUS \
    CTL_CODE(FILE_DEVICE_NETWORK, NETPICKER_IOCTL_BASE + 1, METHOD_BUFFERED, FILE_READ_ACCESS)
#define IOCTL_NETPICKER_SET_RULES \
    CTL_CODE(FILE_DEVICE_NETWORK, NETPICKER_IOCTL_BASE + 2, METHOD_BUFFERED, FILE_WRITE_ACCESS)
#define IOCTL_NETPICKER_CLEAR_RULES \
    CTL_CODE(FILE_DEVICE_NETWORK, NETPICKER_IOCTL_BASE + 3, METHOD_BUFFERED, FILE_WRITE_ACCESS)
/* PoC-1: hardcoded single-target config (replaced by rule table in PoC-2). */
#define IOCTL_NETPICKER_SET_TARGET_V4 \
    CTL_CODE(FILE_DEVICE_NETWORK, NETPICKER_IOCTL_BASE + 4, METHOD_BUFFERED, FILE_WRITE_ACCESS)
#define IOCTL_NETPICKER_CLEAR_TARGET \
    CTL_CODE(FILE_DEVICE_NETWORK, NETPICKER_IOCTL_BASE + 5, METHOD_BUFFERED, FILE_WRITE_ACCESS)

typedef struct _NETPICKER_VERSION {
    UINT32 structSize;
    UINT32 version;
} NETPICKER_VERSION, *PNETPICKER_VERSION;

typedef enum _NETPICKER_RULE_MODE {
    /* COMPAT: only rewrite wildcard (0.0.0.0) binds; keep app's explicit binds. */
    NETPICKER_RULE_MODE_COMPAT = 0,
    /* STRICT: rewrite wildcard AND explicit unicast binds (loopback/multicast/broadcast
     * are never rewritten). Use when an app pins itself to a specific NIC address. */
    NETPICKER_RULE_MODE_STRICT = 1
} NETPICKER_RULE_MODE;

typedef enum _NETPICKER_MATCH_TYPE {
    NETPICKER_MATCH_EXE_PATH = 1,
    NETPICKER_MATCH_UWP_PFN  = 2
} NETPICKER_MATCH_TYPE;

#define NETPICKER_MAX_PATH_CHARS 520

typedef struct _NETPICKER_RULE_V1 {
    UINT32 structSize;
    UINT32 enabled;
    UINT32 matchType;      /* NETPICKER_MATCH_TYPE */
    UINT32 mode;           /* NETPICKER_RULE_MODE */
    UINT32 protocols;      /* bit0=tcp, bit1=udp */
    UINT32 ipVersion;      /* bit0=v4, bit1=v6 */
    UINT64 ifLuid;         /* target interface LUID */
    UINT32 v4Addr;         /* network byte order */
    UINT8  v6Addr[16];     /* network byte order */
    WCHAR  appPath[NETPICKER_MAX_PATH_CHARS]; /* normalized path; UWP PFN reserved */
} NETPICKER_RULE_V1, *PNETPICKER_RULE_V1;

/* (reserved for PoC-2 rule table) */

typedef struct _NETPICKER_RULE_SET_V1 {
    UINT32 structSize;
    UINT32 version;
    UINT32 ruleCount;
    UINT32 reserved;
    /* followed by ruleCount * NETPICKER_RULE_V1 */
} NETPICKER_RULE_SET_V1, *PNETPICKER_RULE_SET_V1;

typedef struct _NETPICKER_STATUS {
    UINT32 structSize;
    UINT32 driverVersion;
    UINT32 rulesLoaded;
    UINT32 bfeReady;
    UINT64 bindRedirectV4Hits;
    UINT64 bindRedirectV6Hits;
    UINT64 authConnectV4Hits;
    UINT64 authConnectV6Hits;
    UINT64 packetsRewritten;
    UINT64 packetsBlocked;
} NETPICKER_STATUS, *PNETPICKER_STATUS;

/* PoC-1: hardcoded bind-redirect target (replaced by rule table in PoC-2) */
#define NETPICKER_MAX_APP_NAME_CHARS 64
typedef struct _NETPICKER_TARGET_V4 {
    UINT32 structSize;
    UINT32 enabled;
    UINT32 v4Addr;                              /* network byte order; 0 = none */
    WCHAR  appFileName[NETPICKER_MAX_APP_NAME_CHARS]; /* file name only, e.g. L"npdemo.exe" */
} NETPICKER_TARGET_V4, *PNETPICKER_TARGET_V4;

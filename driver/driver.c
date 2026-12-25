#include "driver.h"

static UNICODE_STRING g_DeviceName = RTL_CONSTANT_STRING(NETPICKER_WFP_DEVICE_NAME);
static UNICODE_STRING g_DosName = RTL_CONSTANT_STRING(NETPICKER_WFP_DOS_NAME);

/* The control device and its context must be released explicitly at driver
 * unload, at PASSIVE_LEVEL, so WFP callouts are unregistered before the next
 * load of the driver. */
static WDFDEVICE g_ControlDevice = NULL;
static PNP_DEVICE_CONTEXT g_ControlCtx = NULL;

static NTSTATUS NpAllocateRuleTable(_Inout_ PNP_DEVICE_CONTEXT Ctx)
{
    if (Ctx->Rules) {
        return STATUS_SUCCESS;
    }
    Ctx->Rules = (NP_RULE_ENTRY*)ExAllocatePool2(
        POOL_FLAG_NON_PAGED,
        sizeof(NP_RULE_ENTRY) * NETPICKER_MAX_RULES,
        NETPICKER_WFP_POOL_TAG);
    if (!Ctx->Rules) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    return STATUS_SUCCESS;
}

static NTSTATUS NpCreateControlDevice(_In_ WDFDRIVER Driver, _Out_ WDFDEVICE* DeviceOut, _Out_ PNP_DEVICE_CONTEXT* CtxOut)
{
    NTSTATUS status;
    PWDFDEVICE_INIT init = NULL;
    WDFDEVICE device = NULL;
    WDF_OBJECT_ATTRIBUTES attrs;
    PNP_DEVICE_CONTEXT ctx;
    WDF_IO_QUEUE_CONFIG qcfg;
    WDFQUEUE queue = NULL;

    *DeviceOut = NULL;
    *CtxOut = NULL;

    init = WdfControlDeviceInitAllocate(Driver, &SDDL_DEVOBJ_SYS_ALL_ADM_RWX_WORLD_R_RES_R);
    if (!init) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }

    WdfDeviceInitSetDeviceType(init, FILE_DEVICE_NETWORK);
    WdfDeviceInitSetExclusive(init, FALSE);

    status = WdfDeviceInitAssignName(init, &g_DeviceName);
    if (!NT_SUCCESS(status)) {
        WdfDeviceInitFree(init);
        return status;
    }

    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attrs, NP_DEVICE_CONTEXT);
    attrs.EvtCleanupCallback = NpEvtDeviceCleanup;
    status = WdfDeviceCreate(&init, &attrs, &device);
    if (!NT_SUCCESS(status)) {
        /* init freed by WDF on failure */
        return status;
    }

    ctx = NpGetDeviceContext(device);
    RtlZeroMemory(ctx, sizeof(*ctx));
    ctx->WdfDevice = device;
    ctx->HardcodedEnabled = FALSE;
    status = NpAllocateRuleTable(ctx);
    if (!NT_SUCCESS(status)) {
        WdfObjectDelete(device);
        return status;
    }
    {
        WDF_OBJECT_ATTRIBUTES lockAttrs;
        WDF_OBJECT_ATTRIBUTES_INIT(&lockAttrs);
        lockAttrs.ParentObject = device;
        status = WdfSpinLockCreate(&lockAttrs, &ctx->RuleLock);
        if (!NT_SUCCESS(status)) {
            WdfObjectDelete(device);
            return status;
        }
    }
    NpRefreshDriveMap(ctx);

    WDF_IO_QUEUE_CONFIG_INIT_DEFAULT_QUEUE(&qcfg, WdfIoQueueDispatchParallel);
    qcfg.EvtIoDeviceControl = NpEvtIoDeviceControl;
    status = WdfIoQueueCreate(device, &qcfg, WDF_NO_OBJECT_ATTRIBUTES, &queue);
    if (!NT_SUCCESS(status)) {
        WdfObjectDelete(device);
        return status;
    }

    status = WdfDeviceCreateSymbolicLink(device, &g_DosName);
    if (!NT_SUCCESS(status)) {
        WdfObjectDelete(device);
        return status;
    }

    WdfControlFinishInitializing(device);
    *DeviceOut = device;
    *CtxOut = ctx;
    return STATUS_SUCCESS;
}

NTSTATUS DriverEntry(_In_ PDRIVER_OBJECT DriverObject, _In_ PUNICODE_STRING RegistryPath)
{
    WDF_DRIVER_CONFIG config;
    NTSTATUS status;
    WDFDRIVER driver = NULL;
    WDFDEVICE controlDevice = NULL;
    PNP_DEVICE_CONTEXT ctx = NULL;

    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: DriverEntry\n"));
    WDF_DRIVER_CONFIG_INIT(&config, NULL);
    config.EvtDriverUnload = NpEvtDriverUnload;
    config.DriverInitFlags |= WdfDriverInitNonPnpDriver;

    status = WdfDriverCreate(DriverObject, RegistryPath, WDF_NO_OBJECT_ATTRIBUTES, &config, &driver);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: WdfDriverCreate failed 0x%x\n", status));
        return status;
    }

    status = NpCreateControlDevice(driver, &controlDevice, &ctx);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: control device create failed 0x%x\n", status));
        return status;
    }

    status = NpWfpRegister(ctx, WdfDeviceWdmGetDeviceObject(controlDevice));
    if (!NT_SUCCESS(status)) {
        /* Keep device up for diagnostics. */
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: WFP register failed 0x%x (device remains for diagnostics)\n", status));
        status = STATUS_SUCCESS;
    }

    g_ControlDevice = controlDevice;
    g_ControlCtx = ctx;
    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: DriverEntry complete\n"));
    return status;
}

static BOOLEAN NpSameAppPath(_In_ const WCHAR* A, _In_ const WCHAR* B)
{
    ULONG i;
    for (i = 0; i < NETPICKER_MAX_PATH_CHARS; i++) {
        WCHAR ca = A[i];
        WCHAR cb = B[i];
        if (ca >= L'A' && ca <= L'Z') ca = (WCHAR)(ca + (L'a' - L'A'));
        if (cb >= L'A' && cb <= L'Z') cb = (WCHAR)(cb + (L'a' - L'A'));
        if (ca != cb) return FALSE;
        if (ca == 0) return TRUE;
    }
    return TRUE;
}

static VOID NpAddStaleV4Locked(_In_ PNP_DEVICE_CONTEXT Ctx, _In_ UINT32 V4Addr, _In_ UINT64 IfLuid)
{
    ULONG i, idx;
    if (V4Addr == 0) return;
    for (i = 0; i < NETPICKER_MAX_STALE_TARGETS; i++) {
        if (Ctx->StaleV4[i].valid && Ctx->StaleV4[i].v4Addr == V4Addr) {
            Ctx->StaleV4[i].ifLuid = IfLuid;
            return;
        }
    }
    idx = (Ctx->StaleV4Count < NETPICKER_MAX_STALE_TARGETS) ? Ctx->StaleV4Count++ : Ctx->StaleV4Next;
    Ctx->StaleV4Next = (idx + 1) % NETPICKER_MAX_STALE_TARGETS;
    Ctx->StaleV4[idx].valid = 1;
    Ctx->StaleV4[idx].ifLuid = IfLuid;
    Ctx->StaleV4[idx].v4Addr = V4Addr;
}

static VOID NpAddStaleV6Locked(_In_ PNP_DEVICE_CONTEXT Ctx, _In_ const UINT8* V6Addr, _In_ UINT64 IfLuid)
{
    ULONG i, idx;
    for (i = 0; i < NETPICKER_MAX_STALE_TARGETS; i++) {
        if (Ctx->StaleV6[i].valid && RtlEqualMemory(Ctx->StaleV6[i].v6Addr, V6Addr, 16)) {
            Ctx->StaleV6[i].ifLuid = IfLuid;
            return;
        }
    }
    idx = (Ctx->StaleV6Count < NETPICKER_MAX_STALE_TARGETS) ? Ctx->StaleV6Count++ : Ctx->StaleV6Next;
    Ctx->StaleV6Next = (idx + 1) % NETPICKER_MAX_STALE_TARGETS;
    Ctx->StaleV6[idx].valid = 1;
    Ctx->StaleV6[idx].ifLuid = IfLuid;
    RtlCopyMemory(Ctx->StaleV6[idx].v6Addr, V6Addr, 16);
}

static BOOLEAN NpV6IsZero(_In_ const UINT8* Addr)
{
    ULONG i;
    for (i = 0; i < 16; i++) {
        if (Addr[i] != 0) return FALSE;
    }
    return TRUE;
}

NTSTATUS NpEvtDeviceAdd(_In_ WDFDRIVER Driver, _Inout_ PWDFDEVICE_INIT DeviceInit)
{
    NTSTATUS status;
    WDFDEVICE device = NULL;
    WDF_OBJECT_ATTRIBUTES attrs;
    PNP_DEVICE_CONTEXT ctx;
    WDF_IO_QUEUE_CONFIG qcfg;
    WDFQUEUE queue = NULL;

    UNREFERENCED_PARAMETER(Driver);
    WdfDeviceInitSetDeviceType(DeviceInit, FILE_DEVICE_NETWORK);
    WdfDeviceInitSetExclusive(DeviceInit, FALSE);

    status = WdfDeviceInitAssignName(DeviceInit, &g_DeviceName);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: AssignName failed 0x%x\n", status));
        return status;
    }

    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attrs, NP_DEVICE_CONTEXT);
    attrs.EvtCleanupCallback = NpEvtDeviceCleanup;
    status = WdfDeviceCreate(&DeviceInit, &attrs, &device);
    if (!NT_SUCCESS(status)) {
        return status;
    }

    ctx = NpGetDeviceContext(device);
    RtlZeroMemory(ctx, sizeof(*ctx));
    ctx->WdfDevice = device;
    ctx->HardcodedEnabled = FALSE; /* PoC-1 will toggle via IOCTL/config */
    status = NpAllocateRuleTable(ctx);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    {
        WDF_OBJECT_ATTRIBUTES lockAttrs;
        WDF_OBJECT_ATTRIBUTES_INIT(&lockAttrs);
        lockAttrs.ParentObject = device;
        status = WdfSpinLockCreate(&lockAttrs, &ctx->RuleLock);
        if (!NT_SUCCESS(status)) {
            return status;
        }
    }
    NpRefreshDriveMap(ctx);

    WDF_IO_QUEUE_CONFIG_INIT_DEFAULT_QUEUE(&qcfg, WdfIoQueueDispatchParallel);
    qcfg.EvtIoDeviceControl = NpEvtIoDeviceControl;
    status = WdfIoQueueCreate(device, &qcfg, WDF_NO_OBJECT_ATTRIBUTES, &queue);
    if (!NT_SUCCESS(status)) {
        return status;
    }

    status = WdfDeviceCreateSymbolicLink(device, &g_DosName);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: Symlink failed 0x%x\n", status));
        return status;
    }

    status = NpWfpRegister(ctx, WdfDeviceWdmGetDeviceObject(device));
    if (!NT_SUCCESS(status)) {
        /* PoC-0: keep device up for IOCTL/status even if WFP registration fails (e.g. BFE not ready). */
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: WFP register failed 0x%x (device remains for diagnostics)\n", status));
        status = STATUS_SUCCESS;
    }

    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: device added\n"));
    return status;
}

VOID NpEvtDriverUnload(_In_ WDFDRIVER Driver)
{
    PNP_DEVICE_CONTEXT ctx;

    UNREFERENCED_PARAMETER(Driver);
    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: DriverUnload\n"));

    /* EvtDriverUnload runs at PASSIVE_LEVEL before WDF tears down the control
     * device. Unregister all callouts (and all flow contexts) here so the next
     * load cannot fail with STATUS_FWP_ALREADY_EXISTS. WDF will delete the
     * control device and invoke NpEvtDeviceCleanup afterwards. */
    ctx = g_ControlCtx;
    g_ControlCtx = NULL;
    g_ControlDevice = NULL;
    if (ctx) {
        NpWfpUnregister(ctx);
    }
}

VOID NpEvtDeviceCleanup(_In_ WDFOBJECT Object)
{
    WDFDEVICE device = (WDFDEVICE)Object;
    PNP_DEVICE_CONTEXT ctx = NpGetDeviceContext(device);
    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: device cleanup\n"));
    if (g_ControlDevice == device) {
        g_ControlDevice = NULL;
        g_ControlCtx = NULL;
    }
    NpWfpUnregister(ctx);
    if (ctx->Rules) {
        ExFreePoolWithTag(ctx->Rules, NETPICKER_WFP_POOL_TAG);
        ctx->Rules = NULL;
    }
}

VOID NpEvtIoDeviceControl(
    _In_ WDFQUEUE Queue,
    _In_ WDFREQUEST Request,
    _In_ size_t OutputBufferLength,
    _In_ size_t InputBufferLength,
    _In_ ULONG IoControlCode)
{
    NTSTATUS status = STATUS_SUCCESS;
    size_t bytes = 0;
    WDFDEVICE device = WdfIoQueueGetDevice(Queue);
    PNP_DEVICE_CONTEXT ctx = NpGetDeviceContext(device);

    UNREFERENCED_PARAMETER(InputBufferLength);
    UNREFERENCED_PARAMETER(OutputBufferLength);

    switch (IoControlCode) {
    case IOCTL_NETPICKER_GET_VERSION: {
        PNETPICKER_VERSION out = NULL;
        status = WdfRequestRetrieveOutputBuffer(Request, sizeof(*out), (PVOID*)&out, NULL);
        if (NT_SUCCESS(status)) {
            out->structSize = sizeof(*out);
            out->version = NETPICKER_WFP_VERSION;
            bytes = sizeof(*out);
        }
        break;
    }
    case IOCTL_NETPICKER_GET_STATUS: {
        PNETPICKER_STATUS out = NULL;
        status = WdfRequestRetrieveOutputBuffer(Request, sizeof(*out), (PVOID*)&out, NULL);
        if (NT_SUCCESS(status)) {
            RtlZeroMemory(out, sizeof(*out));
            out->structSize = sizeof(*out);
            out->driverVersion = NETPICKER_WFP_VERSION;
            out->rulesLoaded = (UINT32)ctx->RulesLoaded;
            out->bfeReady = (UINT32)ctx->BfeReady;
            out->bindRedirectV4Hits = (UINT64)ctx->BindRedirectV4Hits;
            out->bindRedirectV6Hits = (UINT64)ctx->BindRedirectV6Hits;
            out->authConnectV4Hits = (UINT64)ctx->AuthConnectV4Hits;
            out->authConnectV6Hits = (UINT64)ctx->AuthConnectV6Hits;
            out->packetsRewritten = (UINT64)ctx->PacketsRewritten;
            out->packetsBlocked = (UINT64)ctx->PacketsBlocked;
            bytes = sizeof(*out);
        }
        break;
    }
    case IOCTL_NETPICKER_SET_RULES: {
        PNETPICKER_RULE_SET_V1 in = NULL;
        size_t inLen = 0;
        UINT32 i;
        UINT32 maxCount;
        PNETPICKER_RULE_V1 rules;

        status = WdfRequestRetrieveInputBuffer(Request, sizeof(*in), (PVOID*)&in, &inLen);
        if (!NT_SUCCESS(status)) break;
        if (in->structSize < sizeof(*in) || in->version != NETPICKER_WFP_VERSION) {
            status = STATUS_INVALID_PARAMETER;
            break;
        }
        maxCount = (UINT32)((inLen - sizeof(*in)) / sizeof(NETPICKER_RULE_V1));
        if (in->ruleCount > maxCount || in->ruleCount > NETPICKER_MAX_RULES) {
            status = STATUS_INVALID_PARAMETER;
            break;
        }
        rules = (PNETPICKER_RULE_V1)((PUCHAR)in + sizeof(*in));
        NpRefreshDriveMap(ctx);

        WdfSpinLockAcquire(ctx->RuleLock);
        /* Remember old target addresses for rules that keep existing while
         * their target IP changes: sockets created before the change still
         * carry the old source address and must not leak via another NIC. */
        if (in->ruleCount == 0) {
            RtlZeroMemory(ctx->StaleV4, sizeof(ctx->StaleV4));
            RtlZeroMemory(ctx->StaleV6, sizeof(ctx->StaleV6));
            ctx->StaleV4Count = 0;
            ctx->StaleV4Next = 0;
            ctx->StaleV6Count = 0;
            ctx->StaleV6Next = 0;
        } else {
            for (i = 0; i < ctx->RuleCount; i++) {
                NP_RULE_ENTRY* old = &ctx->Rules[i];
                UINT32 j;
                PNETPICKER_RULE_V1 nr = NULL;
                if (!old->enabled) continue;
                if (old->v4Addr == 0 && NpV6IsZero(old->v6Addr)) continue;
                for (j = 0; j < in->ruleCount; j++) {
                    if (!rules[j].enabled) continue;
                    if (rules[j].structSize != sizeof(NETPICKER_RULE_V1)) continue;
                    if (rules[j].matchType != NETPICKER_MATCH_EXE_PATH) continue;
                    if (!NpSameAppPath(old->appPath, rules[j].appPath)) continue;
                    nr = &rules[j];
                    break;
                }
                if (!nr) continue; /* rule removed: release, do not carry stale */
                if (old->v4Addr != 0 && old->v4Addr != nr->v4Addr) {
                    /* Bind stale old source to the NEW rule's interface: after a
                     * rebind to another NIC the old socket must not keep egressing
                     * the previous NIC (ifLuid 0 means fail closed on all NICs). */
                    NpAddStaleV4Locked(ctx, old->v4Addr, nr->ifLuid);
                }
                if (!NpV6IsZero(old->v6Addr) &&
                    !RtlEqualMemory(old->v6Addr, nr->v6Addr, 16)) {
                    NpAddStaleV6Locked(ctx, old->v6Addr, nr->ifLuid);
                }
            }
        }
        RtlZeroMemory(ctx->Rules, sizeof(NP_RULE_ENTRY) * NETPICKER_MAX_RULES);
        ctx->RuleCount = 0;
        for (i = 0; i < in->ruleCount; i++) {
            if (rules[i].structSize != sizeof(NETPICKER_RULE_V1)) continue;
            if (rules[i].matchType != NETPICKER_MATCH_EXE_PATH) continue; /* PoC-2: exe path/name only */
            ctx->Rules[ctx->RuleCount].enabled = rules[i].enabled;
            ctx->Rules[ctx->RuleCount].matchType = rules[i].matchType;
            ctx->Rules[ctx->RuleCount].mode = rules[i].mode;
            ctx->Rules[ctx->RuleCount].protocols = rules[i].protocols;
            ctx->Rules[ctx->RuleCount].ipVersion = rules[i].ipVersion;
            ctx->Rules[ctx->RuleCount].ifLuid = rules[i].ifLuid;
            ctx->Rules[ctx->RuleCount].v4Addr = rules[i].v4Addr;
            RtlCopyMemory(ctx->Rules[ctx->RuleCount].v6Addr, rules[i].v6Addr, 16);
            RtlCopyMemory(ctx->Rules[ctx->RuleCount].appPath, rules[i].appPath, sizeof(ctx->Rules[ctx->RuleCount].appPath));
            ctx->Rules[ctx->RuleCount].cutoff = rules[i].cutoff;
            NpPrepareRuleEntry(ctx, &ctx->Rules[ctx->RuleCount]);
            ctx->RuleCount++;
        }
        /* Current rule targets supersede stale entries for the same address
         * (e.g. the app is later bound back to an earlier NIC / IP). */
        for (i = 0; i < NETPICKER_MAX_STALE_TARGETS; i++) {
            if (ctx->StaleV4[i].valid) {
                UINT32 j;
                for (j = 0; j < ctx->RuleCount; j++) {
                    NP_RULE_ENTRY* r = &ctx->Rules[j];
                    if (r->enabled && r->v4Addr != 0 && r->v4Addr == ctx->StaleV4[i].v4Addr) {
                        ctx->StaleV4[i].valid = 0;
                        break;
                    }
                }
            }
            if (ctx->StaleV6[i].valid) {
                UINT32 j;
                for (j = 0; j < ctx->RuleCount; j++) {
                    NP_RULE_ENTRY* r = &ctx->Rules[j];
                    if (r->enabled && !NpV6IsZero(r->v6Addr) &&
                        RtlEqualMemory(r->v6Addr, ctx->StaleV6[i].v6Addr, 16)) {
                        ctx->StaleV6[i].valid = 0;
                        break;
                    }
                }
            }
        }
        WdfSpinLockRelease(ctx->RuleLock);
        NpAbortBlockedFlows(ctx);

        InterlockedExchange(&ctx->RulesLoaded, ctx->RuleCount > 0 ? 1 : 0);
        status = STATUS_SUCCESS;
        bytes = 0;
        break;
    }
    case IOCTL_NETPICKER_CLEAR_RULES:
        WdfSpinLockAcquire(ctx->RuleLock);
        RtlZeroMemory(ctx->Rules, sizeof(NP_RULE_ENTRY) * NETPICKER_MAX_RULES);
        RtlZeroMemory(ctx->StaleV4, sizeof(ctx->StaleV4));
        RtlZeroMemory(ctx->StaleV6, sizeof(ctx->StaleV6));
        ctx->StaleV4Count = 0;
        ctx->StaleV4Next = 0;
        ctx->StaleV6Count = 0;
        ctx->StaleV6Next = 0;
        ctx->RuleCount = 0;
        WdfSpinLockRelease(ctx->RuleLock);
        ctx->HardcodedEnabled = FALSE;
        ctx->HardcodedV4Addr = 0;
        ctx->HardcodedAppPath[0] = 0;
        InterlockedExchange(&ctx->RulesLoaded, 0);
        status = STATUS_SUCCESS;
        bytes = 0;
        break;
    case IOCTL_NETPICKER_SET_TARGET_V4: {
        /* PoC-1: hardcoded single-target config (see NETPICKER_TARGET_V4). */
        PNETPICKER_TARGET_V4 in = NULL;
        status = WdfRequestRetrieveInputBuffer(Request, sizeof(*in), (PVOID*)&in, NULL);
        if (NT_SUCCESS(status)) {
            size_t nameLen = 0;
            if (in->structSize < sizeof(*in) || !in->enabled || in->v4Addr == 0) {
                status = STATUS_INVALID_PARAMETER;
                break;
            }
            while (nameLen < NETPICKER_MAX_APP_NAME_CHARS - 1 && in->appFileName[nameLen] != 0) {
                nameLen++;
            }
            if (nameLen == 0) {
                status = STATUS_INVALID_PARAMETER;
                break;
            }
            ctx->HardcodedV4Addr = in->v4Addr;
            RtlZeroMemory(ctx->HardcodedAppPath, sizeof(ctx->HardcodedAppPath));
            RtlCopyMemory(ctx->HardcodedAppPath, in->appFileName,
                          (nameLen + 1) * sizeof(WCHAR));
            ctx->HardcodedEnabled = TRUE;
            InterlockedExchange(&ctx->RulesLoaded, 1);
            KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL,
                "NetPickerWfp: target set, addr=0x%08x app=%.*ls\n",
                in->v4Addr, (int)nameLen, in->appFileName));
        }
        break;
    }
    case IOCTL_NETPICKER_CLEAR_TARGET:
        ctx->HardcodedEnabled = FALSE;
        ctx->HardcodedV4Addr = 0;
        ctx->HardcodedAppPath[0] = 0;
        InterlockedExchange(&ctx->RulesLoaded, 0);
        status = STATUS_SUCCESS;
        break;
    case IOCTL_NETPICKER_ABORT_APP: {
        PNETPICKER_ABORT_APP_V1 in = NULL;
        UNICODE_STRING appPath;
        size_t nameLen = 0;

        status = WdfRequestRetrieveInputBuffer(Request, sizeof(*in), (PVOID*)&in, NULL);
        if (!NT_SUCCESS(status)) break;
        if (in->structSize < sizeof(*in)) {
            status = STATUS_INVALID_PARAMETER;
            break;
        }
        while (nameLen < NETPICKER_MAX_PATH_CHARS && in->appPath[nameLen] != 0) {
            nameLen++;
        }
        if (nameLen == 0 || nameLen >= NETPICKER_MAX_PATH_CHARS) {
            status = STATUS_INVALID_PARAMETER;
            break;
        }
        appPath.Buffer = in->appPath;
        appPath.Length = (USHORT)(nameLen * sizeof(WCHAR));
        appPath.MaximumLength = (USHORT)((nameLen + 1) * sizeof(WCHAR));
        NpRefreshDriveMap(ctx);
        NpAbortAppFlows(ctx, &appPath);
        status = STATUS_SUCCESS;
        bytes = 0;
        break;
    }
    default:
        status = STATUS_INVALID_DEVICE_REQUEST;
        break;
    }

    if (!NT_SUCCESS(status) && status != STATUS_BUFFER_TOO_SMALL) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_WARNING_LEVEL, "NetPickerWfp: IOCTL 0x%x failed 0x%x\n", IoControlCode, status));
    }
    WdfRequestCompleteWithInformation(Request, status, bytes);
}

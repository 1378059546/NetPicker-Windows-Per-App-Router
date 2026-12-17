/*
 * wfp_setup.exe - NetPickerWfp BFE provider/sublayer/callout/filter loader.
 *
 * Modes:
 *   wfp_setup.exe add [--wait]         one-shot (dynamic session; filters vanish on exit)
 *   wfp_setup.exe install-service      register + start NetPickerWfpAgent (auto start)
 *   wfp_setup.exe uninstall-service    stop + delete NetPickerWfpAgent
 *   wfp_setup.exe --service            service entry point (used by SCM)
 *
 * The service keeps a dynamic WFP session alive, re-creates filters if BFE
 * restarts, and re-applies the rule blob that rulectl.py stores in
 * HKLM\SOFTWARE\NetPicker\RuleSetV1.
 */

#include <windows.h>
#include <fwpmu.h>
#include <stdio.h>
#include <wchar.h>

#include "..\..\shared\netpicker_wfp_shared.h"

#pragma comment(lib, "fwpuclnt.lib")
#pragma comment(lib, "rpcrt4.lib")
#pragma comment(lib, "advapi32.lib")

#define AGENT_SERVICE_NAME L"NetPickerWfpAgent"
#define AGENT_SERVICE_DISPLAY L"NetPicker WFP Agent"
#define DEFAULT_DRIVER_SERVICE L"NetPickerWfpPoc0"
#define REG_RULES_KEY L"SOFTWARE\\NetPicker"
#define REG_RULES_VALUE L"RuleSetV1"

static GUID g_ProviderKey = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x10 } };
static GUID g_SublayerKey = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x11 } };
static GUID g_CalloutKeyV4 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x21 } };
static GUID g_CalloutKeyV6 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x22 } };
static GUID g_CalloutConnectKeyV4 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x23 } };
static GUID g_CalloutConnectKeyV6 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x24 } };
/* Fail-closed blocking callouts (redirect layers cannot block a flow). */
static GUID g_CalloutAuthKeyV4 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x25 } };
static GUID g_CalloutAuthKeyV6 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x26 } };
/* Kernel zero-window guard for already-established flows on a dropped NIC. */
static GUID g_CalloutOutGuardKeyV4 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x27 } };
static GUID g_CalloutOutGuardKeyV6 = { 0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x2, 0x4c, 0x5d, 0x6e, 0x7f, 0x28 } };

static HANDLE g_Engine;
static HANDLE g_StopEvent;
static SERVICE_STATUS_HANDLE g_Ssh;
static SERVICE_STATUS g_Ss;
/* Registry replay is best effort per attempt; at boot the driver device may not
 * be ready yet when the agent first runs, so keep retrying until it succeeds. */
static BOOL g_ReplayDone = FALSE;

static DWORD EngineOpen(HANDLE* engine)
{
    FWPM_SESSION0 session = {0};
    DWORD st;

    session.flags = FWPM_SESSION_FLAG_DYNAMIC;
    session.displayData.name = L"NetPickerWfp Session";
    session.displayData.description = L"NetPickerWfp Session";
    st = FwpmEngineOpen0(NULL, RPC_C_AUTHN_WINNT, NULL, &session, engine);
    return st;
}

static BOOL SublayerExists(HANDLE engine)
{
    FWPM_SUBLAYER0* sub = NULL;
    DWORD st = FwpmSubLayerGetByKey0(engine, &g_SublayerKey, &sub);
    if (st == 0 && sub) {
        FwpmFreeMemory0((void**)&sub);
        return TRUE;
    }
    return FALSE;
}

static DWORD AddOneFilter(HANDLE engine, const wchar_t* name, const GUID* layer, const GUID* calloutKey)
{
    FWPM_FILTER0 filter = {0};
    UINT64 id = 0;

    filter.displayData.name = (wchar_t*)name;
    filter.displayData.description = (wchar_t*)name;
    filter.providerKey = &g_ProviderKey;
    filter.layerKey = *layer;
    filter.subLayerKey = g_SublayerKey;
    filter.weight.type = FWP_EMPTY;
    filter.action.type = FWP_ACTION_CALLOUT_TERMINATING;
    filter.action.calloutKey = *calloutKey;
    return FwpmFilterAdd0(engine, &filter, NULL, &id);
}

static DWORD AddObjects(HANDLE engine)
{
    FWPM_PROVIDER0 provider = {0};
    FWPM_SUBLAYER0 sub = {0};
    FWPM_CALLOUT0 callout = {0};
    FWPM_DISPLAY_DATA0 disp = {0};
    DWORD st;

    st = FwpmTransactionBegin0(engine, 0);
    if (st) return st;

    disp.name = L"NetPickerWfp Provider";
    disp.description = L"NetPickerWfp Provider";
    provider.providerKey = g_ProviderKey;
    provider.displayData = disp;
    st = FwpmProviderAdd0(engine, &provider, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    sub.subLayerKey = g_SublayerKey;
    sub.displayData.name = L"NetPickerWfp Sublayer";
    sub.displayData.description = L"NetPickerWfp Sublayer";
    sub.providerKey = &g_ProviderKey;
    sub.weight = 0x0F00;
    st = FwpmSubLayerAdd0(engine, &sub, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    callout.calloutKey = g_CalloutKeyV4;
    callout.displayData.name = L"NetPickerWfp BindRedirect V4";
    callout.displayData.description = L"Bind redirect v4";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_ALE_BIND_REDIRECT_V4;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutKeyV6;
    callout.displayData.name = L"NetPickerWfp BindRedirect V6";
    callout.displayData.description = L"Bind redirect v6";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_ALE_BIND_REDIRECT_V6;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutConnectKeyV4;
    callout.displayData.name = L"NetPickerWfp ConnectRedirect V4";
    callout.displayData.description = L"Connect redirect v4";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_ALE_CONNECT_REDIRECT_V4;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutConnectKeyV6;
    callout.displayData.name = L"NetPickerWfp ConnectRedirect V6";
    callout.displayData.description = L"Connect redirect v6";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_ALE_CONNECT_REDIRECT_V6;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutAuthKeyV4;
    callout.displayData.name = L"NetPickerWfp AuthConnect V4";
    callout.displayData.description = L"Fail-closed block v4";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_ALE_AUTH_CONNECT_V4;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutAuthKeyV6;
    callout.displayData.name = L"NetPickerWfp AuthConnect V6";
    callout.displayData.description = L"Fail-closed block v6";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_ALE_AUTH_CONNECT_V6;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutOutGuardKeyV4;
    callout.displayData.name = L"NetPickerWfp OutboundGuard V4";
    callout.displayData.description = L"Zero-window stale-source leak guard v4";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_OUTBOUND_IPPACKET_V4;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    memset(&callout, 0, sizeof(callout));
    callout.calloutKey = g_CalloutOutGuardKeyV6;
    callout.displayData.name = L"NetPickerWfp OutboundGuard V6";
    callout.displayData.description = L"Zero-window stale-source leak guard v6";
    callout.providerKey = &g_ProviderKey;
    callout.applicableLayer = FWPM_LAYER_OUTBOUND_IPPACKET_V6;
    st = FwpmCalloutAdd0(engine, &callout, NULL, NULL);
    if (st && st != FWP_E_ALREADY_EXISTS) goto abort;

    st = AddOneFilter(engine, L"NetPickerWfp Filter V4", &FWPM_LAYER_ALE_BIND_REDIRECT_V4, &g_CalloutKeyV4);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter V6", &FWPM_LAYER_ALE_BIND_REDIRECT_V6, &g_CalloutKeyV6);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter Connect V4", &FWPM_LAYER_ALE_CONNECT_REDIRECT_V4, &g_CalloutConnectKeyV4);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter Connect V6", &FWPM_LAYER_ALE_CONNECT_REDIRECT_V6, &g_CalloutConnectKeyV6);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter AuthConnect V4", &FWPM_LAYER_ALE_AUTH_CONNECT_V4, &g_CalloutAuthKeyV4);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter AuthConnect V6", &FWPM_LAYER_ALE_AUTH_CONNECT_V6, &g_CalloutAuthKeyV6);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter OutboundGuard V4", &FWPM_LAYER_OUTBOUND_IPPACKET_V4, &g_CalloutOutGuardKeyV4);
    if (st) goto abort;
    st = AddOneFilter(engine, L"NetPickerWfp Filter OutboundGuard V6", &FWPM_LAYER_OUTBOUND_IPPACKET_V6, &g_CalloutOutGuardKeyV6);
    if (st) goto abort;

    st = FwpmTransactionCommit0(engine);
    if (st) goto abort;
    return 0;

abort:
    FwpmTransactionAbort0(engine);
    return st ? st : E_FAIL;
}

/* Push the rule blob saved by rulectl.py into the driver.
 * Returns TRUE when there is nothing to replay or the replay succeeded; FALSE
 * when the driver device/IOCTL was not ready yet (caller retries). */
static BOOL ApplyRulesFromRegistry(void)
{
    HKEY key = NULL;
    DWORD type = 0, size = 0, st;
    BYTE* blob = NULL;
    HANDLE dev;
    DWORD returned = 0;
    BOOL ok = FALSE;

    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, REG_RULES_KEY, 0, KEY_QUERY_VALUE, &key) != ERROR_SUCCESS) {
        return TRUE; /* no saved rules */
    }
    st = RegQueryValueExW(key, REG_RULES_VALUE, NULL, &type, NULL, &size);
    if (st != ERROR_SUCCESS || type != REG_BINARY || size < sizeof(NETPICKER_RULE_SET_V1)) {
        RegCloseKey(key);
        return TRUE;
    }
    blob = (BYTE*)malloc(size);
    if (!blob) {
        RegCloseKey(key);
        return TRUE; /* out of memory: nothing sensible to retry */
    }
    if (RegQueryValueExW(key, REG_RULES_VALUE, NULL, &type, blob, &size) != ERROR_SUCCESS) {
        free(blob);
        RegCloseKey(key);
        return TRUE;
    }
    RegCloseKey(key);

    dev = CreateFileW(NETPICKER_WFP_USER_NAME, GENERIC_READ | GENERIC_WRITE,
                      0, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (dev == INVALID_HANDLE_VALUE) {
        free(blob);
        return FALSE;
    }
    ok = DeviceIoControl(dev, IOCTL_NETPICKER_SET_RULES, blob, size, NULL, 0, &returned, NULL) ? TRUE : FALSE;
    CloseHandle(dev);
    free(blob);
    return ok;
}

static void MaybeReplayRules(void)
{
    if (!g_ReplayDone && ApplyRulesFromRegistry()) {
        g_ReplayDone = TRUE;
    }
}

static void EnsureObjects(void)
{
    if (!g_Engine) {
        HANDLE engine = NULL;
        if (EngineOpen(&engine) != 0) return;
        if (!SublayerExists(engine)) {
            if (AddObjects(engine) != 0) {
                FwpmEngineClose0(engine);
                return;
            }
        }
        MaybeReplayRules();
        g_Engine = engine;
        return;
    }

    /* health check: if BFE restarted, our session is gone -> recreate */
    {
        HANDLE chk = NULL;
        if (EngineOpen(&chk) != 0) {
            FwpmEngineClose0(g_Engine);
            g_Engine = NULL;
            return;
        }
        if (!SublayerExists(chk)) {
            FwpmEngineClose0(chk);
            FwpmEngineClose0(g_Engine);
            g_Engine = NULL;
            return;
        }
        FwpmEngineClose0(chk);
    }
    /* 驱动刚启动时设备可能还未就绪：重试注册表回放，成功后恢复正常巡检间隔 */
    MaybeReplayRules();
}

static DWORD WINAPI ServiceWorker(LPVOID unused)
{
    UNREFERENCED_PARAMETER(unused);
    while (WaitForSingleObject(g_StopEvent, 0) == WAIT_TIMEOUT) {
        EnsureObjects();
        WaitForSingleObject(g_StopEvent, g_ReplayDone ? 15000 : 2000);
    }
    return 0;
}

static DWORD WINAPI ServiceCtrlHandler(DWORD ctrl, DWORD eventType, LPVOID data, LPVOID ctx)
{
    UNREFERENCED_PARAMETER(data);
    UNREFERENCED_PARAMETER(ctx);
    UNREFERENCED_PARAMETER(eventType);

    switch (ctrl) {
    case SERVICE_CONTROL_STOP:
    case SERVICE_CONTROL_SHUTDOWN:
        g_Ss.dwCurrentState = SERVICE_STOP_PENDING;
        SetServiceStatus(g_Ssh, &g_Ss);
        SetEvent(g_StopEvent);
        return NO_ERROR;
    case SERVICE_CONTROL_INTERROGATE:
        SetServiceStatus(g_Ssh, &g_Ss);
        return NO_ERROR;
    default:
        return ERROR_CALL_NOT_IMPLEMENTED;
    }
}

static void WINAPI ServiceMain(DWORD argc, LPWSTR* argv)
{
    HANDLE thread;
    UNREFERENCED_PARAMETER(argc);
    UNREFERENCED_PARAMETER(argv);

    g_Ssh = RegisterServiceCtrlHandlerExW(AGENT_SERVICE_NAME, ServiceCtrlHandler, NULL);
    if (!g_Ssh) return;

    ZeroMemory(&g_Ss, sizeof(g_Ss));
    g_Ss.dwServiceType = SERVICE_WIN32_OWN_PROCESS;
    g_Ss.dwCurrentState = SERVICE_START_PENDING;
    g_Ss.dwControlsAccepted = 0;
    g_Ss.dwWin32ExitCode = NO_ERROR;
    g_Ss.dwCheckPoint = 0;
    SetServiceStatus(g_Ssh, &g_Ss);

    g_StopEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    thread = CreateThread(NULL, 0, ServiceWorker, NULL, 0, NULL);
    if (!g_StopEvent || !thread) {
        g_Ss.dwCurrentState = SERVICE_STOPPED;
        g_Ss.dwWin32ExitCode = ERROR_NOT_ENOUGH_MEMORY;
        SetServiceStatus(g_Ssh, &g_Ss);
        return;
    }

    g_Ss.dwCurrentState = SERVICE_RUNNING;
    g_Ss.dwControlsAccepted = SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN;
    SetServiceStatus(g_Ssh, &g_Ss);

    WaitForSingleObject(g_StopEvent, INFINITE);
    WaitForSingleObject(thread, 5000);
    CloseHandle(thread);

    if (g_Engine) {
        FwpmEngineClose0(g_Engine); /* dynamic session: filters removed */
        g_Engine = NULL;
    }
    g_Ss.dwCurrentState = SERVICE_STOPPED;
    g_Ss.dwControlsAccepted = 0;
    SetServiceStatus(g_Ssh, &g_Ss);
}

static int ReportServiceError(const wchar_t* what, DWORD err)
{
    wprintf(L"%s failed: %lu (0x%08lx)\n", what, err, err);
    return 1;
}

static int InstallService(void)
{
    SC_HANDLE scm, svc;
    wchar_t exe[MAX_PATH];
    wchar_t path[MAX_PATH + 32];
    DWORD err;

    if (!GetModuleFileNameW(NULL, exe, MAX_PATH)) {
        return ReportServiceError(L"GetModuleFileName", GetLastError());
    }
    _snwprintf_s(path, MAX_PATH + 32, _TRUNCATE, L"\"%s\" --service", exe);

    scm = OpenSCManagerW(NULL, NULL, SC_MANAGER_ALL_ACCESS);
    if (!scm) return ReportServiceError(L"OpenSCManager", GetLastError());

    /* make the driver start at boot and be a hard dependency */
    {
        SC_HANDLE drv = OpenServiceW(scm, DEFAULT_DRIVER_SERVICE, SERVICE_CHANGE_CONFIG);
        if (drv) {
            ChangeServiceConfigW(drv, SERVICE_NO_CHANGE, SERVICE_AUTO_START, SERVICE_NO_CHANGE,
                                 NULL, NULL, NULL, NULL, NULL, NULL, NULL);
            CloseServiceHandle(drv);
        } else {
            wprintf(L"warning: driver service %s not found (create it first)\n", DEFAULT_DRIVER_SERVICE);
        }
    }

    svc = CreateServiceW(scm, AGENT_SERVICE_NAME, AGENT_SERVICE_DISPLAY,
                         SERVICE_ALL_ACCESS, SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START,
                         SERVICE_ERROR_NORMAL, path, NULL, NULL, DEFAULT_DRIVER_SERVICE,
                         L"LocalSystem", NULL);
    if (!svc) {
        err = GetLastError();
        if (err == ERROR_SERVICE_EXISTS) {
            svc = OpenServiceW(scm, AGENT_SERVICE_NAME, SERVICE_ALL_ACCESS);
            if (svc) {
                ChangeServiceConfigW(svc, SERVICE_NO_CHANGE, SERVICE_AUTO_START, SERVICE_NO_CHANGE,
                                     path, NULL, NULL, DEFAULT_DRIVER_SERVICE, L"LocalSystem", NULL, NULL);
            }
        }
        if (!svc) {
            CloseServiceHandle(scm);
            return ReportServiceError(L"CreateService", err);
        }
    } else {
        wprintf(L"service created: %s\n", AGENT_SERVICE_NAME);
    }

    if (!StartServiceW(svc, 0, NULL)) {
        err = GetLastError();
        if (err != ERROR_SERVICE_ALREADY_RUNNING) {
            wprintf(L"warning: StartService failed: %lu\n", err);
        }
    } else {
        wprintf(L"service started: %s\n", AGENT_SERVICE_NAME);
    }

    CloseServiceHandle(svc);
    CloseServiceHandle(scm);
    wprintf(L"agent path: %s\n", path);
    return 0;
}

static int UninstallService(void)
{
    SC_HANDLE scm, svc;
    SERVICE_STATUS ss;
    DWORD err = 0;

    scm = OpenSCManagerW(NULL, NULL, SC_MANAGER_ALL_ACCESS);
    if (!scm) return ReportServiceError(L"OpenSCManager", GetLastError());

    svc = OpenServiceW(scm, AGENT_SERVICE_NAME, SERVICE_STOP | DELETE | SERVICE_QUERY_STATUS);
    if (!svc) {
        CloseServiceHandle(scm);
        return ReportServiceError(L"OpenService", GetLastError());
    }

    if (ControlService(svc, SERVICE_CONTROL_STOP, &ss)) {
        wprintf(L"service stopping...\n");
        Sleep(1500);
    }
    if (!DeleteService(svc)) err = GetLastError();
    CloseServiceHandle(svc);
    CloseServiceHandle(scm);

    if (err && err != ERROR_SERVICE_MARKED_FOR_DELETE) {
        return ReportServiceError(L"DeleteService", err);
    }
    wprintf(L"service removed: %s\n", AGENT_SERVICE_NAME);
    return 0;
}

static DWORD DoAdd(BOOL wait)
{
    HANDLE engine = NULL;
    DWORD st;

    st = EngineOpen(&engine);
    printf("FwpmEngineOpen0=0x%08x\n", st);
    if (st) return st;

    st = AddObjects(engine);
    printf("AddObjects=0x%08x\n", st);
    if (st) { FwpmEngineClose0(engine); return st; }

    printf("Filters active. Press Enter to remove...\n");
    fflush(stdout);
    if (wait) (void)getchar();
    FwpmEngineClose0(engine);
    printf("Session closed (filters removed).\n");
    return 0;
}

int wmain(int argc, wchar_t** argv)
{
    if (argc < 2) {
        printf("usage:\n"
               "  wfp_setup.exe add [--wait]\n"
               "  wfp_setup.exe install-service [--driver <name>]\n"
               "  wfp_setup.exe uninstall-service\n");
        return 2;
    }
    if (_wcsicmp(argv[1], L"--service") == 0) {
        SERVICE_TABLE_ENTRYW table[] = {
            { (LPWSTR)AGENT_SERVICE_NAME, ServiceMain },
            { NULL, NULL }
        };
        if (!StartServiceCtrlDispatcherW(table)) {
            printf("StartServiceCtrlDispatcher failed: %lu\n", GetLastError());
            return 1;
        }
        return 0;
    }
    if (_wcsicmp(argv[1], L"add") == 0) {
        BOOL wait = (argc >= 3 && _wcsicmp(argv[2], L"--wait") == 0);
        return (int)DoAdd(wait);
    }
    if (_wcsicmp(argv[1], L"install-service") == 0) return InstallService();
    if (_wcsicmp(argv[1], L"uninstall-service") == 0) return UninstallService();

    printf("unknown command\n");
    return 2;
}

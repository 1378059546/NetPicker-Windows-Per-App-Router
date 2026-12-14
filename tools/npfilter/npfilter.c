/*
 * npfilter - manage the WFP filters that invoke the NetPickerWfp kernel callouts.
 *
 * The driver only registers callouts; BFE (Base Filtering Engine) will not
 * invoke them until a filter references the callout key. This tool adds such
 * filters at the ALE_BIND_REDIRECT layers (volatile, gone after reboot).
 *
 * Usage (elevated):
 *   npfilter add      add BIND_REDIRECT V4+V6 filters (match-all; kernel gates per app)
 *   npfilter delete   remove all NetPicker filters
 *   npfilter list     list NetPicker filters
 *
 * Keep the GUIDs below in sync with shared/netpicker_wfp_shared.h.
 */
#include <windows.h>
#include <stdio.h>
#include <fwpmu.h>

#pragma comment(lib, "fwpuclnt.lib")
#pragma comment(lib, "rpcrt4.lib")

static const GUID NETPICKER_PROVIDER = {
    0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x10 } };
static const GUID NETPICKER_CALLOUT_BIND_REDIRECT_V4 = {
    0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x21 } };
static const GUID NETPICKER_CALLOUT_BIND_REDIRECT_V6 = {
    0x8d6f2a10, 0x9f2b, 0x4d2f, { 0x9b, 0x1a, 0x02, 0x4c, 0x5d, 0x6e, 0x7f, 0x22 } };

static HANDLE OpenEngine(void)
{
    HANDLE engine = NULL;
    DWORD err = FwpmEngineOpen0(NULL, RPC_C_AUTHN_WINNT, NULL, NULL, &engine);
    if (err != ERROR_SUCCESS) {
        fprintf(stderr, "FwpmEngineOpen0 failed: %lu\n", err);
    }
    return engine;
}

static DWORD DeleteOurFilters(HANDLE engine, int verbose)
{
    FWPM_FILTER_ENUM_TEMPLATE0 tmpl;
    HANDLE enumHandle = NULL;
    DWORD err;

    memset(&tmpl, 0, sizeof(tmpl));
    tmpl.providerKey = (GUID *)&NETPICKER_PROVIDER;

    err = FwpmFilterCreateEnumHandle0(engine, &tmpl, &enumHandle);
    if (err != ERROR_SUCCESS) {
        if (err == FWP_E_FILTER_NOT_FOUND) return ERROR_SUCCESS;
        fprintf(stderr, "FwpmFilterCreateEnumHandle0 failed: %lu\n", err);
        return err;
    }

    for (;;) {
        FWPM_FILTER0 **entries = NULL;
        UINT32 num = 0;
        UINT32 i;

        err = FwpmFilterEnum0(engine, enumHandle, 256, &entries, &num);
        if (err != ERROR_SUCCESS) {
            fprintf(stderr, "FwpmFilterEnum0 failed: %lu\n", err);
            break;
        }
        if (num == 0) {
            FwpmFreeMemory0((void **)&entries);
            break;
        }
        for (i = 0; i < num; i++) {
            if (verbose) {
                printf("deleting filter id=%llu\n", entries[i]->filterId);
            }
            FwpmFilterDeleteById0(engine, entries[i]->filterId);
        }
        FwpmFreeMemory0((void **)&entries);
        if (num < 256) break;
    }

    FwpmFilterDestroyEnumHandle0(engine, enumHandle);
    return ERROR_SUCCESS;
}

static DWORD AddFilter(HANDLE engine, const GUID *layerKey, const GUID *calloutKey, const wchar_t *name)
{
    FWPM_FILTER0 f;
    UINT64 id = 0;
    DWORD err;

    memset(&f, 0, sizeof(f));
    f.displayData.name = (wchar_t *)name;
    f.displayData.description = (wchar_t *)L"Invokes NetPickerWfp bind-redirect callout (PoC)";
    f.providerKey = (GUID *)&NETPICKER_PROVIDER;
    f.layerKey = *layerKey;
    f.action.type = FWP_ACTION_CALLOUT_TERMINATING;
    f.action.calloutKey = *calloutKey;
    f.weight.type = FWP_EMPTY; /* auto weight */

    err = FwpmFilterAdd0(engine, &f, NULL, &id);
    if (err != ERROR_SUCCESS) {
        fprintf(stderr, "FwpmFilterAdd0 (%ls) failed: %lu\n", name, err);
        return err;
    }
    printf("added filter id=%llu layer=%ls\n", id, name);
    return ERROR_SUCCESS;
}

static DWORD ListOurFilters(HANDLE engine)
{
    FWPM_FILTER_ENUM_TEMPLATE0 tmpl;
    HANDLE enumHandle = NULL;
    DWORD err;

    memset(&tmpl, 0, sizeof(tmpl));
    tmpl.providerKey = (GUID *)&NETPICKER_PROVIDER;

    err = FwpmFilterCreateEnumHandle0(engine, &tmpl, &enumHandle);
    if (err != ERROR_SUCCESS) {
        if (err == FWP_E_FILTER_NOT_FOUND) { printf("no NetPicker filters\n"); return ERROR_SUCCESS; }
        fprintf(stderr, "FwpmFilterCreateEnumHandle0 failed: %lu\n", err);
        return err;
    }

    for (;;) {
        FWPM_FILTER0 **entries = NULL;
        UINT32 num = 0, i;
        err = FwpmFilterEnum0(engine, enumHandle, 256, &entries, &num);
        if (err != ERROR_SUCCESS || num == 0) {
            if (entries) FwpmFreeMemory0((void **)&entries);
            break;
        }
        for (i = 0; i < num; i++) {
            printf("filter id=%llu name=%ls\n", entries[i]->filterId, entries[i]->displayData.name);
        }
        FwpmFreeMemory0((void **)&entries);
        if (num < 256) break;
    }

    FwpmFilterDestroyEnumHandle0(engine, enumHandle);
    return ERROR_SUCCESS;
}

int wmain(int argc, wchar_t **argv)
{
    HANDLE engine;
    DWORD err = ERROR_SUCCESS;

    if (argc < 2) {
        fprintf(stderr, "usage: npfilter add | delete | list\n");
        return 2;
    }

    engine = OpenEngine();
    if (!engine) return 1;

    if (wcscmp(argv[1], L"add") == 0) {
        /* Idempotent: drop previous NetPicker filters first. */
        err = DeleteOurFilters(engine, 0);
        if (err == ERROR_SUCCESS)
            err = AddFilter(engine, &FWPM_LAYER_ALE_BIND_REDIRECT_V4,
                            &NETPICKER_CALLOUT_BIND_REDIRECT_V4,
                            L"NetPicker PoC BindRedirect V4");
        if (err == ERROR_SUCCESS)
            err = AddFilter(engine, &FWPM_LAYER_ALE_BIND_REDIRECT_V6,
                            &NETPICKER_CALLOUT_BIND_REDIRECT_V6,
                            L"NetPicker PoC BindRedirect V6");
    } else if (wcscmp(argv[1], L"delete") == 0) {
        err = DeleteOurFilters(engine, 1);
        if (err == ERROR_SUCCESS) printf("NetPicker filters removed\n");
    } else if (wcscmp(argv[1], L"list") == 0) {
        err = ListOurFilters(engine);
    } else {
        fprintf(stderr, "unknown command: %ls\n", argv[1]);
        err = ERROR_INVALID_PARAMETER;
    }

    FwpmEngineClose0(engine);
    return err == ERROR_SUCCESS ? 0 : 1;
}

#include <initguid.h>
#include "driver.h"

/* PoC-0: kernel-side callout registration only (filters are added from
 * user mode by tools/rulectl/wfp_setup.exe, referencing NETPICKER_CALLOUT_* keys).
 * PoC-2: rule-table driven bind redirect for IPv4 (wildcard binds).
 * PoC-3: (a) STRICT rules also rewrite explicit unicast binds;
 *        (b) ALE_CONNECT_REDIRECT_V4 rewrites the source address of outbound
 *        TCP connections, so apps that never bind can still be pinned to a NIC.
 * Everything else is permitted untouched (fail-open).
 */

static PNP_DEVICE_CONTEXT g_Ctx = NULL;

/* ALE_APP_ID blob is a WCHAR path, not necessarily NUL-terminated.
 * PoC-1 simplification: match on the file-name component only
 * (works for both \device\harddiskvolumeN\... and C:\... forms).
 * PoC-2 replaces this with full normalized-path rule matching.
 */
static BOOLEAN NpGetAppPathFromValue(
    _In_ const FWP_VALUE0* AppIdValue,
    _Out_ PUNICODE_STRING AppPath)
{
    const FWP_BYTE_BLOB* blob;
    USHORT lenChars;

    RtlInitUnicodeString(AppPath, NULL);
    if (!AppIdValue || AppIdValue->type != FWP_BYTE_BLOB_TYPE) {
        return FALSE;
    }
    blob = AppIdValue->byteBlob;
    if (!blob || !blob->data || blob->size < sizeof(WCHAR)) {
        return FALSE;
    }
    AppPath->Buffer = (PWCH)blob->data;
    AppPath->Length = (USHORT)(blob->size & ~((USHORT)1));
    AppPath->MaximumLength = AppPath->Length;
    lenChars = AppPath->Length / (USHORT)sizeof(WCHAR);
    while (lenChars > 0 && AppPath->Buffer[lenChars - 1] == L'\0') {
        lenChars--;
    }
    AppPath->Length = (USHORT)(lenChars * sizeof(WCHAR));
    return AppPath->Length >= sizeof(WCHAR);
}

static VOID NpGetFileName(_In_ PCUNICODE_STRING AppPath, _Out_ PUNICODE_STRING FileName)
{
    USHORT i, lastSlashBytes = 0;
    for (i = 0; i + 1 < AppPath->Length; i += (USHORT)sizeof(WCHAR)) {
        if (AppPath->Buffer[i / sizeof(WCHAR)] == L'\\') {
            lastSlashBytes = (USHORT)(i + (USHORT)sizeof(WCHAR));
        }
    }
    FileName->Buffer = (PWCHAR)((PUCHAR)AppPath->Buffer + lastSlashBytes);
    FileName->Length = (USHORT)(AppPath->Length - lastSlashBytes);
    FileName->MaximumLength = FileName->Length;
}

static BOOLEAN NpUnicodeEndsWithInsensitive(_In_ PCUNICODE_STRING Str, _In_ PCUNICODE_STRING Suffix)
{
    UNICODE_STRING tail;
    USHORT chars, suffixChars;
    if (Str->Length < Suffix->Length) return FALSE;
    chars = Str->Length / sizeof(WCHAR);
    suffixChars = Suffix->Length / sizeof(WCHAR);
    tail.Buffer = Str->Buffer + (chars - suffixChars);
    tail.Length = Suffix->Length;
    tail.MaximumLength = Suffix->Length;
    return RtlEqualUnicodeString(&tail, Suffix, TRUE) ? TRUE : FALSE;
}

static BOOLEAN NpMatchRuleApp(_In_ PCUNICODE_STRING RuleApp, _In_ PCUNICODE_STRING AppPath)
{
    UNICODE_STRING fileName;
    UNICODE_STRING rule = *RuleApp;
    USHORT i;
    BOOLEAN ruleHasSlash = FALSE;

    /* trim trailing NULs/spaces not expected, but be safe */
    while (rule.Length >= sizeof(WCHAR) && rule.Buffer[(rule.Length / sizeof(WCHAR)) - 1] == L'\0') {
        rule.Length -= sizeof(WCHAR);
    }
    if (rule.Length == 0) return FALSE;
    if (rule.Length == sizeof(WCHAR) && rule.Buffer[0] == L'*') return TRUE;

    for (i = 0; i < rule.Length / sizeof(WCHAR); i++) {
        if (rule.Buffer[i] == L'\\') { ruleHasSlash = TRUE; break; }
    }

    NpGetFileName(AppPath, &fileName);
    if (!ruleHasSlash) {
        /* filename-only match */
        return RtlEqualUnicodeString(&fileName, &rule, TRUE) ? TRUE : FALSE;
    }

    /* Full path: exact match, or suffix match (handles C:\... vs \device\harddiskvolume...\...). */
    if (RtlEqualUnicodeString(AppPath, &rule, TRUE)) return TRUE;
    if (NpUnicodeEndsWithInsensitive(AppPath, &rule)) return TRUE;
    /* Kernel ALE app id may use an NT device path (\Device\HarddiskVolumeN\...).
     * Only in that case fall back to the file name; a regular DOS/UNC path must
     * match the rule path so two different apps with the same exe name never
     * inherit each other's rule. */
    if (AppPath->Length >= sizeof(WCHAR) && AppPath->Buffer[0] == L'\\' &&
        (AppPath->Length < 2 * sizeof(WCHAR) || AppPath->Buffer[1] != L'\\')) {
        UNICODE_STRING ruleFile;
        NpGetFileName(&rule, &ruleFile);
        if (ruleFile.Length > 0 && RtlEqualUnicodeString(&fileName, &ruleFile, TRUE)) return TRUE;
    }
    return FALSE;
}

static BOOLEAN NpMatchAppFileName(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWP_VALUE0* AppIdValue)
{
    UNICODE_STRING appPath;
    UNICODE_STRING target;
    if (!Ctx || !Ctx->HardcodedEnabled || !Ctx->HardcodedAppPath[0]) {
        return FALSE;
    }
    RtlInitUnicodeString(&target, Ctx->HardcodedAppPath);
    if (target.Length == sizeof(WCHAR) && target.Buffer[0] == L'*') return TRUE;
    if (!NpGetAppPathFromValue(AppIdValue, &appPath)) return FALSE;
    return NpMatchRuleApp(&target, &appPath);
}

/* PoC-3: rule match result (target + whether explicit binds may be rewritten). */
typedef struct _NP_RULE_MATCH {
    UINT32 v4Addr; /* network byte order; 0 = no IPv4 target for this rule */
    UINT32 mode;   /* NETPICKER_RULE_MODE */
    UINT32 cutoff; /* NETPICKER_CUTOFF_* mask for unavailable families */
    UINT64 ifLuid; /* target interface LUID from the rule */
} NP_RULE_MATCH;

static BOOLEAN NpMatchAnyRuleV4(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWP_VALUE0* AppIdValue,
    _In_ UINT8 Proto,
    _Out_ NP_RULE_MATCH* Match)
{
    UNICODE_STRING appPath;
    ULONG i;
    BOOLEAN matched = FALSE;

    Match->v4Addr = 0;
    Match->mode = NETPICKER_RULE_MODE_COMPAT;
    Match->cutoff = 0;
    Match->ifLuid = 0;

    if (!NpGetAppPathFromValue(AppIdValue, &appPath)) {
        /* still allow "*" fallback on hardcoded rule if app id missing */
        RtlInitUnicodeString(&appPath, NULL);
    }

    WdfSpinLockAcquire(Ctx->RuleLock);
    for (i = 0; i < Ctx->RuleCount; i++) {
        NP_RULE_ENTRY* r = &Ctx->Rules[i];
        UNICODE_STRING ruleApp;
        UINT32 protoMask = 0;
        if (!r->enabled) continue;
        /* Family coverage is decided by the target address below: a rule that
         * only has an IPv6 target blocks IPv4 for that app (fail closed) so a
         * bound application can never leak through another NIC. */
        if (r->protocols != 0) {
            protoMask = r->protocols;
            if (Proto == IPPROTO_TCP && !(protoMask & 0x1)) continue;
            if (Proto == IPPROTO_UDP && !(protoMask & 0x2)) continue;
            if (Proto != IPPROTO_TCP && Proto != IPPROTO_UDP) continue;
        }
        RtlInitUnicodeString(&ruleApp, r->appPath);
        if (!NpMatchRuleApp(&ruleApp, &appPath)) continue;
        Match->v4Addr = r->v4Addr;
        Match->mode = r->mode;
        Match->cutoff = r->cutoff;
        Match->ifLuid = r->ifLuid;
        matched = TRUE;
        break;
    }
    WdfSpinLockRelease(Ctx->RuleLock);
    if (matched) {
        return TRUE;
    }

    /* PoC-1 fallback */
    if (Ctx->HardcodedEnabled && Ctx->HardcodedV4Addr != 0) {
        UNICODE_STRING target;
        RtlInitUnicodeString(&target, Ctx->HardcodedAppPath);
        if (target.Length == sizeof(WCHAR) && target.Buffer[0] == L'*') {
            Match->v4Addr = Ctx->HardcodedV4Addr;
            Match->mode = NETPICKER_RULE_MODE_COMPAT;
            Match->cutoff = 0;
            return TRUE;
        }
        if (appPath.Length > 0 && NpMatchRuleApp(&target, &appPath)) {
            Match->v4Addr = Ctx->HardcodedV4Addr;
            Match->mode = NETPICKER_RULE_MODE_COMPAT;
            Match->cutoff = 0;
            return TRUE;
        }
    }
    return FALSE;
}

/* PoC-3 IPv6: rule match result. */
typedef struct _NP_RULE_MATCH_V6 {
    UINT8  v6Addr[16]; /* network byte order; all zero = no IPv6 target */
    UINT32 mode;       /* NETPICKER_RULE_MODE */
    UINT32 cutoff;     /* NETPICKER_CUTOFF_* mask for unavailable families */
    UINT64 ifLuid;     /* target interface LUID from the rule */
} NP_RULE_MATCH_V6;

static BOOLEAN NpIsZeroV6(_In_ const UINT8* Addr)
{
    ULONG i;
    for (i = 0; i < 16; i++) {
        if (Addr[i] != 0) return FALSE;
    }
    return TRUE;
}

/* 127.0.0.0/8 in either byte order (WFP fixed values are not consistently
 * documented as host- vs network-order across layers). */
static BOOLEAN NpIsLoopbackV4(_In_ UINT32 Addr)
{
    return ((Addr & 0x000000FF) == 0x0000007F) ||
           ((Addr & 0x7F000000) == 0x7F000000);
}

/* ::1 and ::ffff:127.0.0.0/8 */
static BOOLEAN NpIsLoopbackV6Bytes(_In_ const UINT8* b)
{
    static const UINT8 loopback[16] = {0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,1};
    ULONG i;
    if (RtlEqualMemory(b, loopback, 16)) return TRUE;
    for (i = 0; i < 10; i++) {
        if (b[i] != 0) return FALSE;
    }
    return b[10] == 0xFF && b[11] == 0xFF && b[12] == 0x7F;
}

static BOOLEAN NpMatchAnyRuleV6(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWP_VALUE0* AppIdValue,
    _In_ UINT8 Proto,
    _Out_ NP_RULE_MATCH_V6* Match)
{
    UNICODE_STRING appPath;
    ULONG i;
    BOOLEAN matched = FALSE;

    RtlZeroMemory(Match, sizeof(*Match));
    Match->mode = NETPICKER_RULE_MODE_COMPAT;

    if (!NpGetAppPathFromValue(AppIdValue, &appPath)) {
        RtlInitUnicodeString(&appPath, NULL);
    }

    WdfSpinLockAcquire(Ctx->RuleLock);
    for (i = 0; i < Ctx->RuleCount; i++) {
        NP_RULE_ENTRY* r = &Ctx->Rules[i];
        UNICODE_STRING ruleApp;
        UINT32 protoMask = 0;
        if (!r->enabled) continue;
        if (r->protocols != 0) {
            protoMask = r->protocols;
            if (Proto == IPPROTO_TCP && !(protoMask & 0x1)) continue;
            if (Proto == IPPROTO_UDP && !(protoMask & 0x2)) continue;
            if (Proto != IPPROTO_TCP && Proto != IPPROTO_UDP) continue;
        }
        RtlInitUnicodeString(&ruleApp, r->appPath);
        if (!NpMatchRuleApp(&ruleApp, &appPath)) continue;
        RtlCopyMemory(Match->v6Addr, r->v6Addr, 16);
        Match->mode = r->mode;
        Match->cutoff = r->cutoff;
        Match->ifLuid = r->ifLuid;
        matched = TRUE;
        break;
    }
    WdfSpinLockRelease(Ctx->RuleLock);
    return matched;
}

/* Explicit binds are only rewritten in STRICT mode, and never for addresses where
 * changing the source address would be meaningless or dangerous. */
/* ---------- Flow tracking for immediate "cut network" ----------
 *
 * ALE_AUTH_CONNECT only decides about new flows. To also stop flows that are
 * already established when the user blocks an app, remember permitted flows
 * in a compact direct-mapped table (flow handle + hashes of the app path).
 * Pushing a rule with a zero target for a family (what the GUI's "block app"
 * does) then calls FwpsFlowAbort0 for every matching tracked flow. */
#define NP_FLOW_HASH_SEED   1469598103934665603ULL
#define NP_FLOW_HASH_PRIME  1099511628211ULL

static UINT64 NpHashFlowChars(_In_reads_(Count) const WCHAR* Buf, _In_ ULONG Count)
{
    UINT64 h = NP_FLOW_HASH_SEED;
    ULONG i;
    for (i = 0; i < Count; i++) {
        WCHAR c = Buf[i];
        if (c >= L'A' && c <= L'Z') c = (WCHAR)(c + (L'a' - L'A'));
        h ^= (UINT64)(USHORT)c;
        h *= NP_FLOW_HASH_PRIME;
    }
    return h;
}

static BOOLEAN NpFlowAppHashes(
    _In_ const FWP_VALUE0* AppIdValue,
    _In_ UINT32 MaxChars,
    _Out_ UINT64* PathHash,
    _Out_ UINT64* BaseHash,
    _Out_ UINT8* AppIsNtPath)
{
    UNICODE_STRING appPath;
    ULONG chars, baseStart = 0, i;

    if (!NpGetAppPathFromValue(AppIdValue, &appPath)) return FALSE;
    chars = (ULONG)(appPath.Length / sizeof(WCHAR));
    if (chars == 0) return FALSE;
    if (MaxChars != 0 && chars > MaxChars) chars = MaxChars;
    for (i = 0; i < chars; i++) {
        if (appPath.Buffer[i] == L'\\') baseStart = i + 1;
    }
    *PathHash = NpHashFlowChars(appPath.Buffer, chars);
    *BaseHash = NpHashFlowChars(appPath.Buffer + baseStart, chars - baseStart);
    *AppIsNtPath = (appPath.Buffer[0] == L'\\' &&
                    (chars < 2 || appPath.Buffer[1] != L'\\')) ? 1 : 0;
    return TRUE;
}

static VOID NpTrackFlow(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* Meta,
    _In_ const FWP_VALUE0* AppIdValue,
    _In_ UINT8 Family,
    _In_ UINT8 Proto,
    _In_ UINT16 LayerId,
    _In_ UINT32 CalloutId)
{
    NP_TRACKED_FLOW* e;
    UINT64 flowId, pathHash, baseHash, token, mix;
    UINT8 isNtPath = 0;
    ULONG idx;
    NTSTATUS status;

    if (!Meta || !FWPS_IS_METADATA_FIELD_PRESENT(Meta, FWPS_METADATA_FIELD_FLOW_HANDLE)) return;
    flowId = Meta->flowHandle;
    if (flowId == 0) return;
    if (!NpFlowAppHashes(AppIdValue, NETPICKER_MAX_PATH_CHARS, &pathHash, &baseHash, &isNtPath)) return;

    mix = flowId ^ (flowId >> 17) ^ (flowId >> 33);
    idx = (ULONG)(mix & (NETPICKER_MAX_TRACKED_FLOWS - 1));

    WdfSpinLockAcquire(Ctx->RuleLock);
    e = &Ctx->Flows[idx];
    if (e->used && e->flowId == flowId) {
        e->pathHash = pathHash;
        e->baseHash = baseHash;
        e->family = Family;
        e->proto = Proto;
        e->appIsNtPath = isNtPath;
        WdfSpinLockRelease(Ctx->RuleLock);
        return;
    }
    e->used = 0;
    e->flowId = flowId;
    e->pathHash = pathHash;
    e->baseHash = baseHash;
    e->family = Family;
    e->proto = Proto;
    e->appIsNtPath = isNtPath;
    e->generation++;
    if (e->generation == 0) e->generation = 1;
    token = ((UINT64)e->generation << 32) | (UINT64)idx;
    e->used = 1;
    WdfSpinLockRelease(Ctx->RuleLock);

    status = FwpsFlowAssociateContext0(flowId, LayerId, CalloutId, token);
    if (!NT_SUCCESS(status)) {
        WdfSpinLockAcquire(Ctx->RuleLock);
        if (e->used && e->flowId == flowId && e->generation == (UINT32)(token >> 32)) {
            e->used = 0;
        }
        WdfSpinLockRelease(Ctx->RuleLock);
    }
}

typedef struct _NP_BLOCK_MATCH {
    UINT64 pathHash;
    UINT64 baseHash;
    UINT8  hasSlash;
    UINT8  wildcard;
    UINT8  protoMask;
    UINT8  famMask; /* bit0 = IPv4 blocked, bit1 = IPv6 blocked */
} NP_BLOCK_MATCH;

static BOOLEAN NpBlockRuleHashes(
    _In_ const WCHAR* Path,
    _In_ ULONG MaxChars,
    _Out_ UINT64* PathHash,
    _Out_ UINT64* BaseHash,
    _Out_ UINT8* HasSlash,
    _Out_ UINT8* Wildcard)
{
    ULONG chars = 0, baseStart = 0, i;

    while (chars < MaxChars && Path[chars] != 0) chars++;
    if (chars == 0) return FALSE;
    if (chars == 1 && Path[0] == L'*') {
        *PathHash = 0;
        *BaseHash = 0;
        *HasSlash = 0;
        *Wildcard = 1;
        return TRUE;
    }
    *Wildcard = 0;
    *HasSlash = 0;
    for (i = 0; i < chars; i++) {
        if (Path[i] == L'\\') {
            *HasSlash = 1;
            baseStart = i + 1;
        }
    }
    *PathHash = NpHashFlowChars(Path, chars);
    *BaseHash = NpHashFlowChars(Path + baseStart, chars - baseStart);
    return TRUE;
}

/* Abort every tracked flow whose app is blocked (zero target / cutoff) for
 * its address family by the current rule table. Called after SET_RULES has
 * installed the new table, outside RuleLock (flowDeleteFn takes the lock). */
VOID NpAbortBlockedFlows(_In_ PNP_DEVICE_CONTEXT Ctx)
{
    NP_BLOCK_MATCH* matches;
    ULONG matchCount = 0, i, j;

    if (!Ctx) return;
    /* Keep the block-match scratch buffer off the kernel stack: with a large
     * rule budget this array would otherwise be tens of kilobytes. */
    matches = (NP_BLOCK_MATCH*)ExAllocatePool2(
        POOL_FLAG_NON_PAGED,
        sizeof(NP_BLOCK_MATCH) * NETPICKER_MAX_RULES,
        NETPICKER_WFP_POOL_TAG);
    if (!matches) return;

    WdfSpinLockAcquire(Ctx->RuleLock);
    for (i = 0; i < Ctx->RuleCount && matchCount < NETPICKER_MAX_RULES; i++) {
        NP_RULE_ENTRY* r = &Ctx->Rules[i];
        NP_BLOCK_MATCH* b;
        UINT8 famMask = 0;

        if (!r->enabled) continue;
        if (r->v4Addr == 0 || (r->cutoff & NETPICKER_CUTOFF_V4)) famMask |= 0x1;
        if (NpIsZeroV6(r->v6Addr) || (r->cutoff & NETPICKER_CUTOFF_V6)) famMask |= 0x2;
        if (famMask == 0) continue;
        b = &matches[matchCount];
        RtlZeroMemory(b, sizeof(*b));
        if (!NpBlockRuleHashes(r->appPath, NETPICKER_MAX_PATH_CHARS, &b->pathHash, &b->baseHash,
                               &b->hasSlash, &b->wildcard)) {
            continue;
        }
        b->protoMask = (UINT8)(r->protocols ? (r->protocols & 0x3) : 0x3);
        b->famMask = famMask;
        matchCount++;
    }
    if (matchCount == 0) {
        WdfSpinLockRelease(Ctx->RuleLock);
        ExFreePoolWithTag(matches, NETPICKER_WFP_POOL_TAG);
        return;
    }

    for (;;) {
        UINT64 ids[128];
        ULONG idCount = 0;

        for (i = 0; i < NETPICKER_MAX_TRACKED_FLOWS && idCount < 128; i++) {
            NP_TRACKED_FLOW* e = &Ctx->Flows[i];
            if (!e->used) continue;
            for (j = 0; j < matchCount; j++) {
                NP_BLOCK_MATCH* b = &matches[j];
                BOOLEAN match;

                if (!(b->famMask & (e->family == 4 ? 0x1 : 0x2))) continue;
                if (e->proto == IPPROTO_TCP) {
                    if (!(b->protoMask & 0x1)) continue;
                } else if (e->proto == IPPROTO_UDP) {
                    if (!(b->protoMask & 0x2)) continue;
                } else {
                    continue;
                }
                if (b->wildcard) {
                    match = TRUE;
                } else if (b->hasSlash) {
                    match = (e->pathHash == b->pathHash) ||
                            (e->appIsNtPath && e->baseHash == b->baseHash);
                } else {
                    match = (e->baseHash == b->baseHash);
                }
                if (match) {
                    ids[idCount++] = e->flowId;
                    e->used = 0;
                    break;
                }
            }
        }
        WdfSpinLockRelease(Ctx->RuleLock);
        for (i = 0; i < idCount; i++) {
            (VOID)FwpsFlowAbort0(ids[i]);
        }
        if (idCount == 0) break;
        WdfSpinLockAcquire(Ctx->RuleLock);
    }
    ExFreePoolWithTag(matches, NETPICKER_WFP_POOL_TAG);
}

static BOOLEAN NpIsRewritableExplicitV4(_In_ UINT32 AddrNbo)
{
    ULONG a = RtlUlongByteSwap(AddrNbo); /* host byte order */

    if ((a & 0xFF000000UL) == 0x7F000000UL) return FALSE; /* 127.0.0.0/8 loopback */
    if ((a & 0xF0000000UL) == 0xE0000000UL) return FALSE; /* 224.0.0.0/4 multicast */
    if (a == 0xFFFFFFFFUL) return FALSE;                  /* limited broadcast */
    if ((a & 0xFFFF0000UL) == 0xA9FE0000UL) return FALSE; /* 169.254.0.0/16 link-local */
    return TRUE;
}

/* Fail closed: a bound application must never silently egress through another
 * NIC. When the target NIC is unavailable (cutoff) or the rule has no address
 * for this family, the flow is blocked at ALE_AUTH_CONNECT (the redirect layers
 * cannot block, so they simply skip the rewrite). */
static VOID NpBlockFlow(_In_ PNP_DEVICE_CONTEXT Ctx, _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    ClassifyOut->actionType = FWP_ACTION_BLOCK;
    ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
    InterlockedIncrement64(&Ctx->PacketsBlocked);
}

static VOID NpTryRewriteBindV4(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    FWPS_BIND_REQUEST0* bindRequest;
    FWPS_BIND_REQUEST0* writable = NULL;
    SOCKADDR_IN* sa;
    NTSTATUS status;
    UINT64 classifyHandle = 0;
    NP_RULE_MATCH match;
    UINT8 proto;

    if (!LayerData || !ClassifyContext || !Filter || !ClassifyOut) {
        return;
    }
    if (!(ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        return;
    }

    proto = InFixedValues->incomingValue[FWPS_FIELD_ALE_BIND_REDIRECT_V4_IP_PROTOCOL].value.uint8;
    if (!NpMatchAnyRuleV4(Ctx,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_BIND_REDIRECT_V4_ALE_APP_ID].value,
            proto, &match)) {
        return;
    }
    /* TCP source selection is handled by ALE_CONNECT_REDIRECT_V4. Rewriting a
     * TCP bind here would also rewrite the implicit bind of loopback flows
     * (libcurl's resolver socketpair, local IPC) and break them before the
     * connect layer runs. Only UDP binds are rewritten. */
    if (proto == IPPROTO_TCP) {
        return;
    }

    bindRequest = (FWPS_BIND_REQUEST0*)LayerData;
    sa = (SOCKADDR_IN*)&bindRequest->localAddressAndPort;
    if (sa->sin_family != AF_INET) {
        return;
    }
    /* Loopback binds are local-only and must never be touched. */
    if (NpIsLoopbackV4(sa->sin_addr.S_un.S_addr)) {
        return;
    }
    /* Fail closed: no IPv4 target or the target NIC is down -> leave the bind
     * untouched. Redirect layers cannot block a flow; the ALE_AUTH_CONNECT
     * callout blocks it before any packet is sent. */
    if ((match.cutoff & NETPICKER_CUTOFF_V4) || match.v4Addr == 0) {
        return;
    }
    if (sa->sin_addr.S_un.S_addr != 0) {
        /* Explicit bind: only STRICT rules may move it. */
        if (match.mode != NETPICKER_RULE_MODE_STRICT) return;
        if (!NpIsRewritableExplicitV4(sa->sin_addr.S_un.S_addr)) return;
        if (sa->sin_addr.S_un.S_addr == match.v4Addr) return;
    }

    status = FwpsAcquireClassifyHandle0((void*)ClassifyContext, 0, &classifyHandle);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: AcquireClassifyHandle failed 0x%x\n", status));
        return;
    }

    status = FwpsAcquireWritableLayerDataPointer0(
        classifyHandle,
        Filter->filterId,
        0,
        (PVOID*)&writable,
        ClassifyOut);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: AcquireWritableLayerDataPointer0 failed 0x%x\n", status));
        FwpsReleaseClassifyHandle0(classifyHandle);
        return;
    }

    sa = (SOCKADDR_IN*)&writable->localAddressAndPort;
    if (sa->sin_family == AF_INET &&
        (sa->sin_addr.S_un.S_addr == 0 ||
         (match.mode == NETPICKER_RULE_MODE_STRICT &&
          NpIsRewritableExplicitV4(sa->sin_addr.S_un.S_addr)))) {
        sa->sin_addr.S_un.S_addr = match.v4Addr;
        InterlockedIncrement64(&Ctx->PacketsRewritten);
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL,
            "NetPickerWfp: bind rewritten, addr=0x%08x port=%u mode=%u\n",
            match.v4Addr, RtlUshortByteSwap(sa->sin_port), match.mode));
    }

    FwpsApplyModifiedLayerData0(classifyHandle, writable, FWPS_CLASSIFY_FLAG_REAUTHORIZE_IF_MODIFIED_BY_OTHERS);
    FwpsReleaseClassifyHandle0(classifyHandle);
}

/* PoC-3: rewrite the source address of an outbound TCP connection before the
 * transport picks a route. Lets apps that never bind (browsers, IM clients)
 * egress through the NIC that owns the target address. The remote endpoint is
 * untouched, so no proxy/redirect-records are needed. */
static VOID NpTryRewriteConnectV4(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    FWPS_CONNECT_REQUEST0* request;
    FWPS_CONNECT_REQUEST0* writable = NULL;
    SOCKADDR_IN* sa;
    NTSTATUS status;
    UINT64 classifyHandle = 0;
    NP_RULE_MATCH match;
    UINT8 proto;

    if (!LayerData || !ClassifyContext || !Filter || !ClassifyOut) {
        return;
    }
    if (!(ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        return;
    }

    proto = InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V4_IP_PROTOCOL].value.uint8;
    /* Only TCP: for UDP, source selection is driven by the bind layer (rewriting a
     * UDP flow's local address conflicts with an explicit bind and is ineffective). */
    if (proto != IPPROTO_TCP) {
        return;
    }
    if (!NpMatchAnyRuleV4(Ctx,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V4_ALE_APP_ID].value,
            proto, &match)) {
        return;
    }

    request = (FWPS_CONNECT_REQUEST0*)LayerData;
    sa = (SOCKADDR_IN*)&request->localAddressAndPort;
    if (sa->sin_family != AF_INET) {
        return;
    }
    /* Never rewrite loopback flows. libcurl's threaded resolver builds a
     * 127.0.0.1 TCP socketpair for wakeups; changing the source address makes
     * that socketpair fail and surfaces as "getaddrinfo() thread failed to
     * start". Loopback traffic has no NIC choice to make anyway. Check both the
     * local and the remote address supplied by WFP; FWPS_CONNECT_REQUEST0's
     * remoteAddressAndPort is not populated at this layer. */
    if (NpIsLoopbackV4(InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V4_IP_LOCAL_ADDRESS].value.uint32) ||
        NpIsLoopbackV4(InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V4_IP_REMOTE_ADDRESS].value.uint32)) {
        return;
    }

    /* Fail closed first: no IPv4 target or the target NIC is down -> do not
     * rewrite. This must run before the "already on target" shortcut below;
     * the ALE_AUTH_CONNECT callout performs the actual block (redirect layers
     * cannot block). */
    if ((match.cutoff & NETPICKER_CUTOFF_V4) || match.v4Addr == 0) {
        return;
    }

    if (sa->sin_addr.S_un.S_addr == match.v4Addr) {
        return;
    }

    status = FwpsAcquireClassifyHandle0((void*)ClassifyContext, 0, &classifyHandle);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: connect AcquireClassifyHandle failed 0x%x\n", status));
        return;
    }

    status = FwpsAcquireWritableLayerDataPointer0(
        classifyHandle,
        Filter->filterId,
        0,
        (PVOID*)&writable,
        ClassifyOut);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: connect AcquireWritableLayerDataPointer0 failed 0x%x\n", status));
        FwpsReleaseClassifyHandle0(classifyHandle);
        return;
    }

    sa = (SOCKADDR_IN*)&writable->localAddressAndPort;
    if (sa->sin_family == AF_INET && sa->sin_addr.S_un.S_addr != match.v4Addr) {
        /* Keep the locally chosen port; only the source address changes. */
        sa->sin_addr.S_un.S_addr = match.v4Addr;
        InterlockedIncrement64(&Ctx->PacketsRewritten);
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL,
            "NetPickerWfp: connect source rewritten, addr=0x%08x port=%u\n",
            match.v4Addr, RtlUshortByteSwap(sa->sin_port)));
    }

    FwpsApplyModifiedLayerData0(classifyHandle, writable, FWPS_CLASSIFY_FLAG_REAUTHORIZE_IF_MODIFIED_BY_OTHERS);
    FwpsReleaseClassifyHandle0(classifyHandle);
}

/* IPv6 equivalents. Only rewritten addresses that are meaningful: skip :: (any),
 * ::1 (loopback), ff00::/8 (multicast), fe80::/10 (link-local, needs scope). */
static BOOLEAN NpIsRewritableExplicitV6(_In_ const UINT8* Addr)
{
    static const UINT8 loopback[16] = {0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,1};
    if (RtlEqualMemory(Addr, loopback, 16)) return FALSE;
    if (Addr[0] == 0xFF) return FALSE;                        /* ff00::/8 multicast */
    if (Addr[0] == 0xFE && (Addr[1] & 0xC0) == 0x80) return FALSE; /* fe80::/10 link-local */
    return TRUE;
}

static VOID NpTryRewriteBindV6(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    FWPS_BIND_REQUEST0* bindRequest;
    FWPS_BIND_REQUEST0* writable = NULL;
    SOCKADDR_IN6* sa;
    NTSTATUS status;
    UINT64 classifyHandle = 0;
    NP_RULE_MATCH_V6 match;
    UINT8 proto;

    if (!LayerData || !ClassifyContext || !Filter || !ClassifyOut) {
        return;
    }
    if (!(ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        return;
    }

    proto = InFixedValues->incomingValue[FWPS_FIELD_ALE_BIND_REDIRECT_V6_IP_PROTOCOL].value.uint8;
    if (!NpMatchAnyRuleV6(Ctx,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_BIND_REDIRECT_V6_ALE_APP_ID].value,
            proto, &match)) {
        return;
    }
    /* See NpTryRewriteBindV4: TCP binds (including implicit loopback binds) are
     * left alone; ALE_CONNECT_REDIRECT_V6 owns TCP source selection. */
    if (proto == IPPROTO_TCP) {
        return;
    }

    bindRequest = (FWPS_BIND_REQUEST0*)LayerData;
    sa = (SOCKADDR_IN6*)&bindRequest->localAddressAndPort;
    if (sa->sin6_family != AF_INET6) {
        return;
    }
    if (NpIsLoopbackV6Bytes(sa->sin6_addr.u.Byte)) {
        return;
    }
    /* Fail closed: no IPv6 target or the target NIC is down -> leave the bind
     * untouched; ALE_AUTH_CONNECT_V6 blocks the flow. */
    if ((match.cutoff & NETPICKER_CUTOFF_V6) || NpIsZeroV6(match.v6Addr)) {
        return;
    }
    if (!NpIsZeroV6(sa->sin6_addr.u.Byte)) {
        if (match.mode != NETPICKER_RULE_MODE_STRICT) return;
        if (!NpIsRewritableExplicitV6(sa->sin6_addr.u.Byte)) return;
        if (RtlEqualMemory(sa->sin6_addr.u.Byte, match.v6Addr, 16)) return;
    }

    status = FwpsAcquireClassifyHandle0((void*)ClassifyContext, 0, &classifyHandle);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: v6 bind AcquireClassifyHandle failed 0x%x\n", status));
        return;
    }

    status = FwpsAcquireWritableLayerDataPointer0(
        classifyHandle, Filter->filterId, 0, (PVOID*)&writable, ClassifyOut);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: v6 bind AcquireWritableLayerDataPointer0 failed 0x%x\n", status));
        FwpsReleaseClassifyHandle0(classifyHandle);
        return;
    }

    sa = (SOCKADDR_IN6*)&writable->localAddressAndPort;
    if (sa->sin6_family == AF_INET6 &&
        (NpIsZeroV6(sa->sin6_addr.u.Byte) ||
         (match.mode == NETPICKER_RULE_MODE_STRICT &&
          NpIsRewritableExplicitV6(sa->sin6_addr.u.Byte)))) {
        RtlCopyMemory(sa->sin6_addr.u.Byte, match.v6Addr, 16);
        sa->sin6_scope_id = 0;
        InterlockedIncrement64(&Ctx->PacketsRewritten);
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL,
            "NetPickerWfp: v6 bind rewritten, port=%u mode=%u\n",
            RtlUshortByteSwap(sa->sin6_port), match.mode));
    }

    FwpsApplyModifiedLayerData0(classifyHandle, writable, FWPS_CLASSIFY_FLAG_REAUTHORIZE_IF_MODIFIED_BY_OTHERS);
    FwpsReleaseClassifyHandle0(classifyHandle);
}

static VOID NpTryRewriteConnectV6(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    FWPS_CONNECT_REQUEST0* request;
    FWPS_CONNECT_REQUEST0* writable = NULL;
    SOCKADDR_IN6* sa;
    NTSTATUS status;
    UINT64 classifyHandle = 0;
    NP_RULE_MATCH_V6 match;
    UINT8 proto;

    if (!LayerData || !ClassifyContext || !Filter || !ClassifyOut) {
        return;
    }
    if (!(ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        return;
    }

    proto = InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V6_IP_PROTOCOL].value.uint8;
    if (proto != IPPROTO_TCP) {
        return;
    }
    if (!NpMatchAnyRuleV6(Ctx,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V6_ALE_APP_ID].value,
            proto, &match)) {
        return;
    }

    request = (FWPS_CONNECT_REQUEST0*)LayerData;
    sa = (SOCKADDR_IN6*)&request->localAddressAndPort;
    if (sa->sin6_family != AF_INET6) {
        return;
    }
    /* Skip loopback (::1 and v4-mapped 127.0.0.0/8): rewriting the source of a
     * local flow breaks in-process socketpairs (libcurl resolver) and cannot
     * select a NIC. See NpTryRewriteConnectV4. */
    if (NpIsLoopbackV6Bytes(InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V6_IP_LOCAL_ADDRESS].value.byteArray16->byteArray16) ||
        NpIsLoopbackV6Bytes(InFixedValues->incomingValue[FWPS_FIELD_ALE_CONNECT_REDIRECT_V6_IP_REMOTE_ADDRESS].value.byteArray16->byteArray16)) {
        return;
    }

    /* Fail closed first: no IPv6 target (e.g. an IPv4-only rule) or the target
     * NIC is down -> do not rewrite. This must run before the "already on
     * target" shortcut below; ALE_AUTH_CONNECT_V6 performs the actual block
     * (this is what stops e.g. TIM from reconnecting over IPv6 while its NIC
     * is gone). */
    if ((match.cutoff & NETPICKER_CUTOFF_V6) || NpIsZeroV6(match.v6Addr)) {
        return;
    }

    if (RtlEqualMemory(sa->sin6_addr.u.Byte, match.v6Addr, 16)) {
        return;
    }

    status = FwpsAcquireClassifyHandle0((void*)ClassifyContext, 0, &classifyHandle);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: v6 connect AcquireClassifyHandle failed 0x%x\n", status));
        return;
    }

    status = FwpsAcquireWritableLayerDataPointer0(
        classifyHandle, Filter->filterId, 0, (PVOID*)&writable, ClassifyOut);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL,
            "NetPickerWfp: v6 connect AcquireWritableLayerDataPointer0 failed 0x%x\n", status));
        FwpsReleaseClassifyHandle0(classifyHandle);
        return;
    }

    sa = (SOCKADDR_IN6*)&writable->localAddressAndPort;
    if (sa->sin6_family == AF_INET6 && !RtlEqualMemory(sa->sin6_addr.u.Byte, match.v6Addr, 16)) {
        RtlCopyMemory(sa->sin6_addr.u.Byte, match.v6Addr, 16);
        sa->sin6_scope_id = 0;
        InterlockedIncrement64(&Ctx->PacketsRewritten);
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL,
            "NetPickerWfp: v6 connect source rewritten, port=%u\n",
            RtlUshortByteSwap(sa->sin6_port)));
    }

    FwpsApplyModifiedLayerData0(classifyHandle, writable, FWPS_CLASSIFY_FLAG_REAUTHORIZE_IF_MODIFIED_BY_OTHERS);
    FwpsReleaseClassifyHandle0(classifyHandle);
}

static VOID NTAPI NpClassifyV4(    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(FlowContext);

    if (ctx) {
        InterlockedIncrement64(&ctx->BindRedirectV4Hits);
        NpTryRewriteBindV4(ctx, InFixedValues, LayerData, ClassifyContext, Filter, ClassifyOut);
    }

    /* Respect a fail-closed (block) decision from the rewrite helpers. */
    if (ClassifyOut && ClassifyOut->actionType != FWP_ACTION_BLOCK &&
        (ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        ClassifyOut->actionType = FWP_ACTION_PERMIT;
        if (Filter && (Filter->flags & FWPS_FILTER_FLAG_CLEAR_ACTION_RIGHT)) {
            ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
        }
    }
}

static VOID NTAPI NpClassifyConnectV4(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(FlowContext);

    if (ctx) {
        InterlockedIncrement64(&ctx->AuthConnectV4Hits);
        NpTryRewriteConnectV4(ctx, InFixedValues, LayerData, ClassifyContext, Filter, ClassifyOut);
    }

    if (ClassifyOut && ClassifyOut->actionType != FWP_ACTION_BLOCK &&
        (ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        ClassifyOut->actionType = FWP_ACTION_PERMIT;
        if (Filter && (Filter->flags & FWPS_FILTER_FLAG_CLEAR_ACTION_RIGHT)) {
            ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
        }
    }
}

static VOID NTAPI NpClassifyV6(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(FlowContext);

    if (ctx) {
        InterlockedIncrement64(&ctx->BindRedirectV6Hits);
        NpTryRewriteBindV6(ctx, InFixedValues, LayerData, ClassifyContext, Filter, ClassifyOut);
    }

    if (ClassifyOut && ClassifyOut->actionType != FWP_ACTION_BLOCK &&
        (ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        ClassifyOut->actionType = FWP_ACTION_PERMIT;
        if (Filter && (Filter->flags & FWPS_FILTER_FLAG_CLEAR_ACTION_RIGHT)) {
            ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
        }
    }
}

static VOID NTAPI NpClassifyConnectV6(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(FlowContext);

    if (ctx) {
        InterlockedIncrement64(&ctx->AuthConnectV6Hits);
        NpTryRewriteConnectV6(ctx, InFixedValues, LayerData, ClassifyContext, Filter, ClassifyOut);
    }

    if (ClassifyOut && ClassifyOut->actionType != FWP_ACTION_BLOCK &&
        (ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) {
        ClassifyOut->actionType = FWP_ACTION_PERMIT;
        if (Filter && (Filter->flags & FWPS_FILTER_FLAG_CLEAR_ACTION_RIGHT)) {
            ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
        }
    }
}

/* Fail-closed enforcement at ALE_AUTH_CONNECT.
 *
 * ALE_BIND_REDIRECT / ALE_CONNECT_REDIRECT only modify flow properties; WFP
 * ignores a block returned from those layers. Blocking a flow therefore needs a
 * callout at ALE_AUTH_CONNECT_V4/V6, which is classified for TCP connect() and
 * for the first packet of every UDP flow.
 *
 * A bound app is blocked when its rule is in cutoff mode (target NIC down) or
 * when the rule has no target address for this address family (an IPv4-only
 * rule must not let the app leak over IPv6). Everything else is left to the
 * next filter (FWP_ACTION_CONTINUE) so Windows Firewall etc. keep working.
 */
static VOID NTAPI NpClassifyAuthConnectV4(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    NP_RULE_MATCH match;
    UINT8 proto;
    UINT32 localAddr, remoteAddr;

    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(LayerData);
    UNREFERENCED_PARAMETER(ClassifyContext);
    UNREFERENCED_PARAMETER(Filter);
    UNREFERENCED_PARAMETER(FlowContext);

    if (!ctx || !InFixedValues || !ClassifyOut) {
        return;
    }
    proto = InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V4_IP_PROTOCOL].value.uint8;
    localAddr = InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V4_IP_LOCAL_ADDRESS].value.uint32;
    remoteAddr = InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V4_IP_REMOTE_ADDRESS].value.uint32;
    if (NpIsLoopbackV4(localAddr) || NpIsLoopbackV4(remoteAddr)) {
        return; /* local IPC is never blocked */
    }
    if (!NpMatchAnyRuleV4(ctx,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V4_ALE_APP_ID].value,
            proto, &match)) {
        NpTrackFlow(ctx, InMetaValues,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V4_ALE_APP_ID].value,
            4, proto, FWPS_LAYER_ALE_AUTH_CONNECT_V4, ctx->CalloutIdAuthV4);
        return;
    }
    if (ClassifyOut->actionType == FWP_ACTION_BLOCK) {
        return; /* already blocked */
    }
    if ((match.cutoff & NETPICKER_CUTOFF_V4) || match.v4Addr == 0) {
        NpBlockFlow(ctx, ClassifyOut);
        return;
    }
    /* Fail closed when the flow's local address is not the rule's target:
     * an explicit UDP bind to another NIC that the redirect layers did not
     * rewrite (compat mode) or that was bound while the target was cut off
     * must never fall back to the default NIC. */
    if (localAddr != match.v4Addr && localAddr != RtlUlongByteSwap(match.v4Addr)) {
        NpBlockFlow(ctx, ClassifyOut);
        return;
    }
    NpTrackFlow(ctx, InMetaValues,
        &InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V4_ALE_APP_ID].value,
        4, proto, FWPS_LAYER_ALE_AUTH_CONNECT_V4, ctx->CalloutIdAuthV4);
}

static VOID NTAPI NpClassifyAuthConnectV6(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    NP_RULE_MATCH_V6 match;
    UINT8 proto;

    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(LayerData);
    UNREFERENCED_PARAMETER(ClassifyContext);
    UNREFERENCED_PARAMETER(Filter);
    UNREFERENCED_PARAMETER(FlowContext);

    if (!ctx || !InFixedValues || !ClassifyOut) {
        return;
    }
    proto = InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_IP_PROTOCOL].value.uint8;
    if (NpIsLoopbackV6Bytes(InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_IP_LOCAL_ADDRESS].value.byteArray16->byteArray16) ||
        NpIsLoopbackV6Bytes(InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_IP_REMOTE_ADDRESS].value.byteArray16->byteArray16)) {
        return; /* local IPC is never blocked */
    }
    if (!NpMatchAnyRuleV6(ctx,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_ALE_APP_ID].value,
            proto, &match)) {
        NpTrackFlow(ctx, InMetaValues,
            &InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_ALE_APP_ID].value,
            6, proto, FWPS_LAYER_ALE_AUTH_CONNECT_V6, ctx->CalloutIdAuthV6);
        return;
    }
    if (ClassifyOut->actionType == FWP_ACTION_BLOCK) {
        return; /* already blocked */
    }
    if ((match.cutoff & NETPICKER_CUTOFF_V6) || NpIsZeroV6(match.v6Addr)) {
        NpBlockFlow(ctx, ClassifyOut);
        return;
    }
    if (!RtlEqualMemory(
            InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_IP_LOCAL_ADDRESS].value.byteArray16->byteArray16,
            match.v6Addr, 16)) {
        NpBlockFlow(ctx, ClassifyOut);
        return;
    }
    NpTrackFlow(ctx, InMetaValues,
        &InFixedValues->incomingValue[FWPS_FIELD_ALE_AUTH_CONNECT_V6_ALE_APP_ID].value,
        6, proto, FWPS_LAYER_ALE_AUTH_CONNECT_V6, ctx->CalloutIdAuthV6);
}

/* Zero-window leak guard for flows that already exist when the target NIC
 * drops or its IP changes.
 *
 * ALE_AUTH_CONNECT only runs when a flow is created. UDP sockets and
 * established TCP connections survive a NIC media-disconnect / disable; the
 * stack then re-routes their packets through the default NIC while keeping
 * the stale source address. These outbound IP-packet callouts see every
 * packet after routing: if the packet's source address is a rule's target
 * address and either (a) that family is cut off (target address unavailable)
 * or (b) the egress interface is not the rule's target interface (ifLuid),
 * the packet is dropped. This closes the leak immediately, even before the
 * user-mode watchdog has pushed an updated cutoff state. */
static BOOLEAN NpOutboundV4Blocked(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ UINT32 LocalAddrHost,
    _In_ UINT64 LocalIfLuid)
{
    ULONG i;
    BOOLEAN block = FALSE;

    WdfSpinLockAcquire(Ctx->RuleLock);
    for (i = 0; i < Ctx->RuleCount && !block; i++) {
        NP_RULE_ENTRY* r = &Ctx->Rules[i];
        if (!r->enabled || r->v4Addr == 0) continue;
        /* WFP fixed-value IPv4 addresses are host byte order; rule.v4Addr is
         * stored in network byte order. Accept the raw form too so a layer
         * that exposes network order cannot bypass the guard. */
        if (LocalAddrHost != RtlUlongByteSwap(r->v4Addr) && LocalAddrHost != r->v4Addr) continue;
        if (r->cutoff & NETPICKER_CUTOFF_V4) {
            block = TRUE;
        } else if (r->ifLuid != 0 && LocalIfLuid != r->ifLuid) {
            block = TRUE;
        }
    }
    /* Old target addresses of rules whose IP changed: existing sockets bound
     * to the previous IP are blocked if they egress any other interface. */
    for (i = 0; i < NETPICKER_MAX_STALE_TARGETS && !block; i++) {
        NP_STALE_V4* s = &Ctx->StaleV4[i];
        if (!s->valid || s->v4Addr == 0) continue;
        if (LocalAddrHost != RtlUlongByteSwap(s->v4Addr) && LocalAddrHost != s->v4Addr) continue;
        if (s->ifLuid == 0 || LocalIfLuid != s->ifLuid) {
            block = TRUE;
        }
    }
    WdfSpinLockRelease(Ctx->RuleLock);
    return block;
}

static BOOLEAN NpOutboundV6Blocked(
    _In_ PNP_DEVICE_CONTEXT Ctx,
    _In_ const UINT8* LocalAddr,
    _In_ UINT64 LocalIfLuid)
{
    ULONG i;
    BOOLEAN block = FALSE;

    WdfSpinLockAcquire(Ctx->RuleLock);
    for (i = 0; i < Ctx->RuleCount && !block; i++) {
        NP_RULE_ENTRY* r = &Ctx->Rules[i];
        if (!r->enabled || NpIsZeroV6(r->v6Addr)) continue;
        if (!RtlEqualMemory(LocalAddr, r->v6Addr, 16)) continue;
        if (r->cutoff & NETPICKER_CUTOFF_V6) {
            block = TRUE;
        } else if (r->ifLuid != 0 && LocalIfLuid != r->ifLuid) {
            block = TRUE;
        }
    }
    for (i = 0; i < NETPICKER_MAX_STALE_TARGETS && !block; i++) {
        NP_STALE_V6* s = &Ctx->StaleV6[i];
        if (!s->valid) continue;
        if (!RtlEqualMemory(LocalAddr, s->v6Addr, 16)) continue;
        if (s->ifLuid == 0 || LocalIfLuid != s->ifLuid) {
            block = TRUE;
        }
    }
    WdfSpinLockRelease(Ctx->RuleLock);
    return block;
}

static VOID NTAPI NpClassifyOutboundV4(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    UINT32 localAddr, remoteAddr;
    UINT64 luid = 0;

    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(LayerData);
    UNREFERENCED_PARAMETER(ClassifyContext);
    UNREFERENCED_PARAMETER(FlowContext);

    if (!ctx || !InFixedValues || !ClassifyOut) return;
    if (!(ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) return;
    if (ClassifyOut->actionType == FWP_ACTION_BLOCK) return;

    localAddr = InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V4_IP_LOCAL_ADDRESS].value.uint32;
    remoteAddr = InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V4_IP_REMOTE_ADDRESS].value.uint32;
    /* Never interfere with loopback or local self-connect. */
    if (NpIsLoopbackV4(localAddr) || NpIsLoopbackV4(remoteAddr) || localAddr == remoteAddr) goto permit;
    if (InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V4_IP_LOCAL_INTERFACE].value.uint64) {
        luid = *InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V4_IP_LOCAL_INTERFACE].value.uint64;
    }
    if (NpOutboundV4Blocked(ctx, localAddr, luid)) {
        NpBlockFlow(ctx, ClassifyOut);
        return;
    }

permit:
    ClassifyOut->actionType = FWP_ACTION_PERMIT;
    if (Filter && (Filter->flags & FWPS_FILTER_FLAG_CLEAR_ACTION_RIGHT)) {
        ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
    }
}

static VOID NTAPI NpClassifyOutboundV6(
    _In_ const FWPS_INCOMING_VALUES0* InFixedValues,
    _In_ const FWPS_INCOMING_METADATA_VALUES0* InMetaValues,
    _Inout_opt_ void* LayerData,
    _In_opt_ const void* ClassifyContext,
    _In_ const FWPS_FILTER3* Filter,
    _In_ UINT64 FlowContext,
    _Inout_ FWPS_CLASSIFY_OUT0* ClassifyOut)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    const UINT8* localAddr;
    const UINT8* remoteAddr;
    UINT64 luid = 0;

    UNREFERENCED_PARAMETER(InMetaValues);
    UNREFERENCED_PARAMETER(LayerData);
    UNREFERENCED_PARAMETER(ClassifyContext);
    UNREFERENCED_PARAMETER(FlowContext);

    if (!ctx || !InFixedValues || !ClassifyOut) return;
    if (!(ClassifyOut->rights & FWPS_RIGHT_ACTION_WRITE)) return;
    if (ClassifyOut->actionType == FWP_ACTION_BLOCK) return;

    localAddr = InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V6_IP_LOCAL_ADDRESS].value.byteArray16->byteArray16;
    remoteAddr = InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V6_IP_REMOTE_ADDRESS].value.byteArray16->byteArray16;
    if (NpIsLoopbackV6Bytes(localAddr) || NpIsLoopbackV6Bytes(remoteAddr) ||
        RtlEqualMemory(localAddr, remoteAddr, 16)) goto permit;
    if (InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V6_IP_LOCAL_INTERFACE].value.uint64) {
        luid = *InFixedValues->incomingValue[FWPS_FIELD_OUTBOUND_IPPACKET_V6_IP_LOCAL_INTERFACE].value.uint64;
    }
    if (NpOutboundV6Blocked(ctx, localAddr, luid)) {
        NpBlockFlow(ctx, ClassifyOut);
        return;
    }

permit:
    ClassifyOut->actionType = FWP_ACTION_PERMIT;
    if (Filter && (Filter->flags & FWPS_FILTER_FLAG_CLEAR_ACTION_RIGHT)) {
        ClassifyOut->rights &= ~FWPS_RIGHT_ACTION_WRITE;
    }
}

static NTSTATUS NTAPI NpNotify(
    _In_ FWPS_CALLOUT_NOTIFY_TYPE NotifyType,
    _In_ const GUID* FilterKey,
    _Inout_ FWPS_FILTER3* Filter)
{
    UNREFERENCED_PARAMETER(NotifyType);
    UNREFERENCED_PARAMETER(FilterKey);
    UNREFERENCED_PARAMETER(Filter);
    return STATUS_SUCCESS;
}

static VOID NTAPI NpFlowDelete(_In_ UINT16 LayerId, _In_ UINT32 CalloutId, _In_ UINT64 FlowContext)
{
    PNP_DEVICE_CONTEXT ctx = g_Ctx;
    UINT32 idx, gen;
    NP_TRACKED_FLOW* e;

    UNREFERENCED_PARAMETER(LayerId);
    UNREFERENCED_PARAMETER(CalloutId);
    if (!ctx || FlowContext == 0) return;
    idx = (UINT32)(FlowContext & 0xFFFFFFFFULL);
    gen = (UINT32)(FlowContext >> 32);
    if (idx >= NETPICKER_MAX_TRACKED_FLOWS || gen == 0) return;

    WdfSpinLockAcquire(ctx->RuleLock);
    e = &ctx->Flows[idx];
    if (e->used && e->generation == gen) {
        e->used = 0;
        e->flowId = 0;
    }
    WdfSpinLockRelease(ctx->RuleLock);
}

static NTSTATUS NpRegisterCallout(
    _In_ PDEVICE_OBJECT DeviceObject,
    _In_ const GUID* CalloutKey,
    _In_ const GUID* ApplicableLayer,
    _In_ FWPS_CALLOUT_CLASSIFY_FN3 ClassifyFn,
    _Out_ UINT32* CalloutId)
{
    FWPS_CALLOUT3 callout = {0};
    NTSTATUS status;

    UNREFERENCED_PARAMETER(ApplicableLayer);

    callout.calloutKey = *CalloutKey;
    callout.flags = 0;
    callout.classifyFn = ClassifyFn;
    callout.notifyFn = NpNotify;
    callout.flowDeleteFn = NpFlowDelete;

    status = FwpsCalloutRegister3(DeviceObject, &callout, CalloutId);
    if (!NT_SUCCESS(status)) {
        KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "NetPickerWfp: FwpsCalloutRegister3 failed 0x%x\n", status));
        return status;
    }

    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: callout registered id=%u\n", *CalloutId));
    return STATUS_SUCCESS;
}

NTSTATUS NpWfpRegister(_In_ PNP_DEVICE_CONTEXT Ctx, _In_ PDEVICE_OBJECT DeviceObject)
{
    NTSTATUS status;

    g_Ctx = Ctx;

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_BIND_REDIRECT_V4, &FWPM_LAYER_ALE_BIND_REDIRECT_V4, NpClassifyV4, &Ctx->CalloutIdV4);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_BIND_REDIRECT_V6, &FWPM_LAYER_ALE_BIND_REDIRECT_V6, NpClassifyV6, &Ctx->CalloutIdV6);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_CONNECT_REDIRECT_V4, &FWPM_LAYER_ALE_CONNECT_REDIRECT_V4, NpClassifyConnectV4, &Ctx->CalloutIdConnectV4);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_CONNECT_REDIRECT_V6, &FWPM_LAYER_ALE_CONNECT_REDIRECT_V6, NpClassifyConnectV6, &Ctx->CalloutIdConnectV6);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_AUTH_CONNECT_V4, &FWPM_LAYER_ALE_AUTH_CONNECT_V4, NpClassifyAuthConnectV4, &Ctx->CalloutIdAuthV4);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_AUTH_CONNECT_V6, &FWPM_LAYER_ALE_AUTH_CONNECT_V6, NpClassifyAuthConnectV6, &Ctx->CalloutIdAuthV6);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_OUTBOUND_GUARD_V4, &FWPM_LAYER_OUTBOUND_IPPACKET_V4, NpClassifyOutboundV4, &Ctx->CalloutIdOutGuardV4);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    status = NpRegisterCallout(DeviceObject, (GUID*)&NETPICKER_CALLOUT_OUTBOUND_GUARD_V6, &FWPM_LAYER_OUTBOUND_IPPACKET_V6, NpClassifyOutboundV6, &Ctx->CalloutIdOutGuardV6);
    if (!NT_SUCCESS(status)) {
        goto fail;
    }

    InterlockedExchange(&Ctx->BfeReady, 1);
    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: kernel callouts registered (user-mode must add filters)\n"));
    return STATUS_SUCCESS;

fail:
    if (Ctx->CalloutIdV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdV4); Ctx->CalloutIdV4 = 0; }
    if (Ctx->CalloutIdV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdV6); Ctx->CalloutIdV6 = 0; }
    if (Ctx->CalloutIdConnectV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdConnectV4); Ctx->CalloutIdConnectV4 = 0; }
    if (Ctx->CalloutIdConnectV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdConnectV6); Ctx->CalloutIdConnectV6 = 0; }
    if (Ctx->CalloutIdAuthV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdAuthV4); Ctx->CalloutIdAuthV4 = 0; }
    if (Ctx->CalloutIdAuthV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdAuthV6); Ctx->CalloutIdAuthV6 = 0; }
    if (Ctx->CalloutIdOutGuardV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdOutGuardV4); Ctx->CalloutIdOutGuardV4 = 0; }
    if (Ctx->CalloutIdOutGuardV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdOutGuardV6); Ctx->CalloutIdOutGuardV6 = 0; }
    g_Ctx = NULL;
    InterlockedExchange(&Ctx->BfeReady, 0);
    return status;
}

VOID NpWfpUnregister(_In_ PNP_DEVICE_CONTEXT Ctx)
{
    if (!Ctx) return;

    if (Ctx->CalloutIdV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdV4); Ctx->CalloutIdV4 = 0; }
    if (Ctx->CalloutIdV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdV6); Ctx->CalloutIdV6 = 0; }
    if (Ctx->CalloutIdConnectV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdConnectV4); Ctx->CalloutIdConnectV4 = 0; }
    if (Ctx->CalloutIdConnectV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdConnectV6); Ctx->CalloutIdConnectV6 = 0; }
    if (Ctx->CalloutIdAuthV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdAuthV4); Ctx->CalloutIdAuthV4 = 0; }
    if (Ctx->CalloutIdAuthV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdAuthV6); Ctx->CalloutIdAuthV6 = 0; }
    if (Ctx->CalloutIdOutGuardV4) { FwpsCalloutUnregisterById0(Ctx->CalloutIdOutGuardV4); Ctx->CalloutIdOutGuardV4 = 0; }
    if (Ctx->CalloutIdOutGuardV6) { FwpsCalloutUnregisterById0(Ctx->CalloutIdOutGuardV6); Ctx->CalloutIdOutGuardV6 = 0; }
    InterlockedExchange(&Ctx->BfeReady, 0);
    g_Ctx = NULL;

    KdPrintEx((DPFLTR_IHVDRIVER_ID, DPFLTR_INFO_LEVEL, "NetPickerWfp: WFP unregistered\n"));
}

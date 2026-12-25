.pragma library

// Human-readable descriptions for runtime coverage entries exposed by the
// backend (processes/services not covered by any rule yet).

function roleLabel(item, tr) {
    var role = String(item && item.role || "")
    if (role === "app") return tr("主程序")
    if (role === "service") return tr("服务")
    if (role === "helper") return tr("辅助程序")
    if (role === "descendant") return tr("子进程")
    return ""
}

function reasonLabel(item, tr) {
    var reason = String(item && item.reason || "")
    if (reason === "system") return tr("仅报告（系统组件不自动加入）")
    if (reason === "budget") return tr("规则数已达上限")
    return tr("未知原因")
}

function describe(item, tr, trf) {
    if (!item) return ""
    var name = String(item.name || item.path || "")
    var parts = []
    var role = roleLabel(item, tr)
    if (role.length) parts.push(role)
    if (item.localIps && item.localIps.length)
        parts.push(trf("本地 IP: {1}", item.localIps.join(", ")))
    if (item.leakIps && item.leakIps.length)
        parts.push(trf("泄漏 IP: {1}", item.leakIps.join(", ")))
    var text = name
    if (parts.length) text += " (" + parts.join(" · ") + ")"
    var reason = reasonLabel(item, tr)
    if (reason.length) text += " — " + reason
    return text
}

function summary(items, tr, trf, limit) {
    var src = items || []
    var max = limit || 2
    var out = []
    var n = Math.min(src.length, max)
    for (var i = 0; i < n; i++) out.push(describe(src[i], tr, trf))
    if (src.length > n) out.push(trf("等共 {1} 项", src.length))
    return out.join(" · ")
}

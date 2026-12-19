.pragma library

// Collapse related helper rows behind their main application row by default.
// `expanded` is a plain map keyed by the normalised main-app path; toggling is
// done by assigning a new map back to the page property so QML re-evaluates.

function keyOf(path) {
    return String(path || "").replace(/\//g, "\\").toLowerCase()
}

function copyWith(src, extra) {
    var out = {}
    for (var k in src) {
        if (Object.prototype.hasOwnProperty.call(src, k))
            out[k] = src[k]
    }
    for (var e in extra) {
        if (Object.prototype.hasOwnProperty.call(extra, e))
            out[e] = extra[e]
    }
    return out
}

function collapse(rows, expanded) {
    var src = rows || []
    var expRaw = expanded || ({})
    var exp = ({})
    var ek
    for (ek in expRaw) {
        if (Object.prototype.hasOwnProperty.call(expRaw, ek) && expRaw[ek])
            exp[keyOf(ek)] = true
    }
    var counts = ({})
    var i

    // Count related rows per main app (rows are sorted main-first by backend).
    for (i = 0; i < src.length; i++) {
        var r = src[i]
        if (r && !r.related) {
            var mk = keyOf(r.app || r.path || "")
            if (!Object.prototype.hasOwnProperty.call(counts, mk))
                counts[mk] = 0
        }
    }
    for (i = 0; i < src.length; i++) {
        var c = src[i]
        if (c && c.related) {
            var gk = keyOf(c.group || "")
            if (Object.prototype.hasOwnProperty.call(counts, gk))
                counts[gk] = counts[gk] + 1
        }
    }

    var out = []
    for (i = 0; i < src.length; i++) {
        var row = src[i]
        if (!row)
            continue
        if (!row.related) {
            var mainKey = keyOf(row.app || row.path || "")
            var n = counts[mainKey] || 0
            var open = !!exp[mainKey] && n > 0
            out.push(copyWith(row, {
                _key: mainKey,
                relatedCount: n,
                expanded: open,
                isMain: true,
                isChild: false
            }))
        } else {
            var parentKey = keyOf(row.group || "")
            var known = Object.prototype.hasOwnProperty.call(counts, parentKey)
            // Hidden until its main app is expanded; orphan rows (no main in
            // the current list) stay visible so nothing silently disappears.
            if (known && !exp[parentKey])
                continue
            out.push(copyWith(row, {
                _key: keyOf(row.app || row.path || ""),
                relatedCount: 0,
                expanded: false,
                isMain: false,
                isChild: known
            }))
        }
    }
    return out
}

function toggle(expanded, key) {
    var out = {}
    var exp = expanded || ({})
    for (var k in exp) {
        if (Object.prototype.hasOwnProperty.call(exp, k))
            out[k] = exp[k]
    }
    out[key] = !out[key]
    return out
}

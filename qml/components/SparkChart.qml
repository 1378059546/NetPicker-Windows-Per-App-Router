import QtQuick

// Lightweight real-time line/area chart drawn on Canvas: keeps the UI free of
// heavy chart plugins and gives full control over the dark visual style.
Canvas {
    id: root
    property var upData: []
    property var downData: []
    property string upColor: "#4d9bff"
    property string downColor: "#35d39a"
    readonly property string waitText: backend ? backend.i18n("等待流量数据…", backend.language) : "等待流量数据…"

    implicitHeight: 88

    onUpDataChanged: requestPaint()
    onDownDataChanged: requestPaint()
    onWaitTextChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()

    function rgba(hex, a) {
        var h = hex.replace("#", "")
        var r = parseInt(h.substring(0, 2), 16)
        var g = parseInt(h.substring(2, 4), 16)
        var b = parseInt(h.substring(4, 6), 16)
        return "rgba(" + r + "," + g + "," + b + "," + a + ")"
    }

    function seriesMax(data, upto) {
        var m = 0
        for (var i = 0; i < upto; i++) if (data[i] > m) m = data[i]
        return m
    }

    onPaint: {
        var ctx = getContext("2d")
        ctx.reset()
        var w = width, h = height
        if (w < 8 || h < 8) return
        var padT = 6, padB = 4, padL = 0, padR = 0
        var iw = w - padL - padR, ih = h - padT - padB

        // horizontal grid
        ctx.lineWidth = 1
        ctx.strokeStyle = "rgba(255,255,255,0.045)"
        for (var g = 0; g <= 4; g++) {
            var gy = Math.round(padT + ih * g / 4) + 0.5
            ctx.beginPath()
            ctx.moveTo(padL, gy)
            ctx.lineTo(w - padR, gy)
            ctx.stroke()
        }

        var n = Math.max(upData ? upData.length : 0, downData ? downData.length : 0)
        if (n < 2) {
            ctx.fillStyle = "rgba(255,255,255,0.22)"
            ctx.font = "12px 'Microsoft YaHei UI'"
            ctx.textAlign = "center"
            ctx.fillText(root.waitText, w / 2, h / 2 + 4)
            return
        }
        var maxV = Math.max(seriesMax(upData || [], n), seriesMax(downData || [], n))
        if (maxV <= 0) maxV = 1

        function xAt(i) {
            // right-align newest sample so the plot fills up from the left
            var offset = 59 - (n - 1)
            return padL + iw * ((i + offset) / 59)
        }
        function yAt(v) {
            return padT + ih * (1 - Math.min(1, v / maxV))
        }
        function draw(data, color) {
            if (!data || data.length < 2) return
            var x0 = xAt(0), xn = xAt(data.length - 1)

            // area fill
            var grad = ctx.createLinearGradient(0, padT, 0, padT + ih)
            grad.addColorStop(0, rgba(color, 0.26))
            grad.addColorStop(1, rgba(color, 0.0))

            ctx.beginPath()
            ctx.moveTo(x0, padT + ih)
            for (var i = 0; i < data.length; i++) {
                ctx.lineTo(xAt(i), yAt(data[i]))
            }
            ctx.lineTo(xn, padT + ih)
            ctx.closePath()
            ctx.fillStyle = grad
            ctx.fill()

            // line
            ctx.beginPath()
            for (var j = 0; j < data.length; j++) {
                var px = xAt(j), py = yAt(data[j])
                if (j === 0) ctx.moveTo(px, py)
                else ctx.lineTo(px, py)
            }
            ctx.lineWidth = 1.8
            ctx.lineJoin = "round"
            ctx.lineCap = "round"
            ctx.strokeStyle = color
            ctx.stroke()

            // last point dot
            var lx = xAt(data.length - 1), ly = yAt(data[data.length - 1])
            ctx.beginPath()
            ctx.arc(lx, ly, 2.6, 0, Math.PI * 2)
            ctx.fillStyle = color
            ctx.fill()
        }

        draw(downData, downColor)
        draw(upData, upColor)
    }
}

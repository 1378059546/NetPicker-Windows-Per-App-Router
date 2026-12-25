import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../Grouping.js" as Grouping
import "../Coverage.js" as Coverage
import "../components"

Item {
    id: page
    objectName: "splitPage"

    signal addAppRequested()

    property var st: backend.state
    readonly property var counts: st.counts || ({ split: 0, blocked: 0, effective: 0, strict: 0, compat: 0, max: 32 })
    // Groups whose related helper rows are expanded (collapsed by default).
    property var expanded: ({})
    // Live split connections still using a non-target local IP.
    readonly property var staleList: st.staleConnections || []
    readonly property var staleNames: {
        var seen = ({})
        var out = []
        for (var i = 0; i < page.staleList.length; i++) {
            var r = page.staleList[i]
            if (!r) continue
            var key = String(r.app || r.path || r.name || "")
            if (!key.length || seen[key]) continue
            seen[key] = true
            out.push(String(r.name || key))
        }
        return out
    }
    readonly property string staleSummary: page.staleNames.join(" · ")
    // Split-bound processes/services that are still outside any rule.
    readonly property var uncoveredSplit: {
        var src = st.uncoveredProcesses || []
        var out = []
        for (var i = 0; i < src.length; i++) {
            if (src[i] && src[i].split) out.push(src[i])
        }
        return out
    }

    readonly property string selectedIp: String(st.selectedIp || "")
    readonly property string selectedNicName: String(st.selectedNic || "")
    readonly property var allSplitRows: backend.splitRules || []
    // Only rows bound to the currently selected target NIC are listed.
    readonly property var visibleSplitRows: {
        var ip = page.selectedIp
        var src = page.allSplitRows
        if (!ip.length) return src
        var out = []
        for (var i = 0; i < src.length; i++) {
            var r = src[i]
            if (!r) continue
            if (String(r.target || r.ipv4 || "") === ip) out.push(r)
        }
        return out
    }
    readonly property var splitView: Grouping.collapse(page.visibleSplitRows, page.expanded)
    readonly property int nicMains: {
        var n = 0
        for (var i = 0; i < page.visibleSplitRows.length; i++) {
            if (page.visibleSplitRows[i] && !page.visibleSplitRows[i].related) n++
        }
        return n
    }
    readonly property int hiddenOtherMains: {
        var ip = page.selectedIp
        if (!ip.length) return 0
        var n = 0
        var src = page.allSplitRows
        for (var i = 0; i < src.length; i++) {
            var r = src[i]
            if (r && !r.related && String(r.target || r.ipv4 || "") !== ip) n++
        }
        return n
    }
    function tr(s) {
        return backend ? backend.i18n(s, backend.language) : s
    }
    function trf(s) {
        var r = tr(s)
        for (var i = 1; i < arguments.length; i++)
            r = r.replace("{" + i + "}", String(arguments[i]))
        return r
    }

    readonly property string cardTitle: page.selectedNicName.length
        ? trf("已绑定应用 · {1}", page.selectedNicName)
        : tr("已绑定应用")
    readonly property string cardSubtitle: {
        if (!page.selectedIp.length)
            return tr("拖入 .exe / .lnk 即可绑定到目标网卡；关联进程默认收起，点「N 关联」展开")
        var s = trf("仅显示绑定到 {1}（{2}）的应用", page.selectedNicName, page.selectedIp)
        if (page.hiddenOtherMains > 0) s += trf(" · 其他网卡 {1} 个已隐藏", page.hiddenOtherMains)
        return s
    }
    readonly property var sel: {
        var list = backend.adapters || []
        for (var i = 0; i < list.length; i++) {
            if (list[i].ip === st.selectedIp) return list[i]
        }
        return null
    }

    function fmtRate(bps) {
        bps = Math.max(0, Number(bps) || 0)
        if (bps < 1024) return bps.toFixed(0) + " B/s"
        if (bps < 1048576) return (bps / 1024).toFixed(1) + " KB/s"
        return (bps / 1048576).toFixed(2) + " MB/s"
    }

    function fmtBytes(n) {
        n = Math.max(0, Number(n) || 0)
        if (n < 1024) return n.toFixed(0) + " B"
        if (n < 1048576) return (n / 1024).toFixed(1) + " KB"
        if (n < 1073741824) return (n / 1048576).toFixed(2) + " MB"
        if (n < 1099511627776) return (n / 1073741824).toFixed(2) + " GB"
        return (n / 1099511627776).toFixed(2) + " TB"
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 24
        anchors.rightMargin: 24
        anchors.topMargin: 16
        anchors.bottomMargin: 20
        spacing: 14

        // ---- stat tiles ----
        RowLayout {
            Layout.fillWidth: true
            spacing: 14

            StatTile {
                Layout.fillWidth: true
                label: tr("分流应用")
                value: String(page.counts.split)
                hint: trf("严格 {1} · 兼容 {2}", page.counts.strict, page.counts.compat)
                      + ((page.counts.splitRelated || 0) > 0
                         ? trf(" · 含 {1} 个关联", page.counts.splitRelated) : "")
                glyph: "\uE774"
                tone: Theme.accent
            }
            StatTile {
                Layout.fillWidth: true
                label: tr("断网应用")
                value: String(page.counts.blocked)
                hint: tr("新连接与已有连接全部阻断")
                glyph: "\uE72E"
                tone: Theme.red
            }
            StatTile {
                Layout.fillWidth: true
                label: tr("生效规则")
                value: page.counts.effective + " / " + page.counts.max
                hint: tr("内核驱动同时生效上限")
                glyph: "\uE945"
                tone: Theme.amber
            }
            StatTile {
                Layout.fillWidth: true
                label: tr("引擎状态")
                value: st.active ? tr("运行中") : (page.counts.effective > 0 ? tr("已暂停") : tr("待命"))
                hint: st.active ? tr("规则已下发到 WFP 驱动") : tr("添加应用后自动生效")
                glyph: st.active ? "\uE73E" : "\uE769"
                tone: st.active ? Theme.green : Theme.muted
            }
        }

        // ---- stale-connection warning ----
        Rectangle {
            objectName: "npStaleBanner"
            visible: page.staleNames.length > 0
            Layout.fillWidth: true
            implicitHeight: 54
            radius: 10
            color: Theme.rgba(Theme.amber, 0.11)
            border.width: 1
            border.color: Theme.rgba(Theme.amber, 0.45)

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 10
                spacing: 10
                Text {
                    text: "\uE7BA"
                    font.family: Theme.iconFont
                    font.pixelSize: 16
                    color: Theme.amber
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        Layout.fillWidth: true
                        text: trf("检测到 {1} 个应用仍有旧连接未走目标网卡", page.staleNames.length)
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        text: trf("受影响: {1}。可点击「断开旧连接」促使应用重连，或手动重启应用。", page.staleSummary)
                        color: Theme.dim
                        font.family: Theme.font
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                }
                NpButton {
                    objectName: "npAbortStale"
                    variant: "danger"
                    glyph: "\uE7BA"
                    text: tr("断开旧连接")
                    fontSize: 12
                    implicitHeight: 30
                    onClicked: backend.abortStaleConnections()
                }
            }
        }

        // ---- runtime coverage warning ----
        Rectangle {
            objectName: "npCoverageBanner"
            visible: page.uncoveredSplit.length > 0
            Layout.fillWidth: true
            implicitHeight: 54
            radius: 10
            color: Theme.rgba(Theme.amber, 0.08)
            border.width: 1
            border.color: Theme.rgba(Theme.amber, 0.32)

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                spacing: 10
                Text {
                    text: "\uE946"
                    font.family: Theme.iconFont
                    font.pixelSize: 16
                    color: Theme.amber
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        Layout.fillWidth: true
                        text: trf("有 {1} 个关联进程/服务尚未纳入规则", page.uncoveredSplit.length)
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        text: Coverage.summary(page.uncoveredSplit, page.tr, page.trf, 2)
                        color: Theme.dim
                        font.family: Theme.font
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                }
            }
        }

        // ---- main ----
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 14

            // rules list + external drop zone
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 620

                NpCard {
                    id: rulesCard
                    anchors.fill: parent
                    title: page.cardTitle
                    subtitle: page.cardSubtitle
                    icon: "\uE8AB"
                    iconColor: Theme.accent

                    header: NpButton {
                        objectName: "npAddAppButton"
                        variant: "primary"
                        glyph: "\uE710"
                        text: tr("添加应用")
                        fontSize: 12
                        implicitHeight: 32
                        onClicked: page.addAppRequested()
                    }

                    ListView {
                        id: rulesList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 8
                        visible: count > 0
                        model: page.splitView
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                        delegate: Rectangle {
                            id: rowItem
                            width: ListView.view.width
                            height: 62
                            radius: 10
                            color: rowHover.hovered ? Theme.rowHover : Theme.row
                            border.width: 1
                            border.color: rowHover.hovered ? Theme.borderHi : Theme.border

                            readonly property bool childRow: modelData.isChild === true
                            readonly property var rate: {
                                var m = backend.appRates || ({})
                                return m[modelData.app] || ({ up: 0, down: 0 })
                            }

                            HoverHandler { id: rowHover }

                            Rectangle {
                                visible: rowItem.childRow
                                anchors.left: parent.left
                                anchors.leftMargin: 5
                                anchors.verticalCenter: parent.verticalCenter
                                width: 2
                                height: parent.height - 22
                                radius: 1
                                color: Theme.rgba(Theme.accent, 0.5)
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 12
                                anchors.rightMargin: 10
                                spacing: 10

                                AppIcon { path: modelData.app; size: 36 }

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.preferredWidth: 158
                                    Layout.minimumWidth: 126
                                    Layout.maximumWidth: 185
                                    spacing: 3
                                    RowLayout {
                                        spacing: 6
                                        Text {
                                            text: modelData.name
                                            color: Theme.text
                                            font.family: Theme.font
                                            font.pixelSize: 13
                                            font.weight: Font.DemiBold
                                            elide: Text.ElideRight
                                            Layout.maximumWidth: modelData.blocked ? 78 : (modelData.related ? 96 : 118)
                                        }
                                        Chip {
                                            text: modelData.modeLabel
                                            tone: modelData.mode === "strict" ? Theme.green : Theme.amber
                                        }
                                        Rectangle {
                                            visible: modelData.related === true && !modelData.blocked
                                            implicitWidth: 32
                                            implicitHeight: 18
                                            radius: 5
                                            color: Theme.rgba(Theme.accent, 0.16)
                                            border.width: 1
                                            border.color: Theme.rgba(Theme.accent, 0.3)
                                            Text {
                                                anchors.centerIn: parent
                                                text: tr("关联")
                                                color: Theme.accentHi
                                                font.family: Theme.font
                                                font.pixelSize: 10
                                                font.weight: Font.Medium
                                            }
                                        }
                                        Chip {
                                            visible: modelData.blocked
                                            text: tr("断网优先")
                                            tone: Theme.red
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 4
                                        Text {
                                            Layout.fillWidth: true
                                            text: modelData.related
                                                  ? trf("随 {1} 加入 · {2}", modelData.groupName || tr("主程序"), modelData.app)
                                                  : modelData.app
                                            color: Theme.muted
                                            font.family: Theme.font
                                            font.pixelSize: 11
                                            elide: Text.ElideMiddle
                                        }
                                        Rectangle {
                                            id: splitExpandPill
                                            objectName: "npExpandPill"
                                            visible: modelData.relatedCount > 0
                                            implicitWidth: splitExpandRow.implicitWidth + 10
                                            implicitHeight: 18
                                            radius: 5
                                            color: splitExpandHover.hovered ? Theme.rgba(Theme.accent, 0.28)
                                                                            : Theme.rgba(Theme.accent, 0.16)
                                            border.width: 1
                                            border.color: Theme.rgba(Theme.accent, 0.34)
                                            RowLayout {
                                                id: splitExpandRow
                                                anchors.centerIn: parent
                                                spacing: 2
                                                Text {
                                                    text: trf("{1} 关联", modelData.relatedCount)
                                                    color: Theme.accentHi
                                                    font.family: Theme.font
                                                    font.pixelSize: 10
                                                    font.weight: Font.Medium
                                                }
                                                Text {
                                                    text: modelData.expanded ? "\uE70E" : "\uE70D"
                                                    color: Theme.accentHi
                                                    font.family: Theme.iconFont
                                                    font.pixelSize: 8
                                                }
                                            }
                                            HoverHandler { id: splitExpandHover; cursorShape: Qt.PointingHandCursor }
                                            MouseArea {
                                                anchors.fill: parent
                                                onClicked: page.expanded = Grouping.toggle(page.expanded, modelData._key)
                                            }
                                            ToolTip.visible: splitExpandHover.hovered
                                            ToolTip.delay: 350
                                            ToolTip.text: modelData.expanded
                                                          ? tr("收起关联程序")
                                                          : trf("查看全部 {1} 个关联程序", modelData.relatedCount)
                                        }
                                    }
                                }

                                ColumnLayout {
                                    Layout.preferredWidth: 100
                                    spacing: 2
                                    Text {
                                        text: modelData.target.length ? modelData.target : tr("全部流量")
                                        color: Theme.text
                                        font.family: Theme.font
                                        font.pixelSize: 12
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                    Text {
                                        text: modelData.proto === "both" ? "TCP + UDP" : String(modelData.proto).toUpperCase()
                                        color: Theme.dim
                                        font.family: Theme.font
                                        font.pixelSize: 11
                                    }
                                }

                                Chip {
                                    text: modelData.status
                                    tone: modelData.level === "ok" ? Theme.green
                                          : modelData.level === "warn" ? Theme.amber
                                          : modelData.level === "danger" ? Theme.red : Theme.muted
                                }

                                ColumnLayout {
                                    Layout.preferredWidth: 92
                                    spacing: 1
                                    Text {
                                        Layout.fillWidth: true
                                        text: "↑ " + page.fmtRate(rowItem.rate.up)
                                        color: Theme.accentHi
                                        font.family: Theme.font
                                        font.pixelSize: 10
                                        elide: Text.ElideRight
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: "↓ " + page.fmtRate(rowItem.rate.down)
                                        color: Theme.green
                                        font.family: Theme.font
                                        font.pixelSize: 10
                                        elide: Text.ElideRight
                                    }
                                }

                                RowLayout {
                                    spacing: 2
                                    NpButton {
                                        variant: "ghost"
                                        glyph: "\uE8AB"
                                        text: tr("模式")
                                        implicitHeight: 30
                                        fontSize: 12
                                        onClicked: backend.toggleMode(modelData.app)
                                    }
                                    NpButton {
                                        variant: "ghost"
                                        glyph: "\uE74D"
                                        implicitHeight: 30
                                        implicitWidth: 32
                                        onClicked: backend.removeApp(modelData.app)
                                    }
                                }
                            }
                        }
                    }

                    Rectangle {
                        objectName: "npHiddenNotice"
                        visible: page.hiddenOtherMains > 0 && page.splitView.length > 0
                        Layout.fillWidth: true
                        implicitHeight: 30
                        radius: 8
                        color: Theme.rgba(Theme.accent, 0.07)
                        border.width: 1
                        border.color: Theme.rgba(Theme.accent, 0.22)

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 6
                            Text {
                                text: "\uE946"
                                font.family: Theme.iconFont
                                font.pixelSize: 11
                                color: Theme.accentHi
                            }
                            Text {
                                Layout.fillWidth: true
                                text: trf("另有 {1} 个应用绑定在其他网卡，已按当前目标网卡隐藏；切换右侧目标网卡即可查看。",
                                        page.hiddenOtherMains)
                                color: Theme.dim
                                font.family: Theme.font
                                font.pixelSize: 11
                                elide: Text.ElideRight
                            }
                        }
                    }

                    EmptyState {
                        visible: rulesList.count === 0
                        Layout.alignment: Qt.AlignHCenter | Qt.AlignVCenter
                        Layout.fillWidth: true
                        glyph: "\uE8AB"
                        hintMaxWidth: 470
                        title: page.selectedIp.length
                               ? trf("「{1}」还没有绑定应用", page.selectedNicName)
                               : tr("还没有绑定任何应用")
                        hint: page.selectedIp.length
                              ? (trf("当前目标网卡：{1}（{2}）", page.selectedNicName, page.selectedIp) + "\n"
                                 + tr("点击列表上方「添加应用」选择程序，或把 .exe / .lnk 拖到这里。") + "\n"
                                 + (page.hiddenOtherMains > 0
                                    ? trf("绑定在其他网卡的 {1} 个应用已隐藏，切换右侧目标网卡即可查看。",
                                        page.hiddenOtherMains)
                                    : tr("绑定时会自动把同目录的关联进程一并绑定。")))
                              : tr("先在右侧选择目标网卡，再点击列表上方「添加应用」选择程序，或把应用拖到这里。\n绑定时会自动把同目录的更新器、辅助程序等关联进程一并绑定；所有流量强制走所选网卡，网卡掉线时自动阻断，绝不回退到默认网络。")
                    }
                }

                DropArea {
                    anchors.fill: parent
                    onEntered: function(drag) {
                        if (drag.hasUrls) drag.accept(Qt.CopyAction)
                    }
                    onDropped: function(drop) {
                        if (!drop.hasUrls) return
                        var paths = []
                        for (var i = 0; i < drop.urls.length; i++) paths.push(String(drop.urls[i]))
                        if (paths.length) backend.addApps(paths)
                    }
                }
            }

            // right column
            ColumnLayout {
                Layout.preferredWidth: 350
                Layout.fillHeight: true
                spacing: 14

                NpCard {
                    Layout.fillWidth: true
                    title: tr("目标网卡")
                    subtitle: tr("绑定后的应用将强制从此网卡收发流量")
                    icon: "\uE774"
                    iconColor: Theme.cyan

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        NpSelect {
                            Layout.fillWidth: true
                            options: (backend.adapters || []).map(function(a) {
                                return { text: a.name + "  ·  " + a.ip, value: a.ip }
                            })
                            currentValue: page.st.selectedIp
                            onActivated: function(v) { backend.selectNic(v) }
                        }
                        NpButton {
                            variant: "ghost"
                            glyph: "\uE72C"
                            implicitWidth: 36
                            implicitHeight: 36
                            onClicked: backend.refreshNics()
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 34
                        radius: 9
                        color: Theme.row
                        border.width: 1
                        border.color: Theme.border

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 8
                            Rectangle {
                                width: 8
                                height: 8
                                radius: 4
                                color: page.sel && page.sel.up ? Theme.green : Theme.muted
                            }
                            Text {
                                Layout.fillWidth: true
                                text: page.sel ? (tr(page.sel.kindLabel) + " · " + tr(page.sel.status)) : tr("未检测到可用网卡")
                                color: Theme.dim
                                font.family: Theme.font
                                font.pixelSize: 12
                                elide: Text.ElideRight
                            }
                            Text {
                                Layout.maximumWidth: 175
                                text: page.sel ? (page.sel.ip + (page.sel.ipv6 ? " · " + page.sel.ipv6 : "")) : ""
                                color: Theme.muted
                                font.family: Theme.font
                                font.pixelSize: 11
                                horizontalAlignment: Text.AlignRight
                                elide: Text.ElideRight
                            }
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.topMargin: 2
                        spacing: 18

                        ColumnLayout {
                            spacing: 0
                            RowLayout {
                                spacing: 5
                                Text {
                                    text: "\uE898"
                                    font.family: Theme.iconFont
                                    font.pixelSize: 11
                                    color: Theme.accent
                                }
                                Text {
                                    text: tr("上行")
                                    color: Theme.dim
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                }
                            }
                            Text {
                                text: page.fmtRate(backend.traffic.nic.up)
                                color: Theme.text
                                font.family: Theme.font
                                font.pixelSize: 17
                                font.weight: Font.DemiBold
                            }
                        }
                        ColumnLayout {
                            spacing: 0
                            RowLayout {
                                spacing: 5
                                Text {
                                    text: "\uE896"
                                    font.family: Theme.iconFont
                                    font.pixelSize: 11
                                    color: Theme.green
                                }
                                Text {
                                    text: tr("下行")
                                    color: Theme.dim
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                }
                            }
                            Text {
                                text: page.fmtRate(backend.traffic.nic.down)
                                color: Theme.text
                                font.family: Theme.font
                                font.pixelSize: 17
                                font.weight: Font.DemiBold
                            }
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: tr("实时 · 近 60 秒")
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 11
                            Layout.alignment: Qt.AlignBottom
                        }
                    }

                    SparkChart {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 88
                        upData: backend.traffic.nic.upHist
                        downData: backend.traffic.nic.downHist
                        upColor: Theme.accent
                        downColor: Theme.green
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.topMargin: 2
                        implicitHeight: 36
                        radius: 9
                        color: Theme.row
                        border.width: 1
                        border.color: Theme.border

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 4
                            spacing: 5
                            Text {
                                text: tr("累计")
                                color: Theme.muted
                                font.family: Theme.font
                                font.pixelSize: 11
                            }
                            Text {
                                Layout.fillWidth: true
                                text: "↑ " + page.fmtBytes(backend.traffic.nic.totalUp)
                                color: Theme.accentHi
                                font.family: Theme.font
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                            }
                            Text {
                                Layout.fillWidth: true
                                text: "↓ " + page.fmtBytes(backend.traffic.nic.totalDown)
                                color: Theme.green
                                font.family: Theme.font
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                            }
                            NpButton {
                                objectName: "npResetTraffic"
                                variant: "ghost"
                                glyph: "\uE72C"
                                text: tr("重置")
                                fontSize: 11
                                implicitHeight: 26
                                onClicked: backend.resetTrafficStats()
                                ToolTip.visible: hovered
                                ToolTip.delay: 500
                                ToolTip.text: tr("清零累计流量统计（不影响实时速率与规则）")
                            }
                        }
                    }
                }

                NpCard {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    title: tr("实时连接")
                    subtitle: tr("已绑定应用的活跃套接字")
                    icon: "\uE968"
                    iconColor: Theme.purple

                    ListView {
                        id: connList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 4
                        model: backend.connections
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                        delegate: Item {
                            width: ListView.view.width
                            height: 34
                            RowLayout {
                                anchors.fill: parent
                                spacing: 8
                                Rectangle {
                                    width: 44
                                    height: 18
                                    radius: 5
                                    color: modelData.proto === "UDP" ? Theme.rgba(Theme.purple, 0.16) : Theme.rgba(Theme.accent, 0.16)
                                    Text {
                                        anchors.centerIn: parent
                                        text: modelData.proto
                                        color: modelData.proto === "UDP" ? Theme.purple : Theme.accentHi
                                        font.family: Theme.font
                                        font.pixelSize: 9
                                        font.weight: Font.DemiBold
                                    }
                                }
                                Text {
                                    Layout.preferredWidth: 82
                                    text: modelData.name
                                    color: Theme.text
                                    font.family: Theme.font
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.remote.length ? modelData.remote : modelData.local
                                    color: Theme.dim
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                    elide: Text.ElideRight
                                }
                                Text {
                                    text: modelData.state
                                    color: modelData.state === "Established" ? Theme.green : Theme.muted
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                }
                            }
                        }

                        Text {
                            visible: connList.count === 0
                            anchors.centerIn: parent
                            text: tr("暂无活跃连接")
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 12
                        }
                    }
                }
            }
        }
    }
}

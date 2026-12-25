import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../Grouping.js" as Grouping
import "../Coverage.js" as Coverage
import "../components"

Item {
    id: page
    objectName: "blockPage"
    property var st: backend.state
    readonly property var counts: st.counts || ({ split: 0, splitRelated: 0, blocked: 0, blockedRelated: 0, effective: 0, strict: 0, compat: 0, max: 32 })
    // Groups whose related helper rows are expanded (collapsed by default).
    property var expanded: ({})
    readonly property var blockedView: Grouping.collapse(backend.blockedApps || [], page.expanded)
    readonly property var uncoveredBlocked: {
        var src = st.uncoveredProcesses || []
        var out = []
        for (var i = 0; i < src.length; i++) {
            if (src[i] && src[i].blocked) out.push(src[i])
        }
        return out
    }
    property string query: ""

    function tr(s) {
        return backend ? backend.i18n(s, backend.language) : s
    }
    function trf(s) {
        var r = tr(s)
        for (var i = 1; i < arguments.length; i++)
            r = r.replace("{" + i + "}", String(arguments[i]))
        return r
    }

    readonly property var runningFiltered: {
        var q = query.trim().toLowerCase()
        var src = backend.runningApps || []
        if (!q.length) return src
        var out = []
        for (var i = 0; i < src.length; i++) {
            var a = src[i]
            if (String(a.name).toLowerCase().indexOf(q) >= 0
                    || String(a.path).toLowerCase().indexOf(q) >= 0) out.push(a)
        }
        return out
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 24
        anchors.rightMargin: 24
        anchors.topMargin: 16
        anchors.bottomMargin: 20
        spacing: 14

        // ---- instruction banner ----
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 52
            radius: 12
            color: "#101c2b"
            border.width: 1
            border.color: Theme.border

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 14
                anchors.rightMargin: 16
                spacing: 12
                Rectangle {
                    width: 30
                    height: 30
                    radius: 9
                    color: Theme.rgba(Theme.amber, 0.14)
                    Text {
                        anchors.centerIn: parent
                        text: "\uE72E"
                        font.family: Theme.iconFont
                        font.pixelSize: 14
                        color: Theme.amber
                    }
                }
                Text {
                    Layout.fillWidth: true
                    text: tr("把左侧应用拖到右侧，立即切断它及关联进程（更新器、辅助程序、WinGet 组件等）的全部联网并中止既有连接；拖回即可恢复。也可从资源管理器拖入 .exe/.lnk。")
                    color: Theme.dim
                    font.family: Theme.font
                    font.pixelSize: 12
                    wrapMode: Text.WordWrap
                    lineHeight: 1.15
                }
            }
        }

        // ---- runtime coverage warning ----
        Rectangle {
            objectName: "npBlockCoverageBanner"
            visible: page.uncoveredBlocked.length > 0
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
                        text: trf("有 {1} 个关联进程/服务尚未纳入规则", page.uncoveredBlocked.length)
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        text: Coverage.summary(page.uncoveredBlocked, page.tr, page.trf, 2)
                        color: Theme.dim
                        font.family: Theme.font
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                }
            }
        }

        // ---- two panes ----
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 12

            // ================= left: local apps =================
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 560

                NpCard {
                    id: leftCard
                    anchors.fill: parent
                    title: tr("本机应用")
                    subtitle: tr("运行中的桌面应用，拖到右侧即可断网")
                    icon: "\uE71D"
                    iconColor: Theme.accent

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        NpTextField {
                            Layout.fillWidth: true
                            prefixGlyph: "\uE721"
                            placeholderText: tr("搜索应用名称或路径…")
                            text: page.query
                            onTextChanged: page.query = text
                        }
                        NpButton {
                            text: tr("手动选择")
                            glyph: "\uE8E5"
                            onClicked: backend.pickApps("block")
                        }
                    }

                    ListView {
                        id: runningList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 6
                        model: page.runningFiltered
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                        delegate: Rectangle {
                            id: runRow
                            width: ListView.view.width
                            height: 58
                            radius: 10
                            color: runHover.hovered || dragArea.drag.active ? Theme.rowHover : Theme.row
                            border.width: 1
                            border.color: runHover.hovered || dragArea.drag.active ? Theme.borderHi : Theme.border

                            HoverHandler { id: runHover }

                            Item {
                                id: runDragProxy
                                visible: false
                                width: 1
                                height: 1
                            }

                            Drag.active: dragArea.drag.active
                            Drag.dragType: Drag.Automatic
                            Drag.mimeData: ({ "text/plain": "np:block:" + modelData.path })
                            Drag.supportedActions: Qt.MoveAction
                            Drag.hotSpot: Qt.point(30, 29)

                            MouseArea {
                                id: dragArea
                                anchors.fill: parent
                                drag.target: runDragProxy
                                cursorShape: Qt.OpenHandCursor
                                onReleased: {
                                    runDragProxy.x = 0
                                    runDragProxy.y = 0
                                }
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 10
                                anchors.rightMargin: 8
                                spacing: 10
                                AppIcon { path: modelData.path; size: 32 }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 1
                                    Text {
                                        Layout.fillWidth: true
                                        text: modelData.name
                                        color: Theme.text
                                        font.family: Theme.font
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: modelData.path
                                        color: Theme.muted
                                        font.family: Theme.font
                                        font.pixelSize: 11
                                        elide: Text.ElideMiddle
                                    }
                                }
                                Text {
                                    visible: modelData.pidCount > 1
                                    text: trf("{1} 进程", modelData.pidCount)
                                    color: Theme.muted
                                    font.family: Theme.font
                                    font.pixelSize: 11
                                }
                                NpButton {
                                    variant: "ghost"
                                    glyph: "\uE72E"
                                    text: tr("断网")
                                    fontSize: 12
                                    implicitHeight: 30
                                    onClicked: backend.blockApp(modelData.path)
                                }
                            }
                        }
                    }

                    EmptyState {
                        visible: runningList.count === 0
                        Layout.alignment: Qt.AlignHCenter | Qt.AlignVCenter
                        Layout.fillWidth: true
                        glyph: "\uE71D"
                        title: page.query.length ? tr("没有匹配的应用") : tr("未检测到运行中的桌面应用")
                        hint: page.query.length ? tr("换个关键词试试。") : tr("点击「手动选择」可以从任意位置选择 .exe 或快捷方式加入断网列表。")
                    }
                }

                // drop here to restore (unblock)
                DropArea {
                    id: unblockDrop
                    anchors.fill: parent
                    onEntered: function(drag) {
                        if (drag.hasText && String(drag.text).indexOf("np:unblock:") === 0)
                            drag.accept(Qt.MoveAction)
                    }
                    onDropped: function(drop) {
                        if (drop.hasText && String(drop.text).indexOf("np:unblock:") === 0) {
                            backend.unblockApp(String(drop.text).substring("np:unblock:".length))
                        }
                    }
                    Rectangle {
                        anchors.fill: parent
                        radius: 14
                        visible: unblockDrop.containsDrag
                        color: Theme.rgba(Theme.green, 0.06)
                        border.width: 2
                        border.color: Theme.rgba(Theme.green, 0.55)
                        Text {
                            anchors.centerIn: parent
                            text: tr("松开即可恢复联网")
                            color: Theme.green
                            font.family: Theme.font
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                        }
                    }
                }
            }

            // ---- arrow ----
            Text {
                Layout.alignment: Qt.AlignVCenter
                text: "\uE72A"
                font.family: Theme.iconFont
                font.pixelSize: 18
                color: Theme.muted
                opacity: 0.8
            }

            // ================= right: blocked apps =================
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 400

                NpCard {
                    id: rightCard
                    anchors.fill: parent
                    title: tr("已断网应用")
                    subtitle: tr("默认收起关联进程，点「N 关联」展开；拖回左侧即可恢复")
                    icon: "\uE72E"
                    iconColor: Theme.red

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Chip {
                            text: trf("{1} 个应用已断网", page.counts.blocked)
                                  + ((page.counts.blockedRelated || 0) > 0
                                     ? trf("（含 {1} 个关联）", page.counts.blockedRelated) : "")
                            tone: (backend.blockedApps || []).length > 0 ? Theme.red : Theme.muted
                        }
                        Item { Layout.fillWidth: true }
                        NpButton {
                            visible: (backend.blockedApps || []).length > 0
                            variant: "ghost"
                            glyph: "\uE73E"
                            text: tr("全部恢复")
                            fontSize: 12
                            implicitHeight: 30
                            onClicked: backend.unblockAll()
                        }
                    }

                    ListView {
                        id: blockedList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 6
                        model: page.blockedView
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                        delegate: Rectangle {
                            id: blockedRow
                            width: ListView.view.width
                            height: 58
                            radius: 10
                            color: blockedHover.hovered || blockDragArea.drag.active ? "#241b22" : "#1a1419"
                            border.width: 1
                            border.color: blockedHover.hovered || blockDragArea.drag.active
                                          ? Theme.rgba(Theme.red, 0.55) : Theme.rgba(Theme.red, 0.22)

                            readonly property bool childRow: modelData.isChild === true

                            HoverHandler { id: blockedHover }

                            Item {
                                id: blockDragProxy
                                visible: false
                                width: 1
                                height: 1
                            }

                            Drag.active: blockDragArea.drag.active
                            Drag.dragType: Drag.Automatic
                            Drag.mimeData: ({ "text/plain": "np:unblock:" + modelData.path })
                            Drag.supportedActions: Qt.MoveAction
                            Drag.hotSpot: Qt.point(30, 29)

                            MouseArea {
                                id: blockDragArea
                                anchors.fill: parent
                                drag.target: blockDragProxy
                                cursorShape: Qt.OpenHandCursor
                                onReleased: {
                                    blockDragProxy.x = 0
                                    blockDragProxy.y = 0
                                }
                            }

                            Rectangle {
                                visible: blockedRow.childRow
                                anchors.left: parent.left
                                anchors.leftMargin: 4
                                anchors.verticalCenter: parent.verticalCenter
                                width: 2
                                height: parent.height - 20
                                radius: 1
                                color: Theme.rgba(Theme.accent, 0.5)
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 10
                                anchors.rightMargin: 8
                                spacing: 10
                                AppIcon { path: modelData.path; size: 32 }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 1
                                    RowLayout {
                                        spacing: 6
                                        Text {
                                            text: modelData.name
                                            color: Theme.text
                                            font.family: Theme.font
                                            font.pixelSize: 13
                                            font.weight: Font.DemiBold
                                            elide: Text.ElideRight
                                            Layout.maximumWidth: modelData.related ? 118 : 140
                                        }
                                        Rectangle {
                                            visible: modelData.related === true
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
                                        Rectangle {
                                            implicitWidth: 46
                                            implicitHeight: 18
                                            radius: 5
                                            color: modelData.running ? Theme.rgba(Theme.amber, 0.15) : Theme.rgba(Theme.muted, 0.14)
                                            Text {
                                                anchors.centerIn: parent
                                                text: modelData.running ? tr("运行中") : tr("未运行")
                                                color: modelData.running ? Theme.amber : Theme.muted
                                                font.family: Theme.font
                                                font.pixelSize: 10
                                            }
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 4
                                        Text {
                                            Layout.fillWidth: true
                                            text: modelData.related
                                                  ? trf("随 {1} 加入 · {2}", modelData.groupName || tr("主程序"), modelData.path)
                                                  : modelData.path
                                            color: Theme.muted
                                            font.family: Theme.font
                                            font.pixelSize: 11
                                            elide: Text.ElideMiddle
                                        }
                                        Rectangle {
                                            id: blockExpandPill
                                            objectName: "npExpandPill"
                                            visible: modelData.relatedCount > 0
                                            implicitWidth: blockExpandRow.implicitWidth + 10
                                            implicitHeight: 18
                                            radius: 5
                                            color: blockExpandHover.hovered ? Theme.rgba(Theme.accent, 0.28)
                                                                            : Theme.rgba(Theme.accent, 0.16)
                                            border.width: 1
                                            border.color: Theme.rgba(Theme.accent, 0.34)
                                            RowLayout {
                                                id: blockExpandRow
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
                                            HoverHandler { id: blockExpandHover; cursorShape: Qt.PointingHandCursor }
                                            MouseArea {
                                                anchors.fill: parent
                                                onClicked: page.expanded = Grouping.toggle(page.expanded, modelData._key)
                                            }
                                            ToolTip.visible: blockExpandHover.hovered
                                            ToolTip.delay: 350
                                            ToolTip.text: modelData.expanded
                                                          ? tr("收起关联程序")
                                                          : trf("查看全部 {1} 个关联程序", modelData.relatedCount)
                                        }
                                    }
                                }
                                NpButton {
                                    variant: "ghost"
                                    glyph: "\uE72C"
                                    text: tr("恢复")
                                    fontSize: 12
                                    implicitHeight: 30
                                    onClicked: backend.unblockApp(modelData.path)
                                }
                            }
                        }
                    }

                    EmptyState {
                        visible: blockedList.count === 0
                        Layout.alignment: Qt.AlignHCenter | Qt.AlignVCenter
                        Layout.fillWidth: true
                        glyph: "\uE72E"
                        title: tr("断网列表为空")
                        hint: tr("把左侧应用拖到这里，或把 .exe / .lnk 文件直接拖进本区域，即可立即切断该应用及其关联进程的网络。")
                    }
                }

                // drop here to block
                DropArea {
                    id: blockDrop
                    anchors.fill: parent
                    onEntered: function(drag) {
                        if (drag.hasUrls) drag.accept(Qt.CopyAction)
                        else if (drag.hasText && String(drag.text).indexOf("np:block:") === 0) drag.accept(Qt.MoveAction)
                    }
                    onDropped: function(drop) {
                        if (drop.hasUrls) {
                            var paths = []
                            for (var i = 0; i < drop.urls.length; i++) paths.push(String(drop.urls[i]))
                            if (paths.length) backend.blockApps(paths)
                        } else if (drop.hasText && String(drop.text).indexOf("np:block:") === 0) {
                            backend.blockApp(String(drop.text).substring("np:block:".length))
                        }
                    }
                    Rectangle {
                        anchors.fill: parent
                        radius: 14
                        visible: blockDrop.containsDrag
                        color: Theme.rgba(Theme.red, 0.08)
                        border.width: 2
                        border.color: Theme.rgba(Theme.red, 0.6)
                        Text {
                            anchors.centerIn: parent
                            text: tr("松开即可切断联网")
                            color: Theme.red
                            font.family: Theme.font
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                        }
                    }
                }
            }
        }
    }
}

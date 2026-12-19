import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

// Multi-select application picker: running + installed apps in one list, a
// selected-apps tray on the right, and the native Windows file dialog for
// apps that are not in the catalog.
Popup {
    id: root
    objectName: "appPicker"
    modal: true
    focus: true
    anchors.centerIn: Overlay.overlay
    width: 960
    height: 640
    padding: 0
    closePolicy: Popup.CloseOnEscape

    // [{ path, name }] in selection order
    property var selected: []
    property string query: ""
    property string mode: "all"   // all | running | installed

    function tr(s) {
        return backend ? backend.i18n(s, backend.language) : s
    }
    function trf(s) {
        var r = tr(s)
        for (var i = 1; i < arguments.length; i++)
            r = r.replace("{" + i + "}", String(arguments[i]))
        return r
    }

    readonly property var st: backend.state
    readonly property string targetIp: String(st.selectedIp || "")
    readonly property string targetName: {
        var n = String(st.selectedNic || "")
        return n.length ? n : tr("未选择网卡")
    }
    readonly property var catalog: backend.appCatalog || []
    readonly property var filtered: {
        var q = query.trim().toLowerCase()
        var src = catalog || []
        var out = []
        for (var i = 0; i < src.length; i++) {
            var a = src[i]
            if (!a) continue
            if (mode === "running" && !a.running) continue
            if (mode === "installed" && !a.installed) continue
            if (q.length
                    && String(a.name).toLowerCase().indexOf(q) < 0
                    && String(a.path).toLowerCase().indexOf(q) < 0) continue
            out.push(a)
        }
        return out
    }

    function isSelected(path) {
        for (var i = 0; i < selected.length; i++) {
            if (selected[i].path === path) return true
        }
        return false
    }

    function toggle(app) {
        var out = []
        var found = false
        for (var i = 0; i < selected.length; i++) {
            if (selected[i].path === app.path) {
                found = true
                continue
            }
            out.push(selected[i])
        }
        if (!found) out.push({ path: app.path, name: app.name })
        selected = out
    }

    function removeAt(index) {
        var out = []
        for (var i = 0; i < selected.length; i++) {
            if (i !== index) out.push(selected[i])
        }
        selected = out
    }

    function addCustom(paths) {
        var out = selected.slice(0)
        var added = 0
        for (var i = 0; i < (paths || []).length; i++) {
            var p = String(paths[i] || "")
            if (!p.length) continue
            var exists = false
            for (var j = 0; j < out.length; j++) {
                if (out[j].path === p) { exists = true; break }
            }
            if (exists) continue
            var parts = p.replace(/\//g, "\\").split("\\")
            var n = parts[parts.length - 1] || p
            if (n.toLowerCase().endsWith(".exe")) n = n.substring(0, n.length - 4)
            out.push({ path: p, name: n })
            added++
        }
        selected = out
        return added
    }

    function openPicker() {
        query = ""
        mode = "all"
        selected = []
        if (typeof backend.refreshCatalog === "function") backend.refreshCatalog()
        if (typeof backend.refreshInventory === "function") backend.refreshInventory()
        open()
    }

    function bindSelected() {
        var paths = []
        for (var i = 0; i < selected.length; i++) paths.push(selected[i].path)
        if (!paths.length) return
        backend.addApps(paths)
        close()
    }

    background: Rectangle {
        radius: 14
        color: Theme.surface
        border.width: 1
        border.color: Theme.borderHi
    }

    contentItem: ColumnLayout {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 12

        // ---------------- header ----------------
        RowLayout {
            Layout.fillWidth: true
            spacing: 11

            Rectangle {
                width: 38
                height: 38
                radius: 11
                color: Theme.rgba(Theme.accent, 0.16)
                Text {
                    anchors.centerIn: parent
                    text: "\uE710"
                    font.family: Theme.iconFont
                    font.pixelSize: 17
                    color: Theme.accentHi
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 1
                Text {
                    text: tr("添加应用")
                    color: Theme.text
                    font.family: Theme.font
                    font.pixelSize: 17
                    font.weight: Font.Bold
                }
                Text {
                    Layout.fillWidth: true
                    text: tr("勾选要绑定到目标网卡的应用，可多选；确认后立即应用并回到「应用分流」")
                    color: Theme.dim
                    font.family: Theme.font
                    font.pixelSize: 11
                    elide: Text.ElideRight
                }
            }
            Rectangle {
                implicitWidth: targetRow.implicitWidth + 20
                implicitHeight: 30
                radius: 8
                color: Theme.input
                border.width: 1
                border.color: Theme.border
                RowLayout {
                    id: targetRow
                    anchors.centerIn: parent
                    spacing: 6
                    Text {
                        text: "\uE774"
                        font.family: Theme.iconFont
                        font.pixelSize: 12
                        color: Theme.cyan
                    }
                    Text {
                        text: tr("目标网卡：") + root.targetName
                              + (root.targetIp.length ? " · " + root.targetIp : "")
                        color: Theme.dim
                        font.family: Theme.font
                        font.pixelSize: 11
                    }
                }
            }
            NpButton {
                variant: "ghost"
                glyph: "\uE711"
                implicitWidth: 32
                implicitHeight: 32
                onClicked: root.close()
            }
        }

        // ---------------- body ----------------
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 12

            // left: catalog
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 610
                radius: 11
                color: Theme.bg
                border.width: 1
                border.color: Theme.border

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 12
                    spacing: 10

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        NpTextField {
                            id: searchField
                            objectName: "appPickerSearch"
                            Layout.fillWidth: true
                            prefixGlyph: "\uE721"
                            placeholderText: tr("搜索应用名称或路径…")
                            text: root.query
                            onTextChanged: root.query = text
                        }
                        NpButton {
                            objectName: "appPickerModeAll"
                            variant: root.mode === "all" ? "primary" : "ghost"
                            text: tr("全部")
                            fontSize: 11
                            implicitHeight: 30
                            onClicked: root.mode = "all"
                        }
                        NpButton {
                            objectName: "appPickerModeRunning"
                            variant: root.mode === "running" ? "primary" : "ghost"
                            text: tr("运行中")
                            fontSize: 11
                            implicitHeight: 30
                            onClicked: root.mode = "running"
                        }
                        NpButton {
                            objectName: "appPickerModeInstalled"
                            variant: root.mode === "installed" ? "primary" : "ghost"
                            text: tr("已安装")
                            fontSize: 11
                            implicitHeight: 30
                            onClicked: root.mode = "installed"
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6
                        Text {
                            text: root.mode === "running" ? tr("运行中的应用")
                                  : root.mode === "installed" ? tr("已安装的应用") : tr("本机应用")
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                        Text {
                            Layout.fillWidth: true
                            text: root.selected.length
                                  ? trf("{1} 个 · 已选 {2}", root.filtered.length, root.selected.length)
                                  : trf("{1} 个", root.filtered.length)
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 11
                            horizontalAlignment: Text.AlignRight
                        }
                    }

                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true

                        ListView {
                            id: catalogList
                            objectName: "appPickerList"
                            anchors.fill: parent
                            clip: true
                            visible: count > 0
                            spacing: 4
                            model: root.filtered
                            boundsBehavior: Flickable.StopAtBounds
                            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                            delegate: Rectangle {
                            id: catalogRow
                            objectName: "appPickerRow"
                            width: ListView.view.width
                            height: 48
                            radius: 8
                            readonly property bool picked: root.isSelected(modelData.path)
                            color: picked ? Theme.rgba(Theme.accent, 0.16)
                                          : (rowHover.hovered ? Theme.rowHover : "transparent")
                            border.width: 1
                            border.color: picked ? Theme.rgba(Theme.accent, 0.45) : "transparent"

                            HoverHandler { id: rowHover }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8
                                spacing: 10

                                Rectangle {
                                    width: 20
                                    height: 20
                                    radius: 6
                                    color: catalogRow.picked ? Theme.accent : "transparent"
                                    border.width: 1
                                    border.color: catalogRow.picked ? Theme.accent : Theme.borderHi
                                    Text {
                                        anchors.centerIn: parent
                                        visible: catalogRow.picked
                                        text: "\uE73E"
                                        color: "#ffffff"
                                        font.family: Theme.iconFont
                                        font.pixelSize: 10
                                    }
                                }

                                AppIcon { path: modelData.path; size: 28 }

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 1
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 6
                                        Text {
                                            Layout.fillWidth: true
                                            text: modelData.name
                                            color: Theme.text
                                            font.family: Theme.font
                                            font.pixelSize: 13
                                            font.weight: Font.DemiBold
                                            elide: Text.ElideRight
                                        }
                                        Rectangle {
                                            visible: modelData.running === true
                                            implicitWidth: 42
                                            implicitHeight: 17
                                            radius: 5
                                            color: Theme.rgba(Theme.green, 0.14)
                                            Text {
                                                anchors.centerIn: parent
                                                text: tr("运行中")
                                                color: Theme.green
                                                font.family: Theme.font
                                                font.pixelSize: 10
                                            }
                                        }
                                        Rectangle {
                                            visible: modelData.installed === true && modelData.running !== true
                                            implicitWidth: 42
                                            implicitHeight: 17
                                            radius: 5
                                            color: Theme.rgba(Theme.muted, 0.14)
                                            Text {
                                                anchors.centerIn: parent
                                                text: tr("已安装")
                                                color: Theme.dim
                                                font.family: Theme.font
                                                font.pixelSize: 10
                                            }
                                        }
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
                            }

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.toggle(modelData)
                            }
                            }
                        }

                        EmptyState {
                            visible: catalogList.count === 0
                            anchors.centerIn: parent
                            width: parent.width - 30
                            glyph: "\uE721"
                            title: root.catalog.length === 0 ? tr("尚未加载到应用") : tr("没有匹配的应用")
                            hint: root.catalog.length === 0
                                  ? tr("已安装应用正在扫描，或点击左下角「浏览文件…」从系统窗口手动选择 .exe / .lnk。")
                                  : tr("换个关键词或切换上方筛选；也可以点击左下角「浏览文件…」手动添加。")
                        }
                    }
                }
            }

            // right: selected tray
            Rectangle {
                Layout.preferredWidth: 270
                Layout.fillHeight: true
                radius: 11
                color: Theme.bg
                border.width: 1
                border.color: Theme.border

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 12
                    spacing: 8

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6
                        Text {
                            text: tr("已选应用")
                            color: Theme.text
                            font.family: Theme.font
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: trf("{1} 个", root.selected.length)
                            color: root.selected.length ? Theme.accentHi : Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                    }

                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true

                        ListView {
                            id: selectedList
                            objectName: "appPickerSelectedList"
                            anchors.fill: parent
                            clip: true
                            visible: count > 0
                            spacing: 4
                            model: root.selected
                            boundsBehavior: Flickable.StopAtBounds
                            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                            delegate: Rectangle {
                            width: ListView.view.width
                            height: 42
                            radius: 8
                            color: Theme.row
                            border.width: 1
                            border.color: Theme.border

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 4
                                spacing: 6
                                AppIcon { path: modelData.path; size: 22 }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 0
                                    Text {
                                        Layout.fillWidth: true
                                        text: modelData.name
                                        color: Theme.text
                                        font.family: Theme.font
                                        font.pixelSize: 12
                                        elide: Text.ElideRight
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: modelData.path
                                        color: Theme.muted
                                        font.family: Theme.font
                                        font.pixelSize: 10
                                        elide: Text.ElideMiddle
                                    }
                                }
                                NpButton {
                                    objectName: "appPickerRemove"
                                    variant: "ghost"
                                    glyph: "\uE711"
                                    implicitWidth: 26
                                    implicitHeight: 26
                                    onClicked: root.removeAt(index)
                                }
                            }
                        }
                        }

                        Text {
                            visible: root.selected.length === 0
                            anchors.centerIn: parent
                            width: parent.width - 20
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.WordWrap
                            text: tr("还没有选择应用\n在左侧点击应用即可勾选，可多选")
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 11
                            lineHeight: 1.35
                        }
                    }
                }
            }
        }

        // ---------------- footer ----------------
        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            NpButton {
                objectName: "appPickerBrowse"
                glyph: "\uE8E5"
                text: tr("浏览文件…")
                fontSize: 12
                onClicked: {
                    var paths = backend.browseApps()
                    if (paths && paths.length) root.addCustom(paths)
                }
                ToolTip.visible: hovered
                ToolTip.delay: 400
                ToolTip.text: tr("打开 Windows 系统文件选择窗口，手动添加任意 .exe / .lnk")
            }

            Text {
                Layout.fillWidth: true
                text: root.targetIp.length === 0
                      ? tr("未检测到可用网卡，无法绑定")
                      : (root.selected.length
                         ? trf("将绑定 {1} 个应用（自动含关联进程）到 {2}", root.selected.length, root.targetName)
                         : tr("勾选左侧应用，或使用「浏览文件…」从系统窗口添加"))
                color: root.targetIp.length === 0 ? Theme.amber : Theme.muted
                font.family: Theme.font
                font.pixelSize: 11
                elide: Text.ElideRight
            }

            NpButton {
                objectName: "appPickerCancel"
                text: tr("取消")
                onClicked: root.close()
            }
            NpButton {
                objectName: "appPickerConfirm"
                variant: "primary"
                glyph: "\uE73E"
                text: root.selected.length
                      ? trf("确定绑定（{1}）", root.selected.length)
                      : tr("确定绑定")
                enabled: root.selected.length > 0 && root.targetIp.length > 0
                onClicked: root.bindSelected()
            }
        }
    }
}

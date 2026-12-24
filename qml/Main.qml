import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import "Theme.js" as Theme
import "components"
import "pages"

ApplicationWindow {
    id: appWindow
    width: 1290
    height: 830
    minimumWidth: 1100
    minimumHeight: 700
    visible: true
    title: tr("NetPicker · 应用分流与断网")
    color: Theme.bg
    font.family: Theme.font
    font.pixelSize: 13

    property var st: backend.state
    property int pageIndex: 0
    property bool quitting: false

    function tr(s) {
        return backend ? backend.i18n(s, backend.language) : s
    }
    function trf(s) {
        var r = tr(s)
        for (var i = 1; i < arguments.length; i++)
            r = r.replace("{" + i + "}", String(arguments[i]))
        return r
    }

    readonly property string pageTitle: [tr("应用分流"), tr("应用断网"), tr("设置")][pageIndex]
    readonly property string pageSubtitle: [
        tr("通过 WFP 驱动把指定应用及关联进程的流量强制绑定到所选网卡，掉线即阻断、绝不回退"),
        tr("把应用拖入断网列表，自动连同关联进程一并切断联网；也可从任意位置手动选择程序"),
        tr("启动行为、托盘驻留与内核引擎状态")
    ][pageIndex]

    Connections {
        target: backend

        function onShowWindowRequested() {
            appWindow.visible = true
            appWindow.raise()
            appWindow.requestActivate()
        }
        function onHideWindowRequested() {
            appWindow.visible = false
        }
        function onQuitRequested() {
            Qt.quit()
        }
        function onToastRequested(level, message) {
            appWindow.showToast(level, message)
        }
    }

    onClosing: function(close) {
        var action = backend.closeAction()
        if (action === "tray") {
            close.accepted = false
            appWindow.hide()
        } else if (action === "confirm") {
            close.accepted = false
            confirmPopup.open()
        } else {
            close.accepted = false
            if (appWindow.quitting) {
                Qt.quit()
            } else {
                appWindow.quitting = true
                backend.exitApp()
            }
        }
    }

    // ------------------------------------------------------------------
    // toast
    // ------------------------------------------------------------------
    Rectangle {
        id: toast
        z: 9000
        visible: toastTimer.running
        opacity: visible ? 1 : 0
        anchors.horizontalCenter: parent.horizontalCenter
        y: 18
        width: toastRow.implicitWidth + 36
        height: 42
        radius: 12
        color: "#17263a"
        border.width: 1
        border.color: toast.tone

        property string level: "info"
        property string message: ""
        readonly property color tone: level === "error" ? Theme.red
                                 : level === "success" ? Theme.green
                                 : level === "danger" ? Theme.amber : Theme.accentHi
        readonly property string glyph: level === "error" ? "\uE783"
                                       : level === "success" ? "\uE73E"
                                       : level === "danger" ? "\uE7BA" : "\uE946"

        Behavior on opacity { NumberAnimation { duration: 140 } }

        RowLayout {
            id: toastRow
            anchors.centerIn: parent
            spacing: 9
            Text {
                text: toast.glyph
                font.family: Theme.iconFont
                font.pixelSize: 14
                color: toast.tone
            }
            Text {
                text: toast.message
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 13
            }
        }

        Timer {
            id: toastTimer
            interval: 3200
            onTriggered: toast.visible = false
        }
    }

    function showToast(level, message) {
        toast.level = level || "info"
        toast.message = message || ""
        toastTimer.restart()
    }

    // ------------------------------------------------------------------
    // root layout
    // ------------------------------------------------------------------
    RowLayout {
        anchors.fill: parent
        spacing: 0

        // ================= sidebar =================
        Rectangle {
            Layout.preferredWidth: 226
            Layout.fillHeight: true
            color: Theme.sidebar

            Rectangle {
                anchors.right: parent.right
                width: 1
                height: parent.height
                color: Theme.border
            }

            ColumnLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 13
                anchors.topMargin: 20
                anchors.bottomMargin: 14
                spacing: 4

                RowLayout {
                    Layout.leftMargin: 6
                    Layout.bottomMargin: 16
                    spacing: 10

                    Item {
                        width: 38
                        height: 38
                        Image {
                            anchors.fill: parent
                            source: "../assets/logo.png"
                            sourceSize.width: 76
                            sourceSize.height: 76
                            fillMode: Image.PreserveAspectFit
                            smooth: true
                            mipmap: true
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0
                        Text {
                            Layout.fillWidth: true
                            text: "NetPicker"
                            color: Theme.text
                            font.family: Theme.font
                            font.pixelSize: 17
                            font.weight: Font.Bold
                            elide: Text.ElideRight
                        }
                        Text {
                            Layout.fillWidth: true
                            text: tr("WFP 应用分流与断网")
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 10
                            elide: Text.ElideRight
                        }
                    }
                }

                Text {
                    Layout.leftMargin: 10
                    Layout.topMargin: 2
                    Layout.bottomMargin: 4
                    text: tr("工作台")
                    color: Theme.muted
                    font.family: Theme.font
                    font.pixelSize: 11
                }

                NavItem {
                    Layout.fillWidth: true
                    glyph: "\uE774"
                    text: tr("应用分流")
                    active: appWindow.pageIndex === 0
                    badge: appWindow.st.counts ? appWindow.st.counts.split : 0
                    onClicked: appWindow.pageIndex = 0
                }
                NavItem {
                    Layout.fillWidth: true
                    glyph: "\uE72E"
                    text: tr("应用断网")
                    active: appWindow.pageIndex === 1
                    badge: appWindow.st.counts ? appWindow.st.counts.blocked : 0
                    onClicked: appWindow.pageIndex = 1
                }
                NavItem {
                    Layout.fillWidth: true
                    glyph: "\uE713"
                    text: tr("设置")
                    active: appWindow.pageIndex === 2
                    onClicked: appWindow.pageIndex = 2
                }

                Item { Layout.fillHeight: true }

                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 66
                    radius: 12
                    color: Theme.surface
                    border.width: 1
                    border.color: Theme.border

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 12
                        spacing: 4
                        RowLayout {
                            spacing: 7
                            Rectangle {
                                width: 8
                                height: 8
                                radius: 4
                                color: appWindow.st.active ? Theme.green
                                       : (appWindow.st.hasRules ? Theme.amber : Theme.muted)
                            }
                            Text {
                                text: appWindow.st.active ? tr("规则运行中")
                                      : (appWindow.st.hasRules ? tr("规则已暂停") : tr("等待配置"))
                                color: Theme.text
                                font.family: Theme.font
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                            }
                        }
                        Text {
                            text: trf("内核规则 {1} / {2}  ·  v{3}",
                                    appWindow.st.counts ? appWindow.st.counts.effective : 0,
                                    appWindow.st.counts ? appWindow.st.counts.max : 32,
                                    appWindow.st.version)
                            color: Theme.muted
                            font.family: Theme.font
                            font.pixelSize: 11
                        }
                    }
                }
            }
        }

        // ================= main area =================
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            color: Theme.bg

            ColumnLayout {
                anchors.fill: parent
                spacing: 0

                // top bar
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 76
                    color: Theme.bg

                    Rectangle {
                        anchors.bottom: parent.bottom
                        width: parent.width
                        height: 1
                        color: Theme.border
                    }

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 24
                        anchors.rightMargin: 24
                        spacing: 10

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Text {
                                text: appWindow.pageTitle
                                color: Theme.text
                                font.family: Theme.font
                                font.pixelSize: 21
                                font.weight: Font.Bold
                            }
                            Text {
                                text: appWindow.pageSubtitle
                                color: Theme.dim
                                font.family: Theme.font
                                font.pixelSize: 12
                                elide: Text.ElideRight
                                Layout.fillWidth: true
                            }
                        }

                        BusyIndicator {
                            visible: !!appWindow.st.busy
                            running: visible
                            implicitWidth: 22
                            implicitHeight: 22
                        }

                        NpButton {
                            visible: appWindow.pageIndex === 0
                            glyph: appWindow.st.active ? "\uE769" : "\uE768"
                            text: appWindow.st.active ? tr("暂停") : tr("启动")
                            onClicked: backend.toggleActive()
                        }
                        NpButton {
                            visible: appWindow.pageIndex === 1
                            glyph: "\uE72C"
                            text: tr("刷新")
                            onClicked: {
                                backend.refreshInventory()
                                backend.refreshNics()
                            }
                        }
                        NpButton {
                            visible: appWindow.pageIndex === 1
                            variant: "primary"
                            glyph: "\uE710"
                            text: tr("选择应用")
                            onClicked: backend.pickApps("block")
                        }
                    }
                }

                StackLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    currentIndex: appWindow.pageIndex
                    SplitPage {
                        onAddAppRequested: appPicker.openPicker()
                    }
                    BlockPage {}
                    SettingsPage {}
                }
            }
        }
    }

    AppPicker {
        id: appPicker
    }

    // ------------------------------------------------------------------
    // exit confirmation
    // ------------------------------------------------------------------
    Popup {
        id: confirmPopup
        modal: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: 430
        padding: 20
        closePolicy: Popup.CloseOnEscape

        background: Rectangle {
            radius: 14
            color: Theme.surfaceHi
            border.width: 1
            border.color: Theme.borderHi
        }

        contentItem: ColumnLayout {
            spacing: 12

            RowLayout {
                spacing: 10
                Rectangle {
                    width: 34
                    height: 34
                    radius: 10
                    color: Theme.rgba(Theme.amber, 0.15)
                    Text {
                        anchors.centerIn: parent
                        text: "\uE7BA"
                        font.family: Theme.iconFont
                        font.pixelSize: 16
                        color: Theme.amber
                    }
                }
                Text {
                    text: tr("退出并释放规则？")
                    color: Theme.text
                    font.family: Theme.font
                    font.pixelSize: 16
                    font.weight: Font.Bold
                }
            }

            Text {
                Layout.fillWidth: true
                text: tr("退出后 NetPicker 会清除内核中的全部分流与断网规则，并删除开机自动重放记录。已绑定应用的流量将恢复正常网络访问，托盘图标也会移除。")
                color: Theme.dim
                font.family: Theme.font
                font.pixelSize: 12
                wrapMode: Text.WordWrap
                lineHeight: 1.3
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 4
                spacing: 10
                Item { Layout.fillWidth: true }
                NpButton {
                    text: tr("取消")
                    onClicked: confirmPopup.close()
                }
                NpButton {
                    variant: "danger"
                    text: tr("退出并释放")
                    onClicked: {
                        confirmPopup.close()
                        appWindow.quitting = true
                        backend.exitApp()
                    }
                }
            }
        }
    }
}

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme
import "../components"

Item {
    id: page
    property var st: backend.state
    readonly property var drv: st.driver || ({ ok: false, version: 0, rulesLoaded: 0, packetsRewritten: 0, packetsBlocked: 0 })
    readonly property var stg: st.settings || ({ autostart: false, minimize_to_tray: false, tray_ok: false })

    function tr(s) {
        return backend ? backend.i18n(s, backend.language) : s
    }
    function trf(s) {
        var r = tr(s)
        for (var i = 1; i < arguments.length; i++)
            r = r.replace("{" + i + "}", String(arguments[i]))
        return r
    }

    component Metric: Rectangle {
        id: m
        property string value: ""
        property string label: ""
        property color valueColor: Theme.text
        Layout.fillWidth: true
        implicitHeight: 68
        radius: 10
        color: Theme.row
        border.width: 1
        border.color: Theme.border
        ColumnLayout {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 4
            anchors.rightMargin: 4
            spacing: 1
            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: m.value
                color: m.valueColor
                font.family: Theme.font
                font.pixelSize: 17
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: m.label
                color: Theme.muted
                font.family: Theme.font
                font.pixelSize: 10
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                lineHeight: 0.95
            }
        }
    }

    component SettingRow: Rectangle {
        id: rowRoot
        property string title: ""
        property string description: ""
        property bool badgeVisible: false
        property string badgeText: ""
        property bool checked: false
        signal toggled(bool checked)

        Layout.fillWidth: true
        implicitHeight: 64
        radius: 10
        color: Theme.row
        border.width: 1
        border.color: Theme.border

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            spacing: 12
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                RowLayout {
                    spacing: 8
                    Text {
                        text: rowRoot.title
                        color: Theme.text
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                    }
                    Chip {
                        visible: rowRoot.badgeVisible
                        text: rowRoot.badgeText
                        tone: Theme.amber
                    }
                }
                Text {
                    Layout.fillWidth: true
                    text: rowRoot.description
                    color: Theme.muted
                    font.family: Theme.font
                    font.pixelSize: 11
                    elide: Text.ElideRight
                }
            }
            NpSwitch {
                checked: rowRoot.checked
                onToggled: function(v) { rowRoot.toggled(v) }
            }
        }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 24
        anchors.rightMargin: 24
        anchors.topMargin: 16
        anchors.bottomMargin: 20
        spacing: 14

        // ---------------- general ----------------
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 14

            NpCard {
                Layout.fillWidth: true
                title: tr("常规设置")
                subtitle: tr("启动与窗口行为")
                icon: "\uE713"
                iconColor: Theme.accent

                SettingRow {
                    title: tr("开机自动启动")
                    description: tr("登录 Windows 后自动以最小化方式启动，并在托盘常驻")
                    checked: !!page.stg.autostart
                    onToggled: function(v) { backend.setAutostart(v) }
                }
                SettingRow {
                    title: tr("关闭窗口时最小化到托盘")
                    description: tr("关闭后继续在后台维持分流与断网规则；关闭此项时关闭窗口会退出并释放全部规则")
                    badgeVisible: !page.stg.tray_ok
                    badgeText: tr("托盘不可用")
                    checked: !!page.stg.minimize_to_tray
                    onToggled: function(v) { backend.setMinimizeToTray(v) }
                }
            }

            NpCard {
                Layout.fillWidth: true
                title: tr("界面语言")
                subtitle: tr("切换界面显示语言，立即生效并自动保存")
                icon: "\uE774"
                iconColor: Theme.cyan

                NpSelect {
                    objectName: "languageSelect"
                    Layout.fillWidth: true
                    options: backend.languages
                    currentValue: backend.language
                    onActivated: function(v) { backend.setLanguage(v) }
                }
            }

            NpCard {
                Layout.fillWidth: true
                Layout.fillHeight: true
                title: tr("关于 NetPicker")
                subtitle: trf("版本 {1}", st.version)
                icon: "\uE946"
                iconColor: Theme.cyan

                Text {
                    Layout.fillWidth: true
                    text: tr("NetPicker 基于 Windows 过滤平台（WFP）在驱动层实现按应用分流与断网：所选应用的流量强制从指定网卡发出，网卡断开、禁用或掉线时自动阻断，绝不回退到默认网络，也无需代理、VPN 或常驻守护进程。")
                    color: Theme.dim
                    font.family: Theme.font
                    font.pixelSize: 12
                    wrapMode: Text.WordWrap
                    lineHeight: 1.3
                }
                Text {
                    Layout.fillWidth: true
                    text: tr("应用断网通过内核流中止（FwpsFlowAbort）同时阻断新连接与已建立的连接。")
                    color: Theme.muted
                    font.family: Theme.font
                    font.pixelSize: 11
                    wrapMode: Text.WordWrap
                }
                Item { Layout.fillHeight: true }
            }
        }

        // ---------------- engine ----------------
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 14

            NpCard {
                Layout.fillWidth: true
                Layout.fillHeight: true
                title: tr("内核引擎状态")
                subtitle: tr("WFP 驱动与过滤服务")
                icon: "\uE945"
                iconColor: Theme.amber

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    Rectangle {
                        width: 10
                        height: 10
                        radius: 5
                        color: page.drv.ok ? Theme.green : Theme.red
                    }
                    Text {
                        Layout.fillWidth: true
                        text: page.drv.ok ? tr("驱动运行正常") : tr("驱动未就绪")
                        color: page.drv.ok ? Theme.green : Theme.red
                        font.family: Theme.font
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    NpButton {
                        variant: "ghost"
                        glyph: "\uE72C"
                        text: tr("刷新状态")
                        fontSize: 12
                        implicitHeight: 30
                        onClicked: backend.refreshStatus()
                    }
                }

                GridLayout {
                    Layout.fillWidth: true
                    columns: 4
                    columnSpacing: 10
                    rowSpacing: 8

                    Metric {
                        value: page.drv.ok ? "v" + page.drv.version : "—"
                        label: tr("驱动版本")
                    }
                    Metric {
                        value: String(Number(page.drv.rulesLoaded) || 0)
                        label: tr("已加载规则")
                    }
                    Metric {
                        value: String(Number(page.drv.packetsRewritten) || 0)
                        label: tr("重写数据包")
                    }
                    Metric {
                        value: String(Number(page.drv.packetsBlocked) || 0)
                        valueColor: Theme.red
                        label: tr("阻断数据包")
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 1
                    color: Theme.border
                }

                Text {
                    Layout.fillWidth: true
                    text: tr("分流规则通过 ALE 绑定重定向与出站包守卫实现强制走指定网卡；断网规则以零目标 + 流中止实现，覆盖 TCP 与 UDP（含 IPv4 / IPv6）。")
                    color: Theme.muted
                    font.family: Theme.font
                    font.pixelSize: 11
                    wrapMode: Text.WordWrap
                    lineHeight: 1.25
                }

                Item { Layout.fillHeight: true }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    NpButton {
                        Layout.fillWidth: true
                        variant: page.st.active ? "danger" : "primary"
                        glyph: page.st.active ? "\uE769" : "\uE768"
                        text: page.st.active ? tr("暂停全部规则") : tr("启动规则")
                        onClicked: backend.toggleActive()
                    }
                    NpButton {
                        variant: "ghost"
                        glyph: "\uE74D"
                        text: tr("退出并释放规则")
                        onClicked: backend.exitApp()
                    }
                }
            }
        }
    }
}

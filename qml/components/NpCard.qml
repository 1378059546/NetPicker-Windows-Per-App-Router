import QtQuick
import QtQuick.Layouts
import "../Theme.js" as Theme

Rectangle {
    id: root
    property string title: ""
    property string subtitle: ""
    property string icon: ""
    property color iconColor: Theme.accent
    default property alias content: body.data
    // Optional controls placed at the right side of the card header.
    property alias header: headerSlot.data

    color: Theme.surface
    radius: 14
    border.width: 1
    border.color: Theme.border
    readonly property int padTop: root.title.length > 0 ? 14 : 12
    readonly property int padBottom: 14
    // anchors margins are not part of a layout's implicit size; add the card's
    // own padding so implicit-height consumers (ColumnLayout) reserve enough.
    implicitHeight: outer.implicitHeight + padTop + padBottom
    implicitWidth: outer.implicitWidth + 32

    ColumnLayout {
        id: outer
        anchors.fill: parent
        anchors.leftMargin: 16
        anchors.rightMargin: 16
        anchors.topMargin: root.padTop
        anchors.bottomMargin: root.padBottom
        spacing: root.title.length ? 12 : 6

        RowLayout {
            Layout.fillWidth: true
            visible: root.title.length > 0
            spacing: 10

            Rectangle {
                visible: root.icon.length > 0
                width: 30
                height: 30
                radius: 9
                color: Theme.rgba(root.iconColor, 0.14)
                Text {
                    anchors.centerIn: parent
                    text: root.icon
                    font.family: Theme.iconFont
                    font.pixelSize: 14
                    color: root.iconColor
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                Text {
                    text: root.title
                    color: Theme.text
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                Text {
                    visible: root.subtitle.length > 0
                    text: root.subtitle
                    color: Theme.dim
                    font.pixelSize: 11
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
            }
            RowLayout {
                id: headerSlot
                Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                spacing: 8
            }
        }

        ColumnLayout {
            id: body
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 8
        }
    }
}


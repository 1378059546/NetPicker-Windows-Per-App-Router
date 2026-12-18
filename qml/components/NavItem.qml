import QtQuick
import QtQuick.Layouts
import "../Theme.js" as Theme

Rectangle {
    id: root
    property string glyph: ""
    property string text: ""
    property bool active: false
    property int badge: 0

    signal clicked()

    implicitHeight: 42
    radius: 9
    color: isActive ? "#16283d" : (hov.hovered ? "#121f2f" : "transparent")
    border.width: 1
    border.color: isActive ? "#23415f" : "transparent"

    property bool isActive: active

    HoverHandler { id: hov }

    Rectangle {
        visible: root.isActive
        width: 3
        height: 20
        radius: 2
        x: -1
        anchors.verticalCenter: parent.verticalCenter
        color: Theme.accent
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 12
        anchors.rightMargin: 12
        spacing: 10

        Text {
            text: root.glyph
            font.family: Theme.iconFont
            font.pixelSize: 15
            color: root.isActive ? Theme.accentHi : Theme.dim
        }
        Text {
            Layout.fillWidth: true
            text: root.text
            font.family: Theme.font
            font.pixelSize: 13
            font.weight: root.isActive ? Font.DemiBold : Font.Normal
            color: root.isActive ? Theme.text : Theme.dim
            elide: Text.ElideRight
        }
        Rectangle {
            visible: root.badge > 0
            implicitWidth: Math.max(20, badgeText.implicitWidth + 10)
            implicitHeight: 18
            radius: 9
            color: root.isActive ? Theme.accentDim : "#182435"
            Text {
                id: badgeText
                anchors.centerIn: parent
                text: root.badge
                font.family: Theme.font
                font.pixelSize: 10
                font.weight: Font.DemiBold
                color: root.isActive ? Theme.accentHi : Theme.muted
            }
        }
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }
}

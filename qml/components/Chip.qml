import QtQuick
import QtQuick.Layouts
import "../Theme.js" as Theme

Rectangle {
    id: root
    property string text: ""
    property color tone: Theme.accent

    implicitHeight: 22
    implicitWidth: label.implicitWidth + 16
    radius: 6
    color: Theme.rgba(tone, 0.13)
    border.width: 1
    border.color: Theme.rgba(tone, 0.28)

    Text {
        id: label
        anchors.centerIn: parent
        text: root.text
        color: root.tone
        font.family: Theme.font
        font.pixelSize: 11
        font.weight: Font.Medium
    }
}

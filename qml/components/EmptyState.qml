import QtQuick
import QtQuick.Layouts
import "../Theme.js" as Theme

ColumnLayout {
    id: root
    property string glyph: "\uE7B8"
    property string title: ""
    property string hint: ""
    property int hintMaxWidth: 340
    spacing: 8

    Rectangle {
        Layout.alignment: Qt.AlignHCenter
        width: 64
        height: 64
        radius: 20
        color: Theme.rowHover
        border.width: 1
        border.color: Theme.border
        Text {
            anchors.centerIn: parent
            text: root.glyph
            font.family: Theme.iconFont
            font.pixelSize: 26
            color: Theme.muted
        }
    }
    Text {
        Layout.alignment: Qt.AlignHCenter
        text: root.title
        color: Theme.dim
        font.family: Theme.font
        font.pixelSize: 14
        font.weight: Font.DemiBold
    }
    Text {
        Layout.alignment: Qt.AlignHCenter
        Layout.maximumWidth: root.hintMaxWidth
        text: root.hint
        color: Theme.muted
        font.family: Theme.font
        font.pixelSize: 12
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.WordWrap
    }
}

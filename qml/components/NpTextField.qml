import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

TextField {
    id: root
    property string prefixGlyph: ""

    implicitHeight: 36
    leftPadding: prefixGlyph.length ? 34 : 12
    rightPadding: 12
    color: Theme.text
    placeholderTextColor: Theme.muted
    selectionColor: Theme.accent
    selectedTextColor: "#ffffff"
    font.family: Theme.font
    font.pixelSize: 13
    verticalAlignment: TextInput.AlignVCenter

    background: Rectangle {
        radius: 8
        color: Theme.input
        border.width: 1
        border.color: root.activeFocus ? Theme.accent : Theme.border
    }

    Text {
        visible: root.prefixGlyph.length > 0
        anchors.left: parent.left
        anchors.leftMargin: 11
        anchors.verticalCenter: parent.verticalCenter
        text: root.prefixGlyph
        font.family: Theme.iconFont
        font.pixelSize: 13
        color: Theme.muted
    }
}

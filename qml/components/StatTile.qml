import QtQuick
import QtQuick.Layouts
import "../Theme.js" as Theme

Rectangle {
    id: root
    property string label: ""
    property string value: ""
    property string hint: ""
    property string glyph: ""
    property color tone: Theme.accent

    implicitHeight: 84
    radius: 14
    color: Theme.surface
    border.width: 1
    border.color: Theme.border

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 14
        anchors.rightMargin: 14
        spacing: 12

        Rectangle {
            width: 40
            height: 40
            radius: 12
            color: Theme.rgba(root.tone, 0.14)
            Text {
                anchors.centerIn: parent
                text: root.glyph
                font.family: Theme.iconFont
                font.pixelSize: 17
                color: root.tone
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0
            Text {
                text: root.label
                color: Theme.dim
                font.family: Theme.font
                font.pixelSize: 12
            }
            Text {
                text: root.value
                color: Theme.text
                font.family: Theme.font
                font.pixelSize: 21
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Text {
                visible: root.hint.length > 0
                text: root.hint
                color: Theme.muted
                font.family: Theme.font
                font.pixelSize: 11
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }
    }
}

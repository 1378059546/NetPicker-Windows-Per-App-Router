import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

// Custom on/off toggle: reliable dark styling without relying on native
// check-indicator assets.
Item {
    id: root
    property bool checked: false
    property string text: ""
    signal toggled(bool checked)

    implicitHeight: 24
    implicitWidth: row.implicitWidth

    RowLayout {
        id: row
        anchors.verticalCenter: parent.verticalCenter
        spacing: 10

        Rectangle {
            width: 40
            height: 22
            radius: 11
            color: root.checked ? Theme.accent : "#243445"
            border.width: root.checked ? 0 : 1
            border.color: Theme.borderHi
            Behavior on color { ColorAnimation { duration: 120 } }

            Rectangle {
                x: root.checked ? 20 : 2
                y: 2
                width: 18
                height: 18
                radius: 9
                color: "#ffffff"
                Behavior on x { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }
            }
        }
        Text {
            visible: root.text.length > 0
            text: root.text
            color: Theme.text
            font.family: Theme.font
            font.pixelSize: 13
        }
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: root.toggled(!root.checked)
    }
}

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

// Select with a fully controlled popup list.  options: [{ text, value }]
Item {
    id: root
    property var options: []
    property var currentValue: undefined
    signal activated(var value)

    function tr(s) {
        return backend ? backend.i18n(s, backend.language) : s
    }

    readonly property int currentIndex: {
        for (var i = 0; i < options.length; i++) {
            if (options[i].value === currentValue) return i
        }
        return -1
    }
    readonly property string currentText: currentIndex >= 0 ? options[currentIndex].text : ""

    implicitHeight: 36
    implicitWidth: 200

    Rectangle {
        id: box
        anchors.fill: parent
        radius: 8
        color: popup.visible ? "#17293d" : (hover.hovered ? "#18273a" : Theme.input)
        border.width: 1
        border.color: popup.visible || hover.hovered ? Theme.borderHi : Theme.border

        HoverHandler { id: hover }

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 12
            anchors.rightMargin: 10
            spacing: 8
            Text {
                Layout.fillWidth: true
                text: root.currentText.length ? root.currentText : tr("请选择")
                color: root.currentText.length ? Theme.text : Theme.muted
                font.family: Theme.font
                font.pixelSize: 13
                elide: Text.ElideRight
            }
            Text {
                text: "\uE70D"
                font.family: Theme.iconFont
                font.pixelSize: 10
                color: Theme.dim
            }
        }

        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            onClicked: popup.visible ? popup.close() : popup.open()
        }
    }

    Popup {
        id: popup
        y: box.height + 6
        width: box.width
        padding: 6
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Rectangle {
            radius: 10
            color: Theme.surfaceHi
            border.width: 1
            border.color: Theme.borderHi
        }
        contentItem: ListView {
            implicitHeight: Math.min(contentHeight, 300)
            clip: true
            spacing: 2
            model: root.options
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            delegate: Rectangle {
                width: ListView.view.width
                height: 34
                radius: 6
                color: index === root.currentIndex ? Theme.accentDim
                       : (itemHover.hovered ? Theme.rowHover : "transparent")
                HoverHandler { id: itemHover }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    x: 10
                    width: parent.width - 40
                    text: modelData.text
                    color: index === root.currentIndex ? Theme.accentHi : Theme.text
                    font.family: Theme.font
                    font.pixelSize: 13
                    elide: Text.ElideRight
                }
                Text {
                    visible: index === root.currentIndex
                    anchors.right: parent.right
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: "\uE73E"
                    font.family: Theme.iconFont
                    font.pixelSize: 11
                    color: Theme.accentHi
                }
                MouseArea {
                    anchors.fill: parent
                    onClicked: {
                        popup.close()
                        root.activated(modelData.value)
                    }
                }
            }
        }
    }
}

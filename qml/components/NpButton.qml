import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../Theme.js" as Theme

Button {
    id: root
    // default | primary | danger | ghost | link
    property string variant: "default"
    property string glyph: ""
    property int fontSize: 13
    property color fg: {
        if (variant === "primary" || variant === "danger") return "#ffffff"
        if (variant === "link") return Theme.accent
        return Theme.text
    }

    implicitHeight: 34
    implicitWidth: contentRow.implicitWidth + 28
    font.family: Theme.font
    font.pixelSize: fontSize
    hoverEnabled: true
    focusPolicy: Qt.NoFocus

    background: Rectangle {
        radius: 8
        color: {
            if (!root.enabled)
                return root.variant === "primary" ? "#24405f" : "transparent"
            if (root.variant === "primary")
                return root.down ? "#3a7fdc" : (root.hovered ? Theme.accentHi : Theme.accent)
            if (root.variant === "danger")
                return root.down ? "#c24a4a" : (root.hovered ? "#e25f5f" : "#7e3030")
            if (root.variant === "ghost" || root.variant === "link")
                return root.down ? "#1c2b3c" : (root.hovered ? "#162334" : "transparent")
            return root.down ? "#1e2e40" : (root.hovered ? "#192839" : "#142131")
        }
        border.width: (root.variant === "primary" || root.variant === "danger"
                       || root.variant === "ghost" || root.variant === "link") ? 0 : 1
        border.color: root.hovered ? Theme.borderHi : Theme.border
    }

    contentItem: Item {
        RowLayout {
            id: contentRow
            anchors.centerIn: parent
            spacing: 6
            Text {
                id: glyphText
                visible: root.glyph.length > 0
                text: root.glyph
                font.family: Theme.iconFont
                font.pixelSize: Math.max(10, root.fontSize - 1)
                color: root.fg
                opacity: root.enabled ? 1 : 0.5
            }
            Text {
                id: labelText
                visible: root.text.length > 0
                text: root.text
                color: root.fg
                font: root.font
                opacity: root.enabled ? 1 : 0.5
                elide: Text.ElideRight
                width: Math.min(implicitWidth, Math.max(0,
                    root.width - 28
                    - (root.glyph.length > 0 ? glyphText.implicitWidth + contentRow.spacing : 0)))
            }
        }
    }
}

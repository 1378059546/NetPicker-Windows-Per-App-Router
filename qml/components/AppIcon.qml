import QtQuick
import "../Theme.js" as Theme

Rectangle {
    id: root
    property string path: ""
    property int size: 36

    width: size
    height: size
    radius: Math.round(size * 0.24)

    readonly property string base: {
        var s = String(path || "")
        var i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"))
        var n = i >= 0 ? s.substring(i + 1) : s
        if (n.toLowerCase().endsWith(".exe")) n = n.substring(0, n.length - 4)
        return n
    }
    readonly property string letter: base.length ? base.charAt(0).toUpperCase() : "?"
    readonly property var palette: ["#4d9bff", "#35d39a", "#f5b942", "#a78bfa", "#3fd0e0", "#f66b6b"]
    readonly property color tint: {
        var h = 0
        for (var i = 0; i < base.length; i++) h = (h * 31 + base.charCodeAt(i)) & 0xffff
        return palette[h % palette.length]
    }
    readonly property var iconSource: path.length && backend ? backend.iconUrl(path) : ""

    color: img.status === Image.Ready ? "#1a2839" : Theme.rgba(tint, 0.16)
    border.width: 1
    border.color: Theme.rgba(tint, 0.3)

    Image {
        id: img
        anchors.fill: parent
        anchors.margins: Math.round(root.size * 0.14)
        source: root.iconSource
        sourceSize.width: 64
        sourceSize.height: 64
        fillMode: Image.PreserveAspectFit
        visible: status === Image.Ready
        smooth: true
        mipmap: true
    }
    Text {
        anchors.centerIn: parent
        visible: img.status !== Image.Ready
        text: root.letter
        font.family: Theme.font
        font.pixelSize: Math.round(root.size * 0.42)
        font.weight: Font.Bold
        color: root.tint
    }
}

.pragma library

// NetPicker dark palette — deep navy surfaces with a single azure accent.
var font = "Microsoft YaHei UI"
var iconFont = "Segoe Fluent Icons"

var bg = "#0a1018"
var sidebar = "#0c131d"
var surface = "#101a26"
var surfaceHi = "#142030"
var row = "#0e1824"
var rowHover = "#152436"
var input = "#0b1420"
var border = "#1c2c3d"
var borderHi = "#2b4057"
var text = "#e8f0f9"
var dim = "#93a7bc"
var muted = "#5d7389"

var accent = "#4d9bff"
var accentHi = "#6fb2ff"
var accentDim = "#1a3350"
var green = "#35d39a"
var amber = "#f5b942"
var red = "#f66b6b"
var purple = "#a78bfa"
var cyan = "#3fd0e0"

function rgba(c, a) {
    var h = ("" + c).replace("#", "")
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2]
    var r = parseInt(h.substring(0, 2), 16)
    var g = parseInt(h.substring(2, 4), 16)
    var b = parseInt(h.substring(4, 6), 16)
    return "rgba(" + r + "," + g + "," + b + "," + a + ")"
}

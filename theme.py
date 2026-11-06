"""NetPicker 主题常量：深色配色、字体、尺寸。"""

# ---- 基础配色（深色主题） ----
BG = "#14161a"              # 窗口背景
CARD_BG = "#1f232b"         # 卡片背景
CARD_BG_HOVER = "#252a33"   # 卡片悬停背景
CARD_BORDER = "#2e3540"     # 卡片边框
CARD_BORDER_HOVER = "#46536b"  # 卡片悬停边框
ACCENT = "#4f8cff"          # 主强调色（蓝）
DROP = "#2fe08a"            # 拖入高亮色（绿）
TEXT = "#e8eaed"            # 主文字
TEXT_DIM = "#98a1ad"        # 次要文字
TEXT_FAINT = "#5c6570"      # 弱提示文字
DANGER = "#ff6b6b"          # 错误提示色
TOOLTIP_BG = "#0f1115"      # 提示气泡背景

# ---- 自绘标题栏 ----
TITLEBAR_BG = "#14161a"     # 标题栏背景（与窗口背景一体化）
TITLEBAR_BTN_BG = "#14161a"      # 标题栏按钮默认背景
TITLEBAR_BTN_HOVER = "#2a3140"   # 标题栏按钮悬停背景
TITLEBAR_CLOSE_HOVER = "#e81123"  # 关闭按钮悬停背景（系统红）
TITLEBAR_H_PT = 30          # 标题栏高度（磅），按 tk scaling 换算像素

# ---- 启动通道徽标（背景色, 文字色）与标签 ----
ROUTE_BADGE = {
    "auto": ("#2e3540", "#98a1ad"),   # 中性
    "inject": ("#27406e", "#7aa9ff"), # 蓝（ForceBindIP 注入）
    "proxy": ("#1d4a3a", "#3ddc84"),  # 青/绿（本地 SOCKS5 代理）
}
ROUTE_LABEL = {"auto": "自动", "inject": "注入", "proxy": "代理"}

# ---- 网卡类型徽标（背景色, 文字色） ----
BADGE = {
    "wired": ("#2f6df0", "#eaf1ff"),
    "wifi": ("#1fa864", "#e7fff2"),
    "usb": ("#d9832f", "#fff4e5"),
    "virtual": ("#8b5cf6", "#f1eaff"),
    "other": ("#5a6270", "#e8eaed"),
}

# ---- 网卡类型中文标签 ----
KIND_LABEL = {
    "wired": "有线",
    "wifi": "Wi-Fi",
    "usb": "USB",
    "virtual": "虚拟",
    "other": "其他",
}

# ---- 字体 ----
FONT_FAMILY = "Segoe UI"
FONT_TITLE = (FONT_FAMILY, 16, "bold")
FONT_SUB = (FONT_FAMILY, 9)
FONT_STATUS = (FONT_FAMILY, 9)
FONT_NAME = (FONT_FAMILY, 12, "bold")
FONT_IP = (FONT_FAMILY, 22, "bold")
FONT_BADGE = (FONT_FAMILY, 8, "bold")
FONT_APP = (FONT_FAMILY, 8)
FONT_TINY = (FONT_FAMILY, 7)
FONT_BTN = (FONT_FAMILY, 9)
FONT_BTN_BIG = (FONT_FAMILY, 9, "bold")

# ---- 卡片几何尺寸 ----
CARD_W = 432        # 卡片宽度
GRID_COLS = 4       # 应用图标每行数量
CELL_W = 98         # 应用单元格宽
CELL_H = 84         # 应用单元格高
GRID_X0 = 22        # 应用区起始 X
GRID_Y0 = 118       # 应用区起始 Y
CARD_RADIUS = 16    # 卡片圆角半径

# ---- 监控视图 ----
RISK_COLOR = {
    "ok": "#3ddc84",
    "wrong_active": "#ff5252",
    "wrong_idle": "#ffb347",
    "unbound_default": "#8ea6c8",
    "unbound_off_default": "#ffb347",
    "udp_unverified": "#ffd54f",
    "cant_verify_no_ip": "#ffd54f",
    "cant_verify_admin": "#ffd54f",
    "not_running": "#5c6570",
    "loopback": "#5c6570",
    "recent": "#7c8797",
}

RISK_LABEL = {
    "ok": "正常",
    "wrong_active": "走错线",
    "wrong_idle": "疑似走错线",
    "unbound_default": "默认线路",
    "unbound_off_default": "未绑定·非默认线",
    "udp_unverified": "仅 UDP · 无法验证",
    "cant_verify_no_ip": "网卡无 IPv4",
    "cant_verify_admin": "无法验证",
    "not_running": "未运行",
    "loopback": "仅本机",
    "recent": "最近有活动",
}

# 空心状态点：表示"无法确认"，绝不用绿色
HOLLOW_RISK = {
    "udp_unverified", "cant_verify_no_ip", "cant_verify_admin",
    "unbound_default", "loopback", "not_running", "recent",
}

MON_ROW_H = 42       # 应用行高
MON_NIC_H = 104      # 网卡速率卡高度
FONT_MONO = ("Consolas", 9)
FONT_MON_BIG = (FONT_FAMILY, 15, "bold")


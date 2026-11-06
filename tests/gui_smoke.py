"""GUI 冒烟测试：真实创建主窗口，等待网卡枚举完成，断言渲染结果后自动退出。

断言：
  1. 窗口标题正确
  2. 卡片数量 == adapters.enumerate_adapters() 的结果数量
  3. 每张卡片完成绘制（画布元素 > 0）、尺寸 > 0
  4. 卡片网格排布不重叠
  5. "+" 按钮与 toast 不会同时出现（不重叠）
  6. 全过程中没有任何未捕获异常 / tkinter 回调异常

运行：C:\\Python312\\python.exe tests/gui_smoke.py
退出码 0 = 通过。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import tkinter as tk
import traceback
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import adapters  # noqa: E402
from app import NetPickerApp  # noqa: E402

READY_FLAG = Path(os.environ.get("NETPICKER_READY_FLAG") or (
    Path(tempfile.gettempdir()) / f"netpicker_gui_ready_{os.getpid()}.txt"))
RESULTS: list = []
ERRORS: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")


def run_smoke() -> int:
    app = NetPickerApp()

    # 捕获 tkinter 回调内异常（不会打印到 stderr 的那些）
    def _cb_exc(exc, val, tb):
        ERRORS.append("".join(traceback.format_exception(exc, val, tb)))

    app.report_callback_exception = _cb_exc

    deadline = time.time() + 15
    state = {"done": False}

    def wait_adapters() -> None:
        """等后台线程枚举完成（状态栏不再是"正在枚举网卡…"）。"""
        if time.time() > deadline:
            state["done"] = True
            verify(app)
            return
        if app.adapters or "正在枚举" not in app.status_var.get():
            state["done"] = True
            app.after(400, lambda: verify(app))
        else:
            app.after(200, wait_adapters)

    app.after(300, wait_adapters)

    def killer() -> None:
        if not state["done"]:
            print("[WARN] 等待枚举超时，强制结束")
        try:
            app.destroy()
        except Exception:
            pass

    app.after(int(os.environ.get("NETPICKER_MAX_WAIT_MS", "12000")), killer)
    app.mainloop()

    if ERRORS:
        for e in ERRORS:
            print("[FAIL] tkinter 回调异常:\n" + e)
        return 1
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n=== 冒烟结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过 ===")
    return 0 if (RESULTS and not failed and not ERRORS) else 1


def verify(app: "NetPickerApp") -> None:
    app.update_idletasks()
    app.update()

    check("窗口标题", app.title() == "NetPicker · 按网卡启动应用",
          repr(app.title()))

    expect = adapters.enumerate_adapters()
    check("卡片数 == adapters 枚举数",
          len(app.cards) == len(expect),
          f"cards={len(app.cards)} enumerate={len(expect)}")
    check("卡片数与内部 adapters 一致",
          len(app.cards) == len(app.adapters),
          f"{len(app.cards)} vs {len(app.adapters)}")

    # 卡片顺序 = 枚举顺序（已连接优先）
    order_ok = list(app.cards.keys()) == [a.id for a in app.adapters]
    check("卡片顺序与枚举顺序一致（已连接优先）", order_ok,
          f"{list(app.cards.keys())}")

    drawn = 0
    for aid, card in app.cards.items():
        n = len(card.find_all())
        if n > 0 and card.winfo_width() > 0 and card.winfo_height() > 0:
            drawn += 1
        else:
            print(f"   卡片 {aid} 元素={n} 尺寸={card.winfo_width()}x"
                  f"{card.winfo_height()}")
    check("所有卡片完成绘制且尺寸有效", drawn == len(app.cards),
          f"{drawn}/{len(app.cards)}")

    # 网格排布不重叠
    rects = []
    for card in app.cards.values():
        rects.append((card.winfo_x(), card.winfo_y(),
                      card.winfo_x() + card.winfo_width(),
                      card.winfo_y() + card.winfo_height()))
    overlap = []
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            a, b = rects[i], rects[j]
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                overlap.append((i, j))
    check("卡片布局无重叠", not overlap, f"重叠对={overlap} 矩形={rects}")

    # "+" 按钮存在；toast 期间隐藏（不重叠）
    if app.cards:
        card = next(iter(app.cards.values()))
        check("无 toast 时存在 ＋ 按钮", card._add_btn is not None)
        card.toast("冒烟测试提示", ok=True)
        app.update_idletasks()
        check("显示 toast 时隐藏 ＋ 按钮（避免重叠）",
              card._add_btn is None)
        card._clear_toast()
        app.update_idletasks()
        check("toast 结束后 ＋ 按钮恢复", card._add_btn is not None)

    # 状态栏
    status = app.status_var.get()
    check("状态栏已更新为统计信息",
          "正在枚举" not in status and "个网卡" in status, repr(status))

    # 窗口可见尺寸
    check("窗口已显示且尺寸合理",
          app.winfo_width() > 600 and app.winfo_height() > 400,
          f"{app.winfo_width()}x{app.winfo_height()}")

    # ---- 第 2 轮新增：启动分支（on_launch）行为断言 ----
    if app.cards:
        check_launch_branches(app, next(iter(app.cards.values())))

    # ---- 第 3 轮新增：自绘滚动条 ----
    check_scrollbar(app)

    READY_FLAG.write_text(
        f"title={app.title()}\ncards={len(app.cards)}\nstatus={status}\n",
        encoding="utf-8")
    print(f"[INFO] 就绪标记已写入 {READY_FLAG}，窗口将保持一段时间供截图")
    app.after(int(os.environ.get("NETPICKER_HOLD_MS", "8000")), app.destroy)


def pump(app, seconds: float, cond=None) -> bool:
    """短暂驱动事件循环，直到条件满足或超时。"""
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        if cond is not None and cond():
            return True
        time.sleep(0.05)
    return bool(cond()) if cond is not None else True


def check_launch_branches(app: "NetPickerApp", card) -> None:
    """第 2 轮新增：on_launch 的三条分支（空 IP / 旧配置 / workdir 透传）。"""
    import app as app_mod

    adapter = card.adapter
    calls: list = []

    class FakeProc:
        def poll(self):
            return 0

    def fake_launch(ip, exe, args, workdir=None):
        calls.append({"ip": ip, "exe": exe, "args": list(args or []),
                      "workdir": workdir})
        return FakeProc()

    entry = {"name": "测试程序", "exe_path": sys.executable, "args": []}

    # (a) 空 IP：必须提示且不得调用 launch_bound
    with mock.patch.object(app_mod, "current_ip_for", return_value=""), \
            mock.patch.object(app_mod, "launch_bound", side_effect=fake_launch):
        app.on_launch(adapter, entry, card, 0)
        pump(app, 2.0, cond=lambda: card._toast_text != "")
    check("空 IP：未调用 launch_bound", not calls, f"calls={calls}")
    expect_noip = (f"{adapter.name} 当前没有可用 IPv4，已拒绝启动——"
                   "若放任启动，流量会静默走默认线路")
    check("空 IP：UI 提示文案正确",
          card._toast_text == expect_noip,
          repr(card._toast_text))

    # (b) 旧版条目（无 workdir 键）：不得 KeyError，workdir 透传 None
    card._clear_toast()
    calls.clear()
    with mock.patch.object(app_mod, "current_ip_for",
                           return_value="192.168.9.9"), \
            mock.patch.object(app_mod, "launch_bound", side_effect=fake_launch):
        try:
            app.on_launch(adapter, entry, card, 0)
        except KeyError as exc:  # pragma: no cover - 失败即暴露
            ERRORS.append(f"旧条目启动抛 KeyError: {exc!r}")
        pump(app, 2.0, cond=lambda: calls and "已通过" in card._toast_text)
    check("旧条目（无 workdir 键）成功启动，无 KeyError", len(calls) == 1,
          f"calls={calls}")
    check("旧条目 workdir 透传为 None",
          bool(calls) and calls[0]["workdir"] is None,
          repr(calls[0] if calls else None))
    check("旧条目启动后给出成功 toast",
          "已通过 注入 启动" in card._toast_text
          and f"出口 {adapter.name}" in card._toast_text,
          repr(card._toast_text))

    # (c) 新条目：workdir 与 args 原样透传
    card._clear_toast()
    calls.clear()
    entry_wd = {"name": "带工作目录", "exe_path": sys.executable,
                "args": ["-V"], "workdir": r"C:\Windows"}
    with mock.patch.object(app_mod, "current_ip_for",
                           return_value="192.168.9.10"), \
            mock.patch.object(app_mod, "launch_bound", side_effect=fake_launch):
        app.on_launch(adapter, entry_wd, card, 0)
        pump(app, 2.0, cond=lambda: bool(calls))
    ok = bool(calls) and calls[0]["workdir"].rstrip("\\").lower() == r"c:\windows"
    check("新条目 workdir 原样透传到 launch_bound", ok,
          repr(calls[0] if calls else None))
    check("新条目 args 原样透传",
          bool(calls) and calls[0]["args"] == ["-V"],
          repr(calls[0]["args"] if calls else None))


def check_scrollbar(app) -> None:
    """第 3 轮：自绘 SlimScrollbar 的挂载、同步与交互。"""
    from types import SimpleNamespace

    from app import SlimScrollbar

    body = app.body_canvas.master
    sbs = [w for w in body.winfo_children() if isinstance(w, SlimScrollbar)]
    check("自绘滚动条已挂载（非原生 tk.Scrollbar）", len(sbs) == 1,
          f"found={sbs}")
    natives = [w for w in body.winfo_children()
               if isinstance(w, tk.Scrollbar)]
    check("body 中不存在原生 tk.Scrollbar", not natives, f"{natives}")
    if not sbs:
        return
    sb = sbs[0]

    # 缩小窗口强制出现可滚动内容（卡片变单列、内容高度超出视口）
    app.geometry("760x520")
    app.update_idletasks()
    app.update()
    pump(app, 1.0)

    check("滚动条宽度为细条（<=14px）", sb.winfo_width() <= 14,
          f"width={sb.winfo_width()}")
    check("内容可滚动（yview 上限 <1）", sb._last < 0.999,
          f"first={sb._first:.3f} last={sb._last:.3f}")
    check("thumb 已绘制", len(sb.find_all()) >= 1,
          f"items={len(sb.find_all())}")

    # 1) 程序化翻页 → 画布与 thumb 同步
    before = app.body_canvas.yview()
    app.body_canvas.yview_scroll(1, "pages")
    app.update_idletasks()
    after = app.body_canvas.yview()
    check("翻页滚动生效", after[0] > before[0], f"{before} -> {after}")
    check("滚动条 thumb 与画布同步",
          abs(sb._first - after[0]) < 0.02 and abs(sb._last - after[1]) < 0.02,
          f"thumb=({sb._first:.3f},{sb._last:.3f}) yview={after}")

    # 2) 滚轮（bind_all 链路）
    app.body_canvas.yview_moveto(0.0)
    app.update_idletasks()
    before = app.body_canvas.yview()
    app.body_canvas.event_generate("<MouseWheel>", delta=-120, x=50, y=50)
    app.update()
    check("滚轮滚动生效", app.body_canvas.yview()[0] > before[0],
          f"{before} -> {app.body_canvas.yview()}")

    # 3) 拖拽 thumb
    app.body_canvas.yview_moveto(0.0)
    app.update_idletasks()
    h = max(sb.winfo_height(), 1)
    sb._on_press(SimpleNamespace(y=sb._first * h + 2))
    check("按下 thumb 进入拖拽态", sb._dragging is True)
    sb._on_drag(SimpleNamespace(y=h * 0.5))
    app.update_idletasks()
    moved = app.body_canvas.yview()[0] > 0.0
    check("拖拽 thumb 使画布滚动", moved,
          f"yview={app.body_canvas.yview()}")
    sb._on_release(SimpleNamespace(y=h * 0.5))
    check("松开后退出拖拽态", sb._dragging is False)

    # 4) 点击 trough 翻页
    app.body_canvas.yview_moveto(0.0)
    app.update_idletasks()
    before = app.body_canvas.yview()
    sb._on_press(SimpleNamespace(y=h - 2))  # 点在 thumb 下方
    check("点击 trough 触发翻页",
          app.body_canvas.yview()[0] > before[0],
          f"{before} -> {app.body_canvas.yview()}")
    sb._on_release(SimpleNamespace(y=h - 2))

    # 5) 自动隐藏：放大窗口让内容真正放得下 → 画布回调 set(0,1) → pack_forget
    app.geometry("980x780")
    app.update_idletasks()
    app.update()
    pump(app, 1.2, cond=lambda: sb.winfo_manager() == "")
    check("内容放得下时滚动条自动隐藏（pack_forget）",
          sb.winfo_manager() == "",
          f"manager={sb.winfo_manager()!r} "
          f"yview={tuple(round(v, 3) for v in app.body_canvas.yview())}")
    check("隐藏时 yview 覆盖全部内容",
          app.body_canvas.yview()[1] >= 0.999,
          f"yview={tuple(round(v, 3) for v in app.body_canvas.yview())}")

    # 缩回窗口 → 内容重新放不下 → 滚动条自动恢复显示
    app.geometry("760x520")
    app.update_idletasks()
    app.update()
    pump(app, 1.2, cond=lambda: sb.winfo_manager() != "")
    check("内容放不下时滚动条自动恢复显示",
          sb.winfo_manager() != "" and sb.winfo_ismapped(),
          f"manager={sb.winfo_manager()!r}")

    # 复位，避免影响后续截图
    app.body_canvas.yview_moveto(0.0)
    app.geometry("980x700")
    app.update_idletasks()
    app.update()
    pump(app, 0.5)


if __name__ == "__main__":
    try:
        sys.exit(run_smoke())
    except Exception:
        traceback.print_exc()
        sys.exit(2)

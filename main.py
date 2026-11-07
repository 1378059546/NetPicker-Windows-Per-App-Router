"""NetPicker 入口：直接运行本文件即可启动 GUI。"""
import faulthandler
import os
import sys
import tempfile
import time
import traceback

CRASH_LOG = os.path.join(tempfile.gettempdir(), "netpicker-crash.log")


def _enable_crash_log() -> None:
    """开启原生崩溃栈记录：pythonw 下访问违例/段错误也留下证据。

    faulthandler 只写原生栈（不含 Python 异常，那些照常走 traceback），
    追加模式，避免覆盖历史崩溃。

    ⚠ 能力边界（别指望它抓 fail-fast）：
      * faulthandler 挂在信号/SEH 异常处理链上，只能抓 AV（0xC0000005）、
        段错误这类「进程还能执行异常处理器」的崩溃。
      * fail-fast（__fastfail / 栈保护 / 堆检测触发，退出码 0xC0000409，
        之前拖动窗口那种 BEX64 就是它）**绕过 SEH 和所有 Python 信号处理
        器**，直接终止进程：本日志里一个字都不会留下，Windows 事件日志
        的 Application 1000/1001 通常也没有对应记录（只有 1001 的
        WER 报告有时可见）。所以「日志里没有栈」不等于「不是崩溃」。
      * 要兜底 fail-fast，必须让 WER 落 MiniDump，改注册表
        HKLM\\SOFTWARE\\Microsoft\\Windows\\Windows Error Reporting\\LocalDumps
        （DumpFolder / DumpType=2），拿到 .dmp 后用 WinDbg/VS 打开看
        原生栈。那是系统级配置，程序内不做，避免污染用户机器。
    """
    try:
        log = open(CRASH_LOG, "a", encoding="utf-8", errors="replace")
        faulthandler.enable(file=log, all_threads=True)
        log.write(f"\n===== NetPicker start {time.strftime('%Y-%m-%d %H:%M:%S')}"
                  f" | python {sys.version.split()[0]} | pid {os.getpid()}"
                  f" | exe {sys.executable} =====\n")
        log.flush()
    except Exception:
        pass


def main() -> int:
    _enable_crash_log()

    # DPI 感知：高分屏下文字更清晰
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    try:
        from app import NetPickerApp
    except ImportError as exc:
        print(f"缺少依赖：{exc}")
        print("请先安装：pip install tkinterdnd2 psutil pywin32 pillow")
        try:
            input("按回车退出...")
        except Exception:
            pass
        return 1

    try:
        NetPickerApp().mainloop()
        return 0
    except Exception:
        traceback.print_exc()
        try:
            from tkinter import messagebox
            messagebox.showerror("NetPicker 启动失败", traceback.format_exc())
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())

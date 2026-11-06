"""NetPicker 入口：直接运行本文件即可启动 GUI。"""
import sys
import traceback


def main() -> int:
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

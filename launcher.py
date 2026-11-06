"""启动模块：解析 .lnk 快捷方式、判断 PE 位数、经 ForceBindIP 启动应用。"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# ForceBindIP 组件目录（开发态：项目根下 assets/）
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
FORCEBIND32 = ASSETS_DIR / "ForceBindIP.exe"
FORCEBIND64 = ASSETS_DIR / "ForceBindIP64.exe"


class LauncherError(Exception):
    """启动失败时抛出，携带面向用户的提示信息。"""


def _split_args(args_str: str) -> list:
    """把快捷方式中的参数字符串拆为参数列表。"""
    if not args_str or not args_str.strip():
        return []
    try:
        return shlex.split(args_str)
    except ValueError:
        return args_str.split()


def resolve_shortcut(lnk_path: Path) -> tuple:
    """解析 .lnk 快捷方式，返回 (真实exe路径, 参数列表, 工作目录)。

    优先使用 pywin32 COM (WScript.Shell)，失败时回退 PowerShell 一行命令。
    """
    exe, args_str, workdir = "", "", ""
    try:
        import pythoncom  # noqa: import inside function, pywin32 可选依赖
        import win32com.client

        pythoncom.CoInitialize()
        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortCut(str(lnk_path))
        exe = shortcut.Targetpath or ""
        args_str = shortcut.Arguments or ""
        workdir = shortcut.WorkingDirectory or ""
    except Exception:
        ps_path = str(lnk_path).replace("'", "''")
        cmd = (
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{ps_path}');"
            "Write-Output $s.TargetPath; Write-Output $s.Arguments;"
            "Write-Output $s.WorkingDirectory"
        )
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=8,
                creationflags=CREATE_NO_WINDOW,
            )
            lines = [line.strip() for line in out.stdout.splitlines() if line.strip()]
            if len(lines) >= 1:
                exe = lines[0]
            if len(lines) >= 2:
                args_str = lines[1]
            if len(lines) >= 3:
                workdir = lines[2]
        except Exception:
            pass
    # workdir 兜底：优先 exe 所在目录，exe 也没拿到时才用 lnk 所在目录
    fallback_dir = str(Path(exe).parent) if exe else str(lnk_path.parent)
    return exe, _split_args(args_str), workdir or fallback_dir


def get_bitness(exe_path: Path) -> int:
    """读取 PE 头判断 exe 是 32 位还是 64 位（0x8664→64 / 0x014C→32）。"""
    try:
        with open(exe_path, "rb") as f:
            f.seek(0x3C)
            pe_offset = int.from_bytes(f.read(4), "little")
            if pe_offset <= 0:
                raise ValueError("无效的 PE 偏移")
            f.seek(pe_offset)
            if f.read(4) != b"PE\x00\x00":
                raise ValueError("缺少 PE 签名")
            machine = int.from_bytes(f.read(2), "little")
        if machine == 0x014C:
            return 32
        # 0x8664 = x64, 0xAA64 = ARM64，其余按 64 位处理
        return 64
    except LauncherError:
        raise
    except Exception as exc:
        raise LauncherError(f"无法识别程序架构（{Path(exe_path).name}）：{exc}")


def launch_bound(ip: str, exe_path: str, args: list,
                 workdir: str | None = None) -> subprocess.Popen:
    """用 ForceBindIP 把目标程序绑定到指定网卡 IP 启动。

    目标 64 位 → ForceBindIP64.exe；32 位 → ForceBindIP.exe。
    workdir 为快捷方式解析出的工作目录；不存在或未提供时回退为
    目标 exe 所在目录。返回 ForceBindIP 包装进程的 Popen；
    失败抛 LauncherError。
    """
    target = Path(exe_path)
    if not target.is_file():
        raise LauncherError(f"找不到目标程序：{exe_path}")

    fbi = FORCEBIND64 if get_bitness(target) == 64 else FORCEBIND32
    if not fbi.is_file():
        raise LauncherError(f"未找到 ForceBindIP 组件：\n{fbi}\n请确认项目 assets 目录完整。")

    cwd = workdir if workdir and os.path.isdir(workdir) else str(target.parent)
    cmd = [str(fbi), ip, str(target)] + list(args or [])
    try:
        return subprocess.Popen(
            cmd,
            cwd=cwd,
            creationflags=CREATE_NO_WINDOW,
        )
    except OSError as exc:
        raise LauncherError(
            f"ForceBindIP 启动失败：{exc}\n可尝试以管理员身份运行 NetPicker。"
        )

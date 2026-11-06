"""启动模块：解析 .lnk 快捷方式、判断 PE 位数、经 ForceBindIP 启动应用。

双通道启动：
- inject 通道：ForceBindIP 注入，适合单进程应用（launch_bound）
- proxy 通道：本地 SOCKS5 中继 + --proxy-server 启动参数，适合
  Chromium 系多进程应用（launch_proxied；多进程注入不可行，见 relay.py）
- detect_route_mode / explain_route_mode 判定走哪条通道并给出理由
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from relay import EgressUnavailable, SocksRelay, is_local_ipv4

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# ForceBindIP 组件目录（开发态：项目根下 assets/）
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
FORCEBIND32 = ASSETS_DIR / "ForceBindIP.exe"
FORCEBIND64 = ASSETS_DIR / "ForceBindIP64.exe"

# Chromium 系特征文件。chrome_elf.dll / chrome_100_percent.pak 是
# Chromium 专属，在 exe 同目录即可采信；icudtl.dat 太通用（Windows
# System32 也自带），仅在版本号命名的子目录（Chromium 安装布局）中采信。
CHROMIUM_EXE_DIR_MARKERS = ("chrome_elf.dll", "chrome_100_percent.pak")
CHROMIUM_SUBDIR_MARKERS = ("chrome_elf.dll", "icudtl.dat",
                           "chrome_100_percent.pak")
_VERSION_DIR_RE = re.compile(r"^\d+(\.\d+)+$")


class LauncherError(Exception):
    """启动失败时抛出，携带面向用户的提示信息。"""


@dataclass
class LaunchHandle:
    """统一启动句柄：两种通道共用。

    mode: "proxy"（本地 SOCKS5 中继）或 "inject"（ForceBindIP 注入）
    relay: 代理通道才有；stop() 由 launcher 自动在子进程退出后调用，
    但应用退出时应显式调用 stop_all 提前关停。
    """
    mode: str
    proc: subprocess.Popen
    relay: SocksRelay | None = None
    port: int = 0
    note: str = ""
    _watchdog_started: bool = field(default=False, repr=False)

    @property
    def pid(self) -> int:
        return self.proc.pid

    def stop(self) -> None:
        """关停代理通道（幂等）；不杀子进程本身。"""
        if self.relay is not None:
            self.relay.stop()


def _version_fields(exe_path: Path) -> tuple:
    """返回 (company, product)，获取失败时为空串。

    优先 pywin32（快），失败回退 PowerShell 查询。
    """
    for fn in (_verinfo_win32, _verinfo_ps):
        try:
            result = fn(exe_path)
            if result:
                return result
        except Exception:
            continue
    return "", ""


def _verinfo_win32(exe_path: Path) -> tuple:
    import win32api

    info = win32api.GetFileVersionInfo(str(exe_path), "\\")
    company = product = ""
    try:
        for lang, codepage in info["Translated"]:
            base = "\\StringFileInfo\\%04X%04X\\" % (lang, codepage)
            company = win32api.GetFileVersionInfo(
                str(exe_path), base + "CompanyName") or ""
            product = win32api.GetFileVersionInfo(
                str(exe_path), base + "ProductName") or ""
            if company or product:
                break
    except (KeyError, IndexError):
        pass
    return str(company), str(product)


def _verinfo_ps(exe_path: Path) -> tuple:
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "$v=(Get-Item -LiteralPath '%s').VersionInfo;"
         "Write-Output $v.CompanyName; Write-Output $v.ProductName"
         % str(exe_path).replace("'", "''")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=8, creationflags=CREATE_NO_WINDOW,
    )
    lines = [ln.strip() for ln in out.stdout.splitlines()]
    company = lines[0] if len(lines) > 0 else ""
    product = lines[1] if len(lines) > 1 else ""
    return company, product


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


# ---- 双通道：Chromium 判定与代理启动 ------------------------------------

def explain_route_mode(exe_path) -> tuple:
    """判定目标程序走哪条通道，返回 (mode, reason)。

    - "proxy"：Chromium 系（多进程 NetworkService，注入不可行）→ 本地
      SOCKS5 代理通道。判定优先级：目录特征文件（chrome_elf.dll /
      icudtl.dat / chrome_100_percent.pak）> 版本信息。
    - "inject"：其余程序 → ForceBindIP 注入通道。
    """
    target = Path(exe_path)
    parent = target.parent
    reason = None
    try:
        if parent.is_dir():
            for marker in CHROMIUM_EXE_DIR_MARKERS:
                if (parent / marker).is_file():
                    reason = f"检测到 Chromium 特征文件 {marker}"
                    break
            if reason is None:
                for sub in parent.iterdir():
                    if not sub.is_dir() or not _VERSION_DIR_RE.match(sub.name):
                        continue
                    for marker in CHROMIUM_SUBDIR_MARKERS:
                        if (sub / marker).is_file():
                            reason = (f"检测到 Chromium 特征文件 "
                                      f"{sub.name}/{marker}")
                            break
                    if reason:
                        break
    except OSError:
        pass
    if reason:
        return ("proxy", reason + "，多进程应用改用本地代理通道")
    company, product = _version_fields(target)
    lowered = f"{company}\n{product}".lower()
    if (("microsoft" in lowered or "google" in lowered)
            and ("chrome" in lowered or "edge" in lowered)):
        return ("proxy", f"版本信息（{company} / {product}）表明是 "
                f"Chromium 系浏览器，改用本地代理通道")
    return ("inject", "未检测到 Chromium 特征，使用 ForceBindIP 注入通道")


def detect_route_mode(exe_path) -> str:
    """判定通道："proxy"（本地代理）或 "inject"（ForceBindIP）。"""
    return explain_route_mode(exe_path)[0]


def _check_proxy_args(args: list) -> str | None:
    """检查用户参数与代理通道的冲突，返回冲突原因（无冲突返回 None）。"""
    for arg in args or []:
        text = arg if isinstance(arg, str) else str(arg)
        if text.startswith("--proxy-server") or text.startswith(
                "--no-proxy-server"):
            return f"用户参数已包含 {text.split('=')[0]}，为不改变原行为回退注入通道"
    return None


def launch_proxied(ip: str, exe_path: str, args: list,
                   workdir: str | None = None) -> LaunchHandle:
    """经本地 SOCKS5 中继启动 Chromium 系应用（代理通道）。

    启动 SocksRelay(ip) 并为子进程追加 --proxy-server 等参数；子进程
    退出后由守护线程自动 relay.stop()。出口 IP 不在本机网卡时抛
    EgressUnavailable（第一道闸：网卡不存在直接失败）。用户已自带
    --proxy-server / --no-proxy-server 时不覆盖，回退注入通道。
    """
    target = Path(exe_path)
    if not target.is_file():
        raise LauncherError(f"找不到目标程序：{exe_path}")

    conflict = _check_proxy_args(args)
    if conflict:
        proc = launch_bound(ip, exe_path, args, workdir=workdir)
        return LaunchHandle(mode="inject", proc=proc, note=conflict)

    if not is_local_ipv4(ip):
        raise EgressUnavailable(
            f"出口 IP {ip} 不属于本机任何网卡，无法启动（网卡可能已断开）")

    relay = SocksRelay(ip)
    port = relay.start()

    extra = [
        f"--proxy-server=socks5://127.0.0.1:{port}",
        "--proxy-bypass-list=<-loopback>",
    ]
    if not any(str(a).startswith("--disable-quic") for a in args or []):
        extra.append("--disable-quic")
    cmd = [str(target)] + list(args or []) + extra

    cwd = workdir if workdir and os.path.isdir(workdir) else str(target.parent)
    try:
        proc = subprocess.Popen(cmd, cwd=cwd)
    except OSError as exc:
        relay.stop()
        raise LauncherError(f"代理通道启动失败：{exc}") from exc

    handle = LaunchHandle(mode="proxy", proc=proc, relay=relay, port=port)

    def _watchdog():
        try:
            proc.wait()
        except Exception:
            pass
        relay.stop()

    threading.Thread(target=_watchdog, daemon=True,
                     name=f"relay-watchdog-{proc.pid}").start()
    return handle

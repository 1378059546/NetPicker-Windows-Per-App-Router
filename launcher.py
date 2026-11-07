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
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from relay import EgressUnavailable, SocksRelay, is_local_ipv4

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# 代理通道的独立配置目录根：每个（应用, 网卡）一套，避免与用户日常
# profile 共用而触发 Chromium 的单实例命令行转发（转发后 --proxy-server
# 被整包丢弃，实测确认）。
PROFILE_ROOT = (Path(os.environ.get("LOCALAPPDATA") or Path.home())
                / "NetPicker" / "profiles")

# 活跃代理端口 → (应用 exe 小写, 源 IP)。监控线程按端口把中继连接归给
# 绑定应用；端口释放后立即移除。
_RELAY_REGISTRY: dict = {}

_ILLEGAL_NAME_RE = re.compile(r"[^0-9a-z._-]+")

# ForceBindIP 组件目录（开发态：项目根下 assets/）
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
FORCEBIND32 = ASSETS_DIR / "ForceBindIP.exe"
FORCEBIND64 = ASSETS_DIR / "ForceBindIP64.exe"

# 代理通道强制独立浏览器配置目录，绕开 Chromium 单实例转发（见 PROFILE_ROOT）。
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
    relay: 代理通道才有；子进程退出后由内嵌 watchdog 自动 stop()，
    NetPicker 退出时由 stop_all()/_on_close 显式关停。stop() 只关代理，
    不结束目标进程——收进程树走 terminate_tree()。
    """
    mode: str
    proc: subprocess.Popen
    relay: SocksRelay | None = None
    port: int = 0
    note: str = ""
    app_exe: str = ""                 # 目标 exe 绝对路径（英文名供监控归因）
    profile_dir: Path | None = None   # 代理通道的独立配置目录
    profile_created: bool = False     # 本次启动是否新建了该目录
    source_ip: str = ""               # 中继出口网卡 IP
    _watchdog_started: bool = field(default=False, repr=False)

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def exe_path(self) -> str:
        """兼容旧调用方的别名，等同 app_exe。"""
        return self.app_exe

    @property
    def profile(self) -> str:
        """兼容旧调用方的别名：配置目录的字符串形式，无则空串。"""
        return str(self.profile_dir) if self.profile_dir is not None else ""

    def alive(self) -> bool:
        """启动出来的进程是否还活着（不代表它仍是有效的前台实例）。"""
        return self.proc.poll() is None

    def stop(self) -> None:
        """关停代理通道（幂等）；不结束目标进程。"""
        if self.relay is not None:
            self.relay.stop()
        if self.port:
            _RELAY_REGISTRY.pop(self.port, None)

    def terminate_tree(self) -> int:
        """结束该次启动的进程树，返回被处理的进程数。"""
        return kill_tree(self.proc.pid)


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


# ---- 独立浏览器配置目录 ------------------------------------------------

def _profile_path(exe_path, iface_id: str = "") -> Path:
    """纯路径计算（不落盘）：<exe stem>-<iface 前 8 位>。"""
    stem = Path(str(exe_path)).stem.lower()
    stem = _ILLEGAL_NAME_RE.sub("-", stem).strip("-._") or "app"
    suffix = re.sub(r"[^0-9a-zA-Z]", "", iface_id or "")[:8].lower()
    return PROFILE_ROOT / (f"{stem}-{suffix}" if suffix else stem)


def profile_dir_for(exe_path, iface_id: str = "") -> Path:
    """返回该应用/网卡专用的配置目录，不存在则创建。"""
    path = _profile_path(exe_path, iface_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _has_user_data_dir(args: list) -> bool:
    return any(str(a).startswith("--user-data-dir") for a in args or [])


# ---- 中继登记表（监控归因用） ------------------------------------------

def relay_map() -> dict:
    """返回当前活跃代理端口的快照；监控线程按此把中继连接归给绑定应用。"""
    return dict(_RELAY_REGISTRY)


# ---- relay / 启动句柄登记表 --------------------------------------------
# 作用：①同一应用只允许一个存活代理实例（堵住 stub 连点与 relay 泄漏）；
# ②窗口关闭时一次性停掉所有中继，不留监听端口。

_REGISTRY_LOCK = threading.Lock()
_REGISTRY: dict = {}          # pid → LaunchHandle


def register_handle(handle: LaunchHandle) -> None:
    with _REGISTRY_LOCK:
        _REGISTRY[handle.pid] = handle


def unregister_handle(handle: LaunchHandle) -> None:
    with _REGISTRY_LOCK:
        _REGISTRY.pop(handle.pid, None)


def active_handles() -> list:
    """当前登记表快照（已退出的同类实例会被顺手清理）。"""
    with _REGISTRY_LOCK:
        dead = [pid for pid, h in _REGISTRY.items()
                if h.proc.poll() is not None]
        for pid in dead:
            _REGISTRY.pop(pid, None)
        return list(_REGISTRY.values())


def find_active(exe_path) -> LaunchHandle | None:
    """按 exe 路径找存活的代理实例（大小写不敏感）。"""
    key = str(exe_path or "").lower()
    for handle in active_handles():
        if handle.exe_path.lower() == key:
            return handle
    return None


def stop_all() -> None:
    """停掉登记表里所有中继（不杀进程本身），并清空登记。"""
    with _REGISTRY_LOCK:
        handles = list(_REGISTRY.values())
        _REGISTRY.clear()
    for handle in handles:
        try:
            handle.stop()
        except Exception:
            pass


# ---- 启动自检 ----------------------------------------------------------

def _cmdline_has_proxy(cmdline: str, port: int) -> bool:
    """进程命令行是否带本 relay 的 proxy 参数（兼容带引号写法）。"""
    return ("--proxy-server" in cmdline
            and f"socks5://127.0.0.1:{port}" in cmdline)


def _verify_launch(handle: LaunchHandle, timeout: float = 3.0) -> tuple:
    """校验代理参数是否真的作用到了浏览器进程树。

    返回 (ok, reason)。判定：启动后 timeout 内，Popen 进程仍存活，
    且其进程树里存在带本 relay 端口 proxy 参数的进程。
    stub 早退（复用了已有实例）会在这里被抓住。
    """
    if handle.mode != "proxy" or handle.relay is None:
        return True, ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if handle.proc.poll() is not None:
            return False, ("浏览器进程已提前退出：可能复用了已有的 Edge/Chrome "
                           "实例，代理参数未生效。请先退出该浏览器再试。")
        try:
            root = psutil.Process(handle.proc.pid)
            candidates = [root]
            try:
                candidates += root.children(recursive=True)
            except psutil.Error:
                pass
            for proc in candidates:
                try:
                    cmd = " ".join(proc.cmdline())
                except (psutil.Error, OSError):
                    continue
                if _cmdline_has_proxy(cmd, handle.port):
                    return True, ""
        except psutil.Error:
            pass
        time.sleep(0.2)
    return False, (f"启动后 {timeout:.0f} 秒内未检测到代理参数生效，"
                   f"已停止本地中继以避免流量静默走默认线路。")


# ---- 进程树清理 --------------------------------------------------------

def kill_tree(pid: int, timeout: float = 5.0) -> int:
    """结束指定进程及其全部子孙，返回被处理的进程数。

    先 terminate 等 timeout，仍未退出的再 kill。psutil 报错/进程已消失
    时返回 0，绝不抛出（调用方可能是 UI 线程）。
    """
    try:
        parent = psutil.Process(int(pid))
        procs = parent.children(recursive=True) + [parent]
    except Exception:
        return 0

    handled = []
    me = os.getpid()
    for proc in procs:
        try:
            if proc.pid == me:
                continue
            proc.terminate()
            handled.append(proc)
        except Exception:
            continue
    if not handled:
        return 0
    try:
        _gone, still = psutil.wait_procs(handled, timeout=timeout)
    except Exception:
        still = handled
    for proc in still:
        try:
            proc.kill()
        except Exception:
            pass
    return len(handled)


def launch_proxied(ip: str, exe_path: str, args: list,
                   workdir: str | None = None,
                   verify: bool = False,
                   iface_id: str = "") -> LaunchHandle:
    """经本地 SOCKS5 中继启动 Chromium 系应用（代理通道）。

    - 强制独立 --user-data-dir（用户自带则不覆盖）：绕开单实例转发，
      Popen 出来的是真实浏览器主进程、relay 寿命与浏览器一致；
    - 同一 exe 已有存活代理实例时拒绝重复启动（避免 relay 泄漏）；
    - verify=True 时在 launcher 侧同步自检进程树里的代理参数（会阻塞
      最多 3 秒，默认关闭；用户可见的启动自检在 app 侧做）；
    - 出口 IP 不在本机网卡、本地端口起不来时抛 EgressUnavailable；
    - 用户已带 --proxy-server / --no-proxy-server 时回退注入通道。
    """
    target = Path(exe_path)
    if not target.is_file():
        raise LauncherError(f"找不到目标程序：{exe_path}")

    conflict = _check_proxy_args(args)
    if conflict:
        proc = launch_bound(ip, exe_path, args, workdir=workdir)
        return LaunchHandle(mode="inject", proc=proc, note=conflict,
                            app_exe=str(target), source_ip=ip)

    if not is_local_ipv4(ip):
        raise EgressUnavailable(
            f"出口 IP {ip} 不属于本机任何网卡，无法启动（网卡可能已断开）")

    existing = find_active(target)
    if existing is not None:
        raise LauncherError(
            f"{target.name} 已有受管的代理实例在运行（PID {existing.pid}）。"
            f"请先结束它或改用「结束进程树」。")

    relay = SocksRelay(ip)
    try:
        port = relay.start()
    except OSError as exc:          # relay 内部也已转换，这里是第二道兜底
        relay.stop()
        raise EgressUnavailable(f"无法在 {ip} 上启动本地代理：{exc}") from exc

    profile_dir = None
    profile_created = False
    if not _has_user_data_dir(args):
        profile_dir = _profile_path(target, iface_id)
        profile_created = not profile_dir.is_dir()
        try:
            profile_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            relay.stop()
            raise LauncherError(
                f"无法创建独立配置目录 {profile_dir}：{exc}") from exc

    extra = []
    if profile_dir is not None:
        extra.append(f"--user-data-dir={profile_dir}")
    extra += [
        f"--proxy-server=socks5://127.0.0.1:{port}",
        "--proxy-bypass-list=<-loopback>",
        "--disable-background-mode",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
    ]
    if not any(str(a).startswith("--disable-quic") for a in args or []):
        extra.append("--disable-quic")
    cmd = [str(target)] + list(args or []) + extra

    cwd = workdir if workdir and os.path.isdir(workdir) else str(target.parent)
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, creationflags=CREATE_NO_WINDOW)
    except OSError as exc:
        relay.stop()
        raise LauncherError(f"代理通道启动失败：{exc}") from exc

    handle = LaunchHandle(mode="proxy", proc=proc, relay=relay, port=port,
                          app_exe=str(target), profile_dir=profile_dir,
                          profile_created=profile_created, source_ip=ip)
    _RELAY_REGISTRY[port] = (str(target).lower(), ip)

    if verify:
        ok, reason = _verify_launch(handle)
        if not ok:
            relay.stop()
            _RELAY_REGISTRY.pop(port, None)
            kill_tree(proc.pid)
            raise LauncherError(reason)

    register_handle(handle)

    def _watchdog():
        try:
            proc.wait()
        except Exception:
            pass
        relay.stop()
        _RELAY_REGISTRY.pop(port, None)
        unregister_handle(handle)

    threading.Thread(target=_watchdog, daemon=True,
                     name=f"relay-watchdog-{proc.pid}").start()
    return handle

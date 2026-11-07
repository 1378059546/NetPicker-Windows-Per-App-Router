"""启动模块：解析 .lnk 快捷方式、判断 PE 位数、经 ForceBindIP 启动应用。

双通道启动：
- inject 通道：ForceBindIP 注入，适合单进程应用（launch_bound）
- proxy 通道：本地 SOCKS5 中继 + --proxy-server 启动参数，适合
  Chromium 系多进程应用（launch_proxied；多进程注入不可行，见 relay.py）
- detect_route_mode / explain_route_mode 判定走哪条通道并给出理由
"""
from __future__ import annotations

import hashlib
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
# Chromium 系特征文件。chrome_elf.dll / chrome_100_percent.pak 是 Chromium
# 专属，可采信。Edge 从 Chromium 同源文件改名为自家的 msedge_elf.dll /
# msedge_100_percent.pak，实测 Edge 157/156 两个版本目录与安装根里
# **一个 chrome_elf.dll 都没有**，所以两套前缀都必须认。
# icudtl.dat 太通用（Windows System32 也自带），只在版本号命名的目录
# （Chromium 安装布局）里采信。
CHROMIUM_EXE_DIR_MARKERS = ("chrome_elf.dll", "chrome_100_percent.pak",
                            "msedge_elf.dll", "msedge_100_percent.pak")
# 只需要「elf 特征」的场合（normalize 的向上找存根）用这一组。
CHROMIUM_ELF_MARKERS = ("chrome_elf.dll", "msedge_elf.dll")
_VERSION_DIR_RE = re.compile(r"^\d+(\.\d+)+$")

# 会把自己藏在 <安装根>\Application\<版本号>\ 里、且安装根留了同名启动
# 存根的 Chromium 系浏览器。只有这些名字才做「向上找存根」的兜底。
CHROMIUM_EXE_NAMES = ("msedge.exe", "chrome.exe", "brave.exe",
                      "vivaldi.exe", "opera.exe")
_MAX_PARENT_HOPS = 3


class LauncherError(Exception):
    """启动失败时抛出，携带面向用户的提示信息。"""


class AlreadyRunning(LauncherError):
    """该应用的 NetPicker 配置目录里已有存活实例。"""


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
    verified: bool = False            # 命令行探测：本 relay 的代理参数已落到 browser
    verify_reason: str = ""           # 探测失败/未完成的原因（用户可读）
    verify_port: int = 0              # 探测针对的中继端口（0 = 未登记）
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

    def live_pids(self) -> list:
        """该实例还活着的 pid：配置目录里的 browser 进程 + 启动出来的进程。"""
        pids = profile_instances(self.profile_dir, _exe_names(self.app_exe))
        if self.alive():
            pids.append(self.proc.pid)
        return list(dict.fromkeys(pids))

    def stop(self) -> None:
        """关停代理通道（幂等）；不结束目标进程。"""
        if self.relay is not None:
            self.relay.stop()
        if self.port:
            _RELAY_REGISTRY.pop(self.port, None)

    def terminate_tree(self) -> int:
        """结束该次启动的进程树，返回被处理的进程数。"""
        return kill_tree(self.proc.pid)


# 版本信息缓存：path.lower() → (company, product)。空结果也缓存（负缓存），
# 否则缺版本信息的 exe 每判一次通道就要起一次 PowerShell。
# 只放内存、不落盘：exe 换了版本但路径不变时可能拿到旧值，但判通道只看
# 厂商/产品名里的关键词，这类变化不影响结论。
_VERINFO_CACHE: dict = {}


def _version_fields(exe_path: Path) -> tuple:
    """返回 (company, product)；两个字段都非空才算读到，否则 ("", "")。

    优先 pywin32（快），拿不到再用 PowerShell 兜底。两处历史坑：
    1. 判空不能用 `if result:`——("", "") 是**非空元组**，会把"什么都没查到"
       当成成功返回，PowerShell 兜底因此永不执行；
    2. 只有一个字段也当没读到，交给下一个来源再试。

    结果进进程内缓存（含负缓存，见 _VERINFO_CACHE）：判通道会被 UI 线程
    （提示框）调到，PowerShell 一次几百毫秒，同一 exe 只该查一次。
    """
    key = str(exe_path).lower()
    cached = _VERINFO_CACHE.get(key)
    if cached is not None:
        return cached
    result = ("", "")
    for fn in (_verinfo_win32, _verinfo_ps):
        try:
            value = fn(exe_path) or ("", "")
            company, product = str(value[0] or ""), str(value[1] or "")
        except Exception:
            continue
        if company and product:
            result = (company, product)
            break
    _VERINFO_CACHE[key] = result
    return result


def _verinfo_win32(exe_path: Path) -> tuple:
    """用 pywin32 读 (company, product)；读不到时返回 ("", "")。

    注意：GetFileVersionInfo(path, "\\\\") 返回的是 VS_FIXEDFILEINFO，里面
    **没有** "Translated" 键；翻译表必须单独从 "\\\\VarFileInfo\\\\Translation"
    取。旧代码读 info["Translated"] 必然 KeyError，于是这条快路径对所有 exe
    都返回空，才让 PowerShell 兜底成了唯一出路。
    """
    import win32api

    target = str(exe_path)
    try:
        translations = win32api.GetFileVersionInfo(
            target, "\\VarFileInfo\\Translation") or ()
    except Exception:
        translations = ()
    if not translations:
        translations = ((0x0409, 0x04B0),)      # en-US Unicode 兜底
    for lang, codepage in translations:
        base = "\\StringFileInfo\\%04X%04X\\" % (lang, codepage)
        try:
            company = win32api.GetFileVersionInfo(
                target, base + "CompanyName") or ""
            product = win32api.GetFileVersionInfo(
                target, base + "ProductName") or ""
        except Exception:
            continue
        if company or product:
            return str(company), str(product)
    return "", ""


def _verinfo_ps(exe_path: Path) -> tuple:
    """PowerShell 兜底读版本信息；超时视为失败（返回空串对）。

    超时收紧到 3 秒：这条会被 UI 线程（提示框）间接触发，最坏卡顿必须可控。
    """
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "$v=(Get-Item -LiteralPath '%s').VersionInfo;"
         "Write-Output $v.CompanyName; Write-Output $v.ProductName"
         % str(exe_path).replace("'", "''")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=3, creationflags=CREATE_NO_WINDOW,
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


# ---- 路径规范化：还原启动存根 ------------------------------------------

def normalize_exe_path(path: str) -> str:
    """把 …\\Application\\<版本号>\\msedge.exe 这类路径还原成 Application 下的启动存根。

    用户常从任务管理器「打开文件所在位置」或更新后的残留快捷方式拿到
    **版本号子目录**里的 exe（实测：Edge 的 157.0.4341.42\\msedge.exe）。
    版本目录里的 exe 也能启动，但外层存根才是公认的启动入口（带单实例
    转发、更新重定向）。带上它，后面判通道/建配置目录才有稳定的键。

    规则（按序，命中即返回）：
    1. 父目录名是版本号，且祖父目录存在同名文件 → 返回祖父目录的那个文件；
    2. exe 文件名在 Chromium 名单里 → 向上最多 _MAX_PARENT_HOPS 层，找
       含同名存根且含 Chromium elf 特征文件的目录 → 返回该存根；
    3. 都不满足 → 原样返回。

    纯路径判断：文件不存在、路径非法一律原样返回，绝不抛异常。
    """
    try:
        text = str(path if path is not None else "")
        if not text.strip():
            return text
        target = Path(text)
        parent = target.parent
        if _VERSION_DIR_RE.match(parent.name):
            stub = parent.parent / target.name
            if stub.is_file():
                return str(stub)
        if target.name.lower() in CHROMIUM_EXE_NAMES:
            node = parent
            for _ in range(_MAX_PARENT_HOPS):
                upper = node.parent
                if upper == node:        # 已到盘符根，再往上没有意义
                    break
                node = upper
                if _is_stub_with_elf(node, target.name):
                    return str(node / target.name)
    except (OSError, ValueError):
        pass
    return str(path if path is not None else "")


def _is_stub_with_elf(directory: Path, exe_name: str) -> bool:
    """directory 下是否有 exe_name 存根，且带 Chromium elf 特征文件。"""
    try:
        if not (directory / exe_name).is_file():
            return False
        return any((directory / marker).is_file()
                   for marker in CHROMIUM_ELF_MARKERS)
    except OSError:
        return False


# ---- 双通道：Chromium 判定与代理启动 ------------------------------------

def _may_have_version_subdirs(exe_name: str) -> bool:
    """该 exe 名是否可能挂在「安装根\\<版本号>\\」布局下，需要去扫子目录。

    Chromium 系浏览器把真正的程序放进版本号子目录，安装根只留同名存根；
    它们的助手程序（msedge_proxy.exe、msedgewebview2.exe 这类 msedge* ）
    同样住在那套布局里。其他程序不可能，而它们的父目录常常是系统大目录
    （System32 有 5000+ 条目），扫一遍要几十毫秒——这条路径会被 UI 线程的
    通道提示调用，所以先按名字放行。
    """
    name = (exe_name or "").lower()
    if not name.endswith(".exe"):
        return False
    if name in CHROMIUM_EXE_NAMES:
        return True
    # msedge_proxy.exe / msedgewebview2.exe 这类助手程序也住在那套布局里
    return name.startswith("msedge")


def _chromium_evidence(target: Path) -> str | None:
    """返回"这是 Chromium 系"的依据（用户可读）；查不到返回 None。

    按序命中即返回，保证只靠目录布局也能判定，不依赖某个具体版本目录：
    1. exe 同目录的 Chromium 专属文件（chrome_elf.dll / chrome_100_percent.pak
       以及 Edge 的 msedge_elf.dll / msedge_100_percent.pak）；
    2. exe 同目录的 icudtl.dat，**仅当该目录名是版本号**时采信——Edge/Chrome
       的版本目录里都有它，而 System32 那个同名文件不该把普通程序带偏；
    3. 父目录是版本号（用户从版本目录拖进来的 exe）→ 看祖父目录的同目录标记；
       父目录不是版本号（Application\\msedge.exe 这种存根）→ 按名字放行后扫
       父目录下版本号命名的子目录（os.scandir，命中即返回，不排序）。
    """
    parent = target.parent
    try:
        if not parent.is_dir():
            return None
        for marker in CHROMIUM_EXE_DIR_MARKERS:
            if (parent / marker).is_file():
                return f"检测到 Chromium 特征文件 {marker}"
        is_version_dir = bool(_VERSION_DIR_RE.match(parent.name))
        if is_version_dir and (parent / "icudtl.dat").is_file():
            return f"版本目录 {parent.name}/icudtl.dat"
        if is_version_dir:
            upper = parent.parent
            for marker in CHROMIUM_EXE_DIR_MARKERS:
                if (upper / marker).is_file():
                    return f"版本目录上一级 {marker}"
            return None
        # 只有 Chromium 系的名字才值得扫子目录：普通程序的父目录可能是
        # 几千条目的大目录，而它们不可能挂在版本号布局下。
        if not _may_have_version_subdirs(target.name):
            return None
        with os.scandir(parent) as entries:
            for entry in entries:
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                if not _VERSION_DIR_RE.match(entry.name):
                    continue
                for marker in CHROMIUM_EXE_DIR_MARKERS + ("icudtl.dat",):
                    if os.path.isfile(os.path.join(entry.path, marker)):
                        return (f"检测到 Chromium 特征文件 "
                                f"{entry.name}/{marker}")
    except OSError:
        return None
    return None


def _looks_chromium_by_version(company: str, product: str) -> bool:
    """版本信息兜底：Microsoft/Google 出品且产品名含 Edge/Chrome/Chromium。

    拿不到 CompanyName 时退回只看 ProductName（旧行为：两者拼一起看），
    避免把只有产品名的 Chromium 副本误判成注入通道。
    """
    vendor = (company or "").lower()
    name = (product or "").lower()
    if not name:
        return False
    if "microsoft" in vendor or "google" in vendor:
        return "edge" in name or "chrome" in name or "chromium" in name
    return not vendor and "chromium" in name


def explain_route_mode(exe_path) -> tuple:
    """判定目标程序走哪条通道，返回 (mode, reason)。

    - "proxy"：Chromium 系（多进程 NetworkService，注入不可行）→ 本地
      SOCKS5 代理通道。判定优先级：目录特征文件（chrome_elf.dll /
      icudtl.dat / chrome_100_percent.pak 及其 Edge 前缀版本）> 版本信息。
    - "inject"：其余程序 → ForceBindIP 注入通道。
    """
    target = Path(exe_path)
    reason = _chromium_evidence(target)
    if reason:
        return ("proxy", reason + "，多进程应用改用本地代理通道")
    company, product = _version_fields(target)
    if _looks_chromium_by_version(company, product):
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

def _profile_path(exe_path) -> Path:
    """按应用固定的配置目录（纯路径计算，不落盘）。

    名字为 <exe stem 规整化>-<exe 全路径小写 sha1 前 8 位>：换绑网卡不换
    目录，用户不必重新登录；同名 exe 装在不同目录也不会串用。
    """
    target = Path(str(exe_path))
    try:
        key = str(target.resolve()).lower()
    except OSError:
        key = str(target).lower()
    digest = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:8]
    stem = _ILLEGAL_NAME_RE.sub("-", target.stem.lower()).strip("-._") or "app"
    return PROFILE_ROOT / f"{stem}-{digest}"


def profile_dir_for(exe_path) -> Path:
    """返回该应用专用的配置目录，不存在则创建。"""
    path = _profile_path(exe_path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def profile_instances(profile_dir, names=None) -> list:
    """命令行里带该 --user-data-dir 且角色为 browser（无 --type=）的 pid。

    names 给定时先按进程名过滤再读命令行：cmdline 是逐个进程读 PEB，360
    个进程要 1 秒；按名字先筛只剩个位数，启动路径才不会被拖慢。
    psutil 不可用或任何异常时返回空列表——调用方按"没有实例"处理。
    """
    if profile_dir is None:
        return []
    needle = f"--user-data-dir={profile_dir}".lower().replace("/", "\\")
    wanted = {str(n).lower() for n in names} if names else None
    pids = []
    try:
        for proc in psutil.process_iter(["pid", "name"]):
            info = proc.info
            if wanted is not None and (info.get("name") or "").lower() not in wanted:
                continue
            try:
                cmd = " ".join(proc.cmdline())
            except Exception:
                continue
            cmd = cmd.lower().replace("/", "\\")
            if needle not in cmd:
                continue
            if "--type=" in cmd:      # 子进程（renderer/gpu/utility）不算实例
                continue
            pids.append(info["pid"])
    except Exception:
        return []
    return pids


def _exe_names(exe_path) -> list:
    """进程名候选（Windows 上 name 就是文件名）。"""
    name = Path(str(exe_path or "")).name.lower()
    return [name] if name else []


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

def _cmdline_of(pid) -> str:
    """进程命令行（空格拼接）；拿不到返回空串。"""
    try:
        return " ".join(psutil.Process(int(pid)).cmdline())
    except Exception:
        return ""


def _cleanup_failed_verify(handle: LaunchHandle) -> None:
    """确认代理参数被吞时清场：结束这次启动的进程树、关中继、撤登记。"""
    try:
        kill_tree(handle.proc.pid)
    except Exception:
        pass
    try:
        handle.stop()
    except Exception:
        pass
    try:
        unregister_handle(handle)
    except Exception:
        pass


def _verify_handle(handle: LaunchHandle, timeout: float = 3.0,
                   interval: float = 0.2) -> bool:
    """轮询命令行，确认代理参数落到了 browser 进程上（供后台线程调用）。

    结局分三种，关键区别是"命令行读不到"不能当成"参数被吞"：
    - 读到带本端口的 --proxy-server → verified=True；
    - 读到非空命令行但不含本端口 → 参数确实没生效，清场（结束进程树，
      否则用户以为在走代理、其实裸奔）；
    - 一个命令行都读不到（权限不足/进程刚退出）→ 只写原因、不动进程，
      避免把正常工作的浏览器误杀。
    """
    needle = f"--proxy-server=socks5://127.0.0.1:{handle.port}"
    deadline = time.monotonic() + timeout
    saw_readable = False            # 至少有一个 pid 读到非空命令行
    while time.monotonic() < deadline:
        if handle.proc.poll() is not None:
            handle.verified = False
            handle.verify_reason = ("浏览器进程已提前退出，代理参数未生效（可能"
                                    "被已在运行的实例接管）；请关闭该应用后重试")
            return False
        pids = profile_instances(handle.profile_dir,
                                 _exe_names(handle.app_exe)) \
            if handle.profile_dir is not None else [handle.proc.pid]
        if handle.proc.pid not in pids:
            pids.append(handle.proc.pid)
        for pid in pids:
            cmd = _cmdline_of(pid)
            if not cmd:
                continue
            saw_readable = True
            if needle in cmd:
                handle.verified = True
                handle.verify_reason = ""
                return True
        time.sleep(interval)
    handle.verified = False
    if not saw_readable:
        handle.verify_reason = ("无法读取该应用的进程命令行（权限不足或进程已"
                                "退出），未能确认代理参数")
        return False
    handle.verify_reason = ("进程在运行，但命令行里没有我们下发的代理参数"
                            "——可能被已有实例接管")
    _cleanup_failed_verify(handle)
    return False


def _start_verify(handle: LaunchHandle, timeout: float = 3.0) -> None:
    """非阻塞自检：起守护线程探测，调用方立即返回。"""
    handle.verify_port = handle.port
    threading.Thread(target=_verify_handle, args=(handle, timeout),
                     daemon=True,
                     name=f"cli-probe-{handle.port}").start()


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
                   verify: bool = True) -> LaunchHandle:
    """经本地 SOCKS5 中继启动 Chromium 系应用（代理通道）。

    - 强制独立 --user-data-dir（用户自带则不覆盖）：绕开单实例转发，
      Popen 出来的是真实浏览器主进程、relay 寿命与浏览器一致；
    - 该配置目录里已有存活实例 → 抛 AlreadyRunning（避免连点产生第二个中继）；
    - verify=True 时起后台线程探测命令行里的代理参数（不阻塞调用方），
      结果写入 handle.verified / verify_reason；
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

    profile_dir = None
    profile_created = False
    if not _has_user_data_dir(args):
        profile_dir = _profile_path(target)
        running = profile_instances(profile_dir, _exe_names(target))
        if running:
            raise AlreadyRunning(
                f"该应用已在运行（PID {running[0]}，NetPicker 配置目录），"
                f"请先关闭它再启动")
        profile_created = not profile_dir.is_dir()

    relay = SocksRelay(ip)
    try:
        port = relay.start()
    except OSError as exc:          # relay 内部也已转换，这里是第二道兜底
        relay.stop()
        raise EgressUnavailable(f"无法在 {ip} 上启动本地代理：{exc}") from exc

    if profile_dir is not None:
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
                          profile_created=profile_created, source_ip=ip,
                          verify_port=port)
    _RELAY_REGISTRY[port] = (str(target).lower(), ip)

    if verify:
        _start_verify(handle)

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

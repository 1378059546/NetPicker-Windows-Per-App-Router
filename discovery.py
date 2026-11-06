"""静态发现引擎：为一个主程序推断「应用族」候选成员（S1/S2/S3/S5/S8）。

设计见 docs/design-app-family.md §5：
  S1 主程序登记
  S2 同目录扫描（噪音名 / 系统目录排除）
  S3 PE 版本信息比对（CompanyName/ProductName）
  S4 数字签名比对 —— 本轮推迟（Get-AuthenticodeSignature 每次拉
     PowerShell 太慢，留待运行期哨兵/后续版本）
  S5 Win32_Service 扫描（PathName 落在主 exe 目录内）
  S8 通道预判（explain_route_mode + WebView2 检测）

只做静态推断，不启动、不注入、不联网。单个成员探测失败只记 warnings，
绝不抛出。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import launcher

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
PS_TIMEOUT = 10  # PowerShell 调用超时（秒）

# 噪音名：同目录扫描时排除（大小写不敏感子串）
NOISE_SUBSTRINGS = (
    "uninstall", "update", "setup", "install", "crash", "eula",
    "helper", "temp", "patch", "repair", "report", "redist",
)

SYSTEM_PREFIXES = (
    os.path.normcase(r"C:\Windows"),
    os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")),
)

CONFIDENCE_ORDER = {"high": 0, "medium": 1, "low": 2}

# WebView2 宿主特征：Chromium 运行时在独立 msedgewebview2.exe 进程树里，
# 强加 --proxy-server 大概率不作用于其网络进程，只能标「需验证」。
WEBVIEW2_MARKERS = ("WebView2Loader.dll", "Microsoft.Web.WebView2.Core.dll")


@dataclass
class Member:
    """发现候选成员。字段对齐 storage 成员 schema + 展示字段。"""

    match: str                    # path | prefix | name | cmdline | service
    value: str
    label: str
    source: str = "same_dir"      # user | same_dir | version_info | service
    confidence: str = "low"       # high | medium | low
    enabled: bool = True
    route: str | None = None      # None = 跟随族
    channel: str = "inject"       # proxy | inject | verify（S8 预判）
    channel_reason: str = ""

    def to_schema(self) -> dict:
        """转成 storage 成员 dict（不含展示字段）。"""
        item = {
            "match": self.match,
            "value": self.value,
            "label": self.label,
            "source": self.source,
            "confidence": self.confidence,
            "enabled": self.enabled,
        }
        if self.route in ("inject", "proxy"):
            item["route"] = self.route
        return item


@dataclass
class DiscoveryResult:
    main_exe: str
    members: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


# ---- 工具函数 ----------------------------------------------------------

def _is_system_path(path: str) -> bool:
    """是否落在系统目录（C:\\Windows 前缀，大小写不敏感）。"""
    try:
        norm = os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return False
    return any(norm == p or norm.startswith(p + os.sep)
               for p in SYSTEM_PREFIXES)


def _is_noise_name(name: str) -> bool:
    lowered = name.lower()
    return any(noise in lowered for noise in NOISE_SUBSTRINGS)


def read_version_info(exe_path: str) -> tuple:
    """读 PE 版本信息里的 (CompanyName, ProductName)。

    用 ctypes 调 version.dll，不依赖 pywin32、不起子进程；
    读取失败返回 ("", "")。
    """
    path = str(exe_path)
    try:
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return "", ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return "", ""

        def _query(sub: str):
            value = ctypes.c_void_p()
            length = ctypes.c_uint(0)
            ok = ver.VerQueryValueW(buf, sub, ctypes.byref(value),
                                    ctypes.byref(length))
            if not ok or not length.value or not value.value:
                return None
            return value, length.value

        block = _query("\\VarFileInfo\\Translation")
        if block is None:
            return "", ""
        trans_ptr, trans_len = block
        entries = ctypes.cast(trans_ptr,
                              ctypes.POINTER(ctypes.c_ushort))
        count = trans_len // 4
        company = product = ""
        for i in range(min(count, 4)):
            lang, codepage = entries[i * 2], entries[i * 2 + 1]
            for key in ("CompanyName", "ProductName"):
                sub = (f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{key}")
                got = _query(sub)
                if got is None:
                    continue
                raw_ptr, _raw_len = got
                text = ctypes.wstring_at(raw_ptr.value) or ""
                if key == "CompanyName" and not company:
                    company = text
                elif key == "ProductName" and not product:
                    product = text
            if company or product:
                break
        return company, product
    except Exception:
        return "", ""


def _ps_services(timeout: int = PS_TIMEOUT) -> list:
    """列出 Windows 服务 [{Name, PathName}]；失败返回 []（可被测试 mock）。"""
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "Get-CimInstance Win32_Service | "
        "Select-Object Name,PathName | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=CREATE_NO_WINDOW,
    )
    data = json.loads(proc.stdout or "[]")
    if isinstance(data, dict):
        data = [data]
    return [d for d in data if isinstance(d, dict)]


def _service_exe(path_name: str) -> str:
    """从服务的 PathName 中取出 exe 路径（展开 %SystemRoot% 等环境变量）。"""
    if not path_name:
        return ""
    text = os.path.expandvars(str(path_name).strip())
    if text.startswith('"'):
        end = text.find('"', 1)
        return text[1:end] if end > 0 else text.strip('"')
    # 无引号：按第一个 ".exe" 截断（含路径中空格的情形）
    lowered = text.lower()
    idx = lowered.find(".exe")
    return text[:idx + 4] if idx >= 0 else text


def _has_webview2(directory: Path) -> bool:
    for marker in WEBVIEW2_MARKERS:
        try:
            if (directory / marker).is_file():
                return True
        except OSError:
            continue
    return False


def _predict_channel(member: Member, is_main: bool) -> None:
    """S8：调用 launcher.explain_route_mode 预判通道（就地修改 member）。"""
    exe = member.value if member.match == "path" else ""
    if exe:
        try:
            mode, reason = launcher.explain_route_mode(exe)
            member.channel = mode
            member.channel_reason = reason
        except Exception as exc:  # explain 内部已兜底，这里双保险
            member.channel = "inject"
            member.channel_reason = f"通道判定失败：{exc}"
    else:
        member.channel = "inject"
        member.channel_reason = "非 exe 路径成员，按注入通道处理"

    if not is_main and exe and _has_webview2(Path(exe).parent):
        member.channel = "verify"
        member.channel_reason = ("内嵌 WebView2，代理参数可能不作用于其网络进程"
                                 "；" + (member.channel_reason or ""))


def _member_sort_key(member: Member) -> tuple:
    return (CONFIDENCE_ORDER.get(member.confidence, 9), member.label.lower())


# ---- 发现主流程 --------------------------------------------------------

def discover_family(main_exe: str) -> DiscoveryResult:
    """静态发现主程序的应用族候选；绝不抛异常。"""
    main_path = str(main_exe or "").strip()
    result = DiscoveryResult(main_exe=main_path)
    if not main_path:
        result.warnings.append("main_exe 为空，跳过发现")
        return result

    target = Path(main_path)
    try:
        if not target.is_file():
            result.warnings.append(f"主程序不存在：{main_path}")
            return result
    except OSError as exc:
        result.warnings.append(f"主程序不可访问：{exc}")
        return result

    try:
        main_abs = str(target.resolve())
    except OSError:
        main_abs = main_path
    main_dir = Path(main_abs).parent
    main_lower = main_abs.lower()

    # S1 主程序登记
    main_member = Member(
        match="path", value=main_lower, label=f"{target.stem} 主程序",
        source="user", confidence="high", enabled=True)
    try:
        _predict_channel(main_member, is_main=True)
    except Exception as exc:
        result.warnings.append(f"主程序通道判定失败：{exc}")
    result.members.append(main_member)

    # S3 基准版本信息（用于与候选比对）
    main_company, main_product = ("", "")
    try:
        main_company, main_product = read_version_info(main_abs)
    except Exception as exc:
        result.warnings.append(f"读取主程序版本信息失败：{exc}")

    seen = {main_lower}

    # S2 同目录扫描 + S3 版本比对
    try:
        entries = list(main_dir.iterdir())
    except OSError as exc:
        result.warnings.append(f"无法扫描目录 {main_dir}：{exc}")
        entries = []
    for entry in entries:
        try:
            if not entry.is_file() or entry.suffix.lower() != ".exe":
                continue
            abs_path = str(entry.resolve())
            lower = abs_path.lower()
            if lower in seen:
                continue
            seen.add(lower)
            if _is_system_path(abs_path):
                continue
            if _is_noise_name(entry.name):
                continue

            company, product = read_version_info(abs_path)
            same_publisher = bool(
                (main_company and company == main_company)
                or (main_product and product == main_product))
            member = Member(
                match="path", value=lower, label=entry.stem,
                source="version_info" if same_publisher else "same_dir",
                confidence="high" if same_publisher else "low",
                enabled=same_publisher)
            _predict_channel(member, is_main=False)
            result.members.append(member)
        except Exception as exc:
            result.warnings.append(f"探测 {entry.name} 失败：{exc}")

    # S5 服务扫描（PathName 落在主程序目录内）
    try:
        services = _ps_services()
    except Exception as exc:
        result.warnings.append(f"服务扫描失败：{exc}")
        services = []
    for svc in services:
        try:
            exe = _service_exe(svc.get("PathName") or "")
            if not exe:
                continue
            exe_abs = str(Path(exe).resolve()) if Path(exe).is_absolute() else exe
            if Path(exe_abs).parent != main_dir:
                continue
            name = str(svc.get("Name") or "").strip()
            if not name:
                continue
            key = f"service:{name.lower()}"
            if key in seen:
                continue
            seen.add(key)
            member = Member(
                match="service", value=name, label=f"Windows 服务 {name}",
                source="service", confidence="high", enabled=True)
            _predict_channel(member, is_main=False)
            result.members.append(member)
        except Exception as exc:
            result.warnings.append(f"探测服务 {svc.get('Name')} 失败：{exc}")

    result.members.sort(key=_member_sort_key)
    return result

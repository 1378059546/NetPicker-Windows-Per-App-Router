"""持久化模块：config.json 存储网卡 → 应用绑定关系。

结构（以网卡稳定标识 InterfaceGuid 为主键）：
{
  "<guid>": [{"name": "...", "exe_path": "...", "args": ["..."]}],
  "__adapter_names": {"<guid>": "以太网"}
}
加载时若按 GUID 找不到，则回退按网卡名称匹配。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "NetPicker"
CONFIG_PATH = CONFIG_DIR / "config.json"

NAMES_KEY = "__adapter_names"  # 保留键：记录 guid → 网卡名称，用于回退匹配

ROUTE_KEY = "route"  # 应用可选字段："auto" | "inject" | "proxy"（缺省 auto）
VALID_ROUTES = ("auto", "inject", "proxy")


def get_route(app: dict) -> str:
    """读应用的通道设置；缺失/非法值一律视为 "auto"。

    旧配置没有 route 字段 → 返回 "auto"（按 exe 类型自动判定）。
    """
    route = (app.get(ROUTE_KEY) or "auto") if isinstance(app, dict) else "auto"
    return route if route in VALID_ROUTES else "auto"


def set_route(app: dict, route: str) -> None:
    """写单个应用条目的通道设置；非法值抛 ValueError。

    route="auto" 时直接移除键（缺省即 auto），避免给从未手动设置过
    通道的条目凭空加键。
    """
    if not isinstance(app, dict):
        raise ValueError(f"应用条目必须是 dict，得到 {type(app).__name__}")
    if route not in VALID_ROUTES:
        raise ValueError(
            f"非法 route：{route!r}（可选 {'/'.join(VALID_ROUTES)}）")
    if route == "auto":
        app.pop(ROUTE_KEY, None)
    else:
        app[ROUTE_KEY] = route


def load_config() -> dict:
    """读取配置；文件缺失或损坏时返回空 dict。"""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(data: dict) -> None:
    """写入配置到 %APPDATA%\\NetPicker\\config.json。"""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        print(f"[NetPicker] 配置保存失败: {exc}")


def get_apps(config: dict, adapter_id: str, adapter_name: str) -> list:
    """取某网卡绑定的应用列表；GUID 优先，找不到时按名称回退匹配。"""
    if adapter_id and adapter_id in config:
        return list(config[adapter_id])
    names = config.get(NAMES_KEY, {})
    if isinstance(names, dict):
        for aid, nm in names.items():
            if nm == adapter_name and aid in config:
                return list(config[aid])
    return []


def set_apps(config: dict, adapter_id: str, adapter_name: str, apps: list) -> None:
    """设置某网卡的应用列表，并记录名称供回退匹配。"""
    config[adapter_id] = list(apps)
    names = config.setdefault(NAMES_KEY, {})
    if isinstance(names, dict):
        names[adapter_id] = adapter_name

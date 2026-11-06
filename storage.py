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

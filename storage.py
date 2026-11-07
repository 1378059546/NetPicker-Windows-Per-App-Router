"""持久化模块：config.json 存储网卡 → 应用绑定关系。

结构（以网卡稳定标识 InterfaceGuid 为主键）：
{
  "<guid>": [{"name": "...", "exe_path": "...", "args": []}],
  "__adapter_names": {"<guid>": "以太网"},
  "__families": {"fam_xxxxxxxx": {...}}        # 应用族（可选，见 §4 设计文档）
}
加载时若按 GUID 找不到，则回退按网卡名称匹配。
族函数只操作传入的 config dict，不自行读写文件。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "NetPicker"
CONFIG_PATH = CONFIG_DIR / "config.json"

NAMES_KEY = "__adapter_names"  # 保留键：记录 guid → 网卡名称，用于回退匹配
FAMILIES_KEY = "__families"     # 保留键：应用族 {fid: family}

ROUTE_KEY = "route"  # 应用可选字段："auto" | "inject" | "proxy"（缺省 auto）
VALID_ROUTES = ("auto", "inject", "proxy")

FAMILY_KEY = "family"           # 应用条目可选字段：所属族 id
MEMBER_ROUTES = ("family", "inject", "proxy")   # 成员通道三态（缺省 family）
MEMBER_MATCHES = ("path", "prefix", "name", "cmdline", "service")
CONFIDENCES = ("high", "medium", "low")
FAMILY_SCHEMA = 1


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


# ---- 启动入口路径迁移 ------------------------------------------------

def normalize_config_paths(config: dict) -> int:
    """把配置里指到版本目录的启动路径还原成启动存根，返回改动条数。

    老配置里可能存着 …\\Application\\<版本号>\\msedge.exe（用户从任务管理器
    「打开文件所在位置」拿到的路径）：这类路径会被判成注入通道，实际流量
    不走绑定网卡。这里统一换成启动存根：

    - 各网卡下的应用条目：``exe_path`` 直接替换（``name`` 保持原样）；
    - 应用族 ``__families`` 的 ``main_exe``：直接替换。它只是族主程序的
      标记，不参与成员匹配（family_sentinel._is_covered 比的是
      ``os.path.basename(main_exe)`` 与进程名），所以替换只影响配置自洽，
      不改变任何覆盖判定；
    - 应用族里 ``match == "path"`` 的成员：**保留旧成员，追加一条存根成员**
      （match/label/confidence/source 沿用旧成员）。不能用替换——仍有辅助
      进程是从版本目录启动的（如 msedge_proxy.exe 在安装根和版本目录各有一
      份），替换后该成员匹配不上，classify() 会静默跳过、少盯一个进程。
      追加前按 (match, value 小写) 去重，保证幂等。
    - ``match`` 是 name/prefix/cmdline/service 的一律不动（那不是路径）。

    幂等：对已迁移的配置再调一次返回 0；纯 dict 操作，不读写文件；
    结构损坏（非 dict/list、缺字段、非字符串）一律跳过，不抛异常。
    """
    if not isinstance(config, dict):
        return 0
    # 延迟导入：storage 是底层模块，launcher 会拉起 psutil/subprocess
    from launcher import normalize_exe_path

    def _fixed(value):
        """规范化单个路径字段；未改变或不可处理时返回 None。"""
        if not isinstance(value, str) or not value.strip():
            return None
        fixed = normalize_exe_path(value)
        return fixed if fixed and fixed != value else None

    changed = 0
    for key, apps in config.items():
        if key.startswith("__") or not isinstance(apps, list):
            continue
        for app in apps:
            if not isinstance(app, dict):
                continue
            fixed = _fixed(app.get("exe_path"))
            if fixed is not None:
                app["exe_path"] = fixed
                changed += 1

    families = config.get(FAMILIES_KEY)
    if isinstance(families, dict):
        for fam in families.values():
            if not isinstance(fam, dict):
                continue
            fixed = _fixed(fam.get("main_exe"))
            if fixed is not None:
                fam["main_exe"] = fixed
                changed += 1
            members = fam.get("members")
            if not isinstance(members, list):
                continue
            # 已有 (match, value) 集合：追加前查重，第二次调用不再重复追加
            seen = set()
            for member in members:
                if isinstance(member, dict):
                    seen.add((str(member.get("match", "path")).lower(),
                              str(member.get("value", "")).lower()))
            additions = []
            for member in members:
                if not isinstance(member, dict):
                    continue
                # 缺省 match 与 storage 成员 schema 一致，按 "path" 处理
                if member.get("match", "path") != "path":
                    continue
                fixed = _fixed(member.get("value"))
                if fixed is None:
                    continue
                dedupe_key = ("path", fixed.lower())
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                clone = dict(member)
                # enabled 有意沿用旧成员：追加成员对应同一个程序实体，
                # 用户禁用某条匹配时两条应同进同退（family_sentinel.classify
                # 目前不过滤 enabled，将来若过滤也保持这个语义）。
                clone["value"] = fixed
                additions.append(clone)
                changed += 1
            members.extend(additions)
    return changed


# ---- 应用族（__families） ----------------------------------------------
# 全部纯函数：只操作传入的 config dict，不做文件 IO。

def _normalize_member(member: dict) -> dict:
    """规范化成员条目：path/name 的 value 小写；校验 match/confidence。

    非法 match 抛 ValueError；非法 confidence 回退 low。
    route 键仅在显式 inject/proxy 时保留（缺省即跟随族）。
    """
    if not isinstance(member, dict):
        raise ValueError(f"成员必须是 dict，得到 {type(member).__name__}")
    item = dict(member)
    match = item.get("match", "path")
    if match not in MEMBER_MATCHES:
        raise ValueError(f"非法 match：{match!r}（可选 {'/'.join(MEMBER_MATCHES)}）")
    item["match"] = match
    value = str(item.get("value") or "")
    if match in ("path", "name"):
        value = value.lower()
    item["value"] = value
    if item.get("confidence") not in CONFIDENCES:
        item["confidence"] = "low"
    item.setdefault("label", Path(value).stem if value else value)
    item.setdefault("source", "user")
    item.setdefault("enabled", item["confidence"] != "low")
    route = item.get(ROUTE_KEY)
    if route not in ("inject", "proxy"):
        item.pop(ROUTE_KEY, None)   # 缺省=跟随族，不写键
    return item


def load_families(config: dict) -> dict:
    """取全部应用族；无该键或格式异常时返回空 dict（不写入 config）。"""
    if not isinstance(config, dict):
        return {}
    families = config.get(FAMILIES_KEY)
    return families if isinstance(families, dict) else {}


def save_family(config: dict, family: dict) -> str:
    """新增或更新一个应用族，返回族 id。

    - id 缺失时生成 `fam_` + uuid4 前 8 位；
    - 已存在的族保留原 created，刷新 updated（秒级时间戳）；
    - 成员经 _normalize_member 规范化（path/name 小写、缺省不写 route）。
    """
    if not isinstance(family, dict):
        raise ValueError(f"族必须是 dict，得到 {type(family).__name__}")
    fam = dict(family)
    fid = str(fam.get("id") or "").strip()
    if not fid:
        fid = "fam_" + uuid.uuid4().hex[:8]
    fam["id"] = fid
    fam["schema"] = FAMILY_SCHEMA

    members = fam.get("members") or []
    if not isinstance(members, list):
        raise ValueError("family.members 必须是列表")
    fam["members"] = [_normalize_member(m) for m in members]

    main_exe = fam.get("main_exe")
    if isinstance(main_exe, str):
        fam["main_exe"] = main_exe.lower()
    if not fam.get("name"):
        fam["name"] = Path(str(fam.get("main_exe") or fid)).stem

    now = int(time.time())
    families = config.setdefault(FAMILIES_KEY, {})
    existing = families.get(fid) if isinstance(families.get(fid), dict) else {}
    fam["created"] = existing.get("created", now)
    fam["updated"] = now
    families[fid] = fam
    return fid


def delete_family(config: dict, fid: str) -> None:
    """删除族，并清掉所有引用它的应用条目的 family 键。"""
    if not isinstance(config, dict):
        return
    families = config.get(FAMILIES_KEY)
    if isinstance(families, dict):
        families.pop(fid, None)
    for key, apps in config.items():
        if key.startswith("__") or not isinstance(apps, list):
            continue
        for app in apps:
            if isinstance(app, dict) and app.get(FAMILY_KEY) == fid:
                app.pop(FAMILY_KEY, None)


def get_member_route(member: dict, family_route: str = "family") -> str:
    """成员的通道意图："inject" / "proxy" / "family"（跟随族）。

    成员无 route 键或值非法 → 返回 family_route（缺省 "family"）；
    family_route 本身非法时也回 "family"。
    """
    route = member.get(ROUTE_KEY) if isinstance(member, dict) else None
    if route in ("inject", "proxy"):
        return route
    return family_route if family_route in MEMBER_ROUTES else "family"


def set_member_route(member: dict, route: str) -> None:
    """写成员通道：family/auto → 删除键（缺省即跟随族）；非法值抛 ValueError。"""
    if not isinstance(member, dict):
        raise ValueError(f"成员必须是 dict，得到 {type(member).__name__}")
    if route not in MEMBER_ROUTES and route != "auto":
        raise ValueError(f"非法成员 route：{route!r}（可选 family/auto/"
                         f"{'/'.join(MEMBER_ROUTES)}）")
    if route in ("family", "auto"):
        member.pop(ROUTE_KEY, None)
    else:
        member[ROUTE_KEY] = route


def family_for_app(app: dict) -> str | None:
    """应用条目所属族 id；未设置返回 None。"""
    if not isinstance(app, dict):
        return None
    fid = app.get(FAMILY_KEY)
    return fid if isinstance(fid, str) and fid else None

# -*- coding: utf-8 -*-
"""客户端设置：本机路径、账号与主页日更配置。

这些值全部可由「初始化本机环境」写入，也可以直接编辑 settings.json。
这里**不保存也不复制**任何 Cookie —— Cookie 始终留在抖音项目自己的
`Volume/settings.json` 或独立的 Cookie 文件里，客户端只存路径。
条数下限门禁已移除（2026-11-18 裁决）：分发场景无法预知用户收藏量级，
固定下限会误伤小库用户；部分采集的风险由《导出报告》的新增 / 取消差集揭示。
"""
import copy
import json
import os
import re
import uuid

from common import settings_path

HOMEPAGE_DEFAULTS = {
    "enabled": False,
    "auto_sync_on_start": True,
    "cookie_file": "Volume/cookie_zhishiku.txt",
    "relogin_script": "cdp_cookie_zhishiku.py",
    "post_sync_hook": "",
    "targets": [],
}

DEFAULTS = {
    "project_dir": "",      # TikTokDownloader 工作目录（含 extract_favorites.py 与 .venv）
    "python": "",           # 运行采集脚本的解释器；空 = 自动取 <project>/.venv/Scripts/python.exe
    "kb_dir": "",           # Obsidian 知识库目录；空 = 从 gen_obsidian.py / audit_obsidian.py 读取
    "kb_enabled": True,     # 整理后是否重建 Obsidian 知识库（需本机装 Obsidian 并有库）
    "obsidian_exe": "",     # Obsidian 主程序；空 = 自动检测
    "uke_dir": "",          # UKE 知识中枢仓库目录；空 = 环境变量与相邻目录自动探测
    "expect_sec_uid": "",   # 账号硬校验用：必须是这个账号
    "expect_nickname": "",
    "dest": "",             # 默认交付目录
    "frm": "",              # 上次发布时间范围（空 = 全部）
    "to": "",
    "auto_refresh_on_start": True,   # 打开软件时自动刷新本地数据
    "homepage_monitor": copy.deepcopy(HOMEPAGE_DEFAULTS),
}

_KEYS = tuple(DEFAULTS)
_BOOL_KEYS = ("kb_enabled", "auto_refresh_on_start")


def _to_bool(val, fallback=False):
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() not in ("0", "false", "no", "off", "")
    return fallback


def _safe_id(raw=""):
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(raw or "").strip()).strip("-_")
    return s[:40] if s else f"t-{uuid.uuid4().hex[:8]}"


def _extract_url(raw=""):
    """从粘贴的分享文案中提取纯净 http/https 链接，保留原有纯 URL。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.search(r"https?://[^\s<>\"']+", s)
    if not m:
        return s
    return m.group(0).rstrip(".,;:!?，。；：！？）)】]》>、")


VALID_SCHEDULES = ("auto", "daily", "3d", "weekly", "manual")


def normalize_target(raw):
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    url = _extract_url(raw.get("url") or "")
    script = str(raw.get("script") or "").strip()
    dest = str(raw.get("dest") or "").strip()
    mark = str(raw.get("mark") or "").strip()
    if not (name or url or script):
        return None
    tid = _safe_id(raw.get("id") or mark or name)
    sched = str(raw.get("schedule") or "auto").strip().lower()
    if sched not in VALID_SCHEDULES:
        sched = "auto"
    return {
        "id": tid,
        "name": name or mark or tid,
        "url": url,
        "mark": mark,
        "dest": dest,
        "script": script,
        "enabled": _to_bool(raw.get("enabled", True), True),
        "in_place": _to_bool(raw.get("in_place", False), False),
        "schedule": sched,
    }


def normalize_homepage_monitor(raw):
    out = copy.deepcopy(HOMEPAGE_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    out["enabled"] = _to_bool(raw.get("enabled", out["enabled"]), out["enabled"])
    out["auto_sync_on_start"] = _to_bool(
        raw.get("auto_sync_on_start", out["auto_sync_on_start"]),
        out["auto_sync_on_start"],
    )
    for k in ("cookie_file", "relogin_script", "post_sync_hook"):
        if isinstance(raw.get(k), str):
            out[k] = raw[k].strip()
    targets = []
    seen = set()
    for item in (raw.get("targets") or []):
        norm = normalize_target(item)
        if not norm:
            continue
        base_id = norm["id"]
        idx = 2
        while norm["id"] in seen:
            norm["id"] = f"{base_id[:36]}-{idx}"
            idx += 1
        seen.add(norm["id"])
        targets.append(norm)
    out["targets"] = targets
    return out


def load(path=None):
    path = path or settings_path()
    data = copy.deepcopy(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return data
    if not isinstance(raw, dict):
        return data
    for k in _KEYS:
        if k not in raw:
            continue
        if k in _BOOL_KEYS:
            data[k] = _to_bool(raw[k], data[k])
        elif k == "homepage_monitor":
            data[k] = normalize_homepage_monitor(raw[k])
        elif isinstance(raw[k], (str, int, float)):
            data[k] = raw[k]
    return data


def save(data, path=None):
    path = path or settings_path()
    payload = {}
    for k in _KEYS:
        if k == "homepage_monitor":
            payload[k] = normalize_homepage_monitor(data.get(k))
        elif k in _BOOL_KEYS:
            payload[k] = _to_bool(data.get(k, DEFAULTS[k]), DEFAULTS[k])
        else:
            payload[k] = data.get(k, DEFAULTS[k])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def update(**kw):
    data = load()
    for k, v in kw.items():
        if k in DEFAULTS:
            data[k] = v
    save(data)
    return data

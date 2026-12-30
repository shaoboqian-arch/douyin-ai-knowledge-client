# -*- coding: utf-8 -*-
"""主页状态持久化、目录/子目录推断、作品种子库与文件归档/原子写。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import config
import detect
import engine
from common import data_dir
import sys


from homepage_monitor_pkg.base import _facade, TIMEOUT_SECS


def state_path() -> str:
    env = os.environ.get("DYSYNC_HOMEPAGE_STATE")
    if env:
        return env
    return os.path.join(_facade().data_dir(), "homepage_state.json")


def load_state() -> dict:
    try:
        with open(_facade().state_path(), encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    p = _facade().state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _detect_target_subdir(dest: str, mark: str = "", name: str = "",
                          added_files: list[str] | None = None,
                          log_text: str = "") -> str:
    """推断目标在 dest 下的专属子目录名（如 UID..._发布作品）。"""
    if not dest or not os.path.isdir(dest):
        return ""
    # 1. 优先从本轮新增文件的顶层目录取（忽略 Data）
    top_dirs = []
    for rel in (added_files or []):
        parts = str(rel).replace("\\", "/").split("/")
        if len(parts) >= 2 and parts[0] and parts[0].lower() != "data":
            if parts[0] not in top_dirs:
                top_dirs.append(parts[0])
    if len(top_dirs) == 1 and os.path.isdir(os.path.join(dest, top_dirs[0])):
        return top_dirs[0]
    try:
        entries = [d for d in os.listdir(dest)
                   if d.lower() != "data" and os.path.isdir(os.path.join(dest, d))]
    except OSError:
        return ""
    # 2. 从日志里的 `ID：<uid>` 匹配 UID<uid>_*
    m = re.search(r"ID[：:]\s*(\d{5,})", str(log_text or ""))
    if m:
        prefix = f"UID{m.group(1)}_"
        hits = [d for d in entries if d.startswith(prefix)]
        if len(hits) == 1:
            return hits[0]
    # 3. 按 mark 或 name 匹配 UID*_<token>_*
    for tok in (_facade()._sanitize_mark(mark), _facade()._sanitize_mark(name)):
        if not tok:
            continue
        hits = [d for d in entries if d.startswith("UID") and f"_{tok}_" in d]
        if len(hits) == 1:
            return hits[0]
    return ""


def seed_existing_aweme_ids(project_dir: str, dest: str) -> int:
    """扫描 dest 下所有已存在的 19 位作品 ID，预登记进 DouK-Downloader.db 防止重复下载。"""
    if not project_dir or not dest or not os.path.isdir(dest):
        return 0
    db_path = os.path.join(project_dir, "Volume", "DouK-Downloader.db")
    if not os.path.isfile(db_path):
        return 0
    ids: set[str] = set()
    for _base, subdirs, files in os.walk(dest):
        for name in subdirs + files:
            for m in _facade().AWEME_RE.findall(name):
                ids.add(m)
    if not ids:
        return 0
    inserted = 0
    try:
        con = sqlite3.connect(db_path, timeout=15)
        try:
            cur = con.cursor()
            tables = {r[0] for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            if "download_data" not in tables:
                return 0
            before = cur.execute("SELECT COUNT(*) FROM download_data").fetchone()[0]
            cur.executemany(
                "INSERT OR IGNORE INTO download_data (ID) VALUES (?)",
                [(i,) for i in sorted(ids)],
            )
            con.commit()
            after = cur.execute("SELECT COUNT(*) FROM download_data").fetchone()[0]
            inserted = max(0, int(after) - int(before))
        finally:
            con.close()
    except Exception:
        return 0
    return inserted


def _unique_dest_path(folder: str, filename: str) -> str:
    target = os.path.join(folder, filename)
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(filename)
    idx = 2
    while True:
        cand = os.path.join(folder, f"{stem} ({idx}){ext}")
        if not os.path.exists(cand):
            return cand
        idx += 1


def _move_staged_into_dest(stage_dir: str, dest: str) -> list[str]:
    """把临时下载目录中的媒体文件直接归入 dest（原路径有 视频作品/图文作品 时自动分流）。"""
    if not stage_dir or not os.path.isdir(stage_dir) or not dest:
        return []
    os.makedirs(dest, exist_ok=True)
    has_video_dir = os.path.isdir(os.path.join(dest, "视频作品"))
    has_image_dir = os.path.isdir(os.path.join(dest, "图文作品"))
    use_typed_dirs = has_video_dir or has_image_dir
    moved: list[str] = []
    for base, dirs, files in os.walk(stage_dir):
        dirs[:] = [d for d in dirs if d.lower() != "data"]
        for fn in files:
            src = os.path.join(base, fn)
            ext = os.path.splitext(fn)[1].lower()
            if use_typed_dirs and ext in _facade().VIDEO_EXTS:
                out_folder = os.path.join(dest, "视频作品")
            elif use_typed_dirs and ext in _facade().IMAGE_EXTS:
                out_folder = os.path.join(dest, "图文作品")
            else:
                out_folder = dest
            os.makedirs(out_folder, exist_ok=True)
            dst = _facade()._unique_dest_path(out_folder, fn)
            shutil.move(src, dst)
            try:
                moved.append(os.path.relpath(dst, dest).replace("\\", "/"))
            except ValueError:
                moved.append(os.path.basename(dst))
    return moved


def resolve_cookie_path(project_dir: str, cookie_file: str) -> str:
    raw = str(cookie_file or "").strip()
    if not raw:
        return ""
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    if not project_dir:
        return ""
    return os.path.normpath(os.path.join(project_dir, raw))


def resolve_relogin_script(project_dir: str, rel_script: str) -> str:
    raw = str(rel_script or "").strip()
    if not raw:
        return ""
    p = raw if os.path.isabs(raw) else (os.path.join(project_dir, raw) if project_dir else "")
    p = os.path.normpath(p) if p else ""
    return p if (p and os.path.isfile(p)) else ""


def _read_cookie_nonempty(cookie_path: str) -> str:
    if not cookie_path or not os.path.isfile(cookie_path):
        return ""
    try:
        with open(cookie_path, encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return ""


def _snapshot_files(dest: str) -> set[str]:
    if not dest or not os.path.isdir(dest):
        return set()
    found: set[str] = set()
    for base, _dirs, files in os.walk(dest):
        for name in files:
            full = os.path.join(base, name)
            try:
                rel = os.path.relpath(full, dest)
            except ValueError:
                rel = name
            found.add(rel.replace("\\", "/"))
    return found


def _count_files(dest: str) -> int:
    if not dest or not os.path.isdir(dest):
        return 0
    total = 0
    for _base, _dirs, files in os.walk(dest):
        total += len(files)
    return total


def _atomic_write_bytes(path: str, payload: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".hp_tmp"
    with open(tmp, "wb") as f:
        f.write(payload)
    os.replace(tmp, path)


def _recover_backup_if_needed(settings_file: str, bak_file: str) -> None:
    if os.path.isfile(bak_file) and os.path.isfile(settings_file):
        # 上次若被强杀残留了备份，先不自动覆盖，避免误盖用户刚修改的正常配置；
        # 仅在本次正常恢复后由 finally 删除。
        return

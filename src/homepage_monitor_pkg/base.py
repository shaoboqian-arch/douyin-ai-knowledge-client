# -*- coding: utf-8 -*-
"""主页日更常量、探测脚本模板与纯时间/标记/冷却计算。"""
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


def _facade():
    """动态回查 homepage_monitor 薄门面，确保 patch(\"homepage_monitor.xxx\") 在运行时生效。"""
    mod = sys.modules.get('homepage_monitor')
    if mod is None:
        import homepage_monitor as mod
    return mod


TIMEOUT_SECS = 600


MAX_NEW_FILES = 50


CREATE_NO_WINDOW = 0x08000000


AWEME_RE = re.compile(r"(?<!\d)(7\d{18})(?!\d)")


SEC_UID_RE = re.compile(r"/user/([A-Za-z0-9_-]{20,})")


VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"}


_FAST_PROBE_SCRIPT = r"""
import asyncio, json, os, sqlite3, sys
from pathlib import Path

payload = json.loads(sys.stdin.read())
project_dir = Path(payload["project_dir"])
cookie_path = Path(payload["cookie_path"])
targets = payload["targets"]
sys.path.insert(0, str(project_dir))
cookie = cookie_path.read_text(encoding="utf-8-sig").strip()

known = set()
db_path = project_dir / "Volume" / "DouK-Downloader.db"
if db_path.is_file():
    try:
        con = sqlite3.connect(str(db_path), timeout=10)
        cur = con.cursor()
        known = {str(r[0]) for r in cur.execute("SELECT ID FROM download_data").fetchall()}
        con.close()
    except Exception:
        pass

async def main():
    from src.application.TikTokDownloader import TikTokDownloader
    from src.interface.account import Account
    out = {}
    async with TikTokDownloader() as app:
        app.check_config()
        await app.check_settings(False)
        try:
            await app.parameter.update_params()
        except Exception:
            pass
        app.parameter.max_retry = 1
        sem = asyncio.Semaphore(6)
        done_cnt = 0
        total_cnt = len(targets)
        async def check_one(t):
            nonlocal done_cnt
            tid = t["id"]
            sec = t["sec_uid"]
            earliest_ts = int(t.get("earliest_ts") or 0)
            async with sem:
                try:
                    posts = await asyncio.wait_for(
                        Account(app.parameter, cookie=cookie, sec_user_id=sec, tab="post", pages=1, count=18).run(single_page=True),
                        timeout=10,
                    )
                    if not isinstance(posts, list) or not posts:
                        out[tid] = {"probed": False, "unseen_count": -1}
                        return
                    ids = []
                    unseen = []
                    for p in posts:
                        if not isinstance(p, dict):
                            continue
                        vid = str(p.get("aweme_id") or "")
                        if not vid:
                            continue
                        ids.append(vid)
                        if vid in known:
                            continue
                        try:
                            ct = int(p.get("create_time") or 0)
                        except (TypeError, ValueError):
                            ct = 0
                        if earliest_ts <= 0 or ct <= 0 or ct >= earliest_ts:
                            unseen.append(vid)
                    out[tid] = {"probed": True, "unseen_count": len(unseen), "sample_count": len(ids)}
                except Exception:
                    out[tid] = {"probed": False, "unseen_count": -1}
                finally:
                    done_cnt += 1
                    print(f"HP_PROBE_PROGRESS={done_cnt}/{total_cnt}", flush=True)
        await asyncio.gather(*(check_one(t) for t in targets))
    print("HP_PROBE_JSON=" + json.dumps(out, ensure_ascii=False), flush=True)

asyncio.run(main())
"""


def _hidden_popen_kwargs() -> dict:
    """在 Windows 下完全隐藏后台子进程控制台窗口（不闪黑框）。"""
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {"creationflags": _facade().CREATE_NO_WINDOW, "startupinfo": si}


def _parse_dt(text: str) -> dt.datetime | None:
    s = str(text or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _extract_sec_uid(url: str) -> str:
    m = _facade().SEC_UID_RE.search(str(url or ""))
    return m.group(1) if m else ""


def cooldown_hours(target: dict, last_run: dict) -> tuple[int | None, str]:
    """返回 (冷却小时数或None表示仅手动, 计划标签)。"""
    sched = str(target.get("schedule") or "auto").strip().lower()
    if sched == "manual":
        return None, "仅手动"
    if sched == "daily":
        return 18, "每天"
    if sched == "3d":
        return 66, "每3天"
    if sched == "weekly":
        return 162, "每周"
    # 智能自动：未成功过立即到期；按连续无新增次数自动降频
    if not last_run or not last_run.get("ok"):
        return 0, "首次补齐"
    streak = int(last_run.get("no_new_streak") or 0)
    if streak >= 4:
        return 162, "自动·每周"
    if streak >= 2:
        return 66, "自动·每3天"
    return 18, "自动·每天"


def compute_due_info(target: dict, last_run: dict, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    if not target.get("enabled", True):
        return {"due": False, "interval_label": "已停用", "next_due_at": ""}
    hours, label = _facade().cooldown_hours(target, last_run)
    if hours is None:
        return {"due": False, "interval_label": label, "next_due_at": ""}
    if hours == 0 or not last_run or not last_run.get("ok"):
        return {"due": True, "interval_label": label, "next_due_at": "已到期"}
    last_dt = _facade()._parse_dt(last_run.get("finished_at") or "")
    if not last_dt:
        return {"due": True, "interval_label": label, "next_due_at": "已到期"}
    next_dt = last_dt + dt.timedelta(hours=hours)
    is_due = now >= next_dt
    return {
        "due": is_due,
        "interval_label": label,
        "next_due_at": "已到期" if is_due else next_dt.strftime("%m-%d %H:%M"),
    }


def _incremental_earliest(last_run: dict) -> str:
    if not last_run or not last_run.get("ok"):
        return ""
    last_dt = _facade()._parse_dt(last_run.get("finished_at") or "")
    if not last_dt:
        return ""
    cutoff = last_dt.date() - dt.timedelta(days=3)
    return cutoff.strftime("%Y/%m/%d")


def _earliest_to_timestamp(earliest: str) -> int:
    s = str(earliest or "").strip()
    if not s:
        return 0
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s[:10], fmt)
            return int(d.timestamp())
        except ValueError:
            continue
    return 0


def _now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest().upper()


def _safe_mark(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "").strip()).strip("_")
    return s[:48] or "target"


def _sanitize_mark(text: str) -> str:
    """仅去除 Windows 文件名禁用字符，保留中文与空串（空串让下载器直接用博主昵称）。"""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", s).strip(" ._")
    return s[:48]


def _parse_legacy_output(text: str) -> tuple[int | None, bool]:
    dl_exit = None
    restored = False
    for line in str(text or "").splitlines():
        s = line.strip()
        if s.startswith("DOWNLOAD_EXIT"):
            parts = s.split()
            if len(parts) >= 2:
                try:
                    dl_exit = int(parts[1])
                except ValueError:
                    dl_exit = None
        if s == "SETTINGS_RESTORED":
            restored = True
    return dl_exit, restored


def _update_streak(res: dict, prev_last: dict) -> dict:
    prev_streak = int((prev_last or {}).get("no_new_streak") or 0)
    if res.get("ok"):
        res["no_new_streak"] = 0 if int(res.get("new_count") or 0) > 0 else (prev_streak + 1)
    else:
        res["no_new_streak"] = prev_streak
    return res

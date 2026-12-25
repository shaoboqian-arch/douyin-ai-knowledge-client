# -*- coding: utf-8 -*-
"""多目标主页日更薄封装运行器（独立 Cookie，不混入收藏知识库）。

设计原则：
- 不在源码中写死任何个人路径、账号昵称或目标 URL；
- 不复制、不记录、不上传任何 Cookie 内容；
- 运行前备份 `Volume/settings.json` 原始字节与 SHA256，结束后在 `finally`
  中原子恢复并二次校验哈希；
- 与收藏同步及每周增量共用 `engine.ProjectLock(project_dir, kind="client")`。
"""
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
    return {"creationflags": CREATE_NO_WINDOW, "startupinfo": si}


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
    m = SEC_UID_RE.search(str(url or ""))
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
    hours, label = cooldown_hours(target, last_run)
    if hours is None:
        return {"due": False, "interval_label": label, "next_due_at": ""}
    if hours == 0 or not last_run or not last_run.get("ok"):
        return {"due": True, "interval_label": label, "next_due_at": "已到期"}
    last_dt = _parse_dt(last_run.get("finished_at") or "")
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
    last_dt = _parse_dt(last_run.get("finished_at") or "")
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


def state_path() -> str:
    env = os.environ.get("DYSYNC_HOMEPAGE_STATE")
    if env:
        return env
    return os.path.join(data_dir(), "homepage_state.json")


def load_state() -> dict:
    try:
        with open(state_path(), encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    p = state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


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
    for tok in (_sanitize_mark(mark), _sanitize_mark(name)):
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
            for m in AWEME_RE.findall(name):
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
            if use_typed_dirs and ext in VIDEO_EXTS:
                out_folder = os.path.join(dest, "视频作品")
            elif use_typed_dirs and ext in IMAGE_EXTS:
                out_folder = os.path.join(dest, "图文作品")
            else:
                out_folder = dest
            os.makedirs(out_folder, exist_ok=True)
            dst = _unique_dest_path(out_folder, fn)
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


def _wait_process(proc: subprocess.Popen, cancel=None, timeout: int = TIMEOUT_SECS) -> tuple[int | None, str]:
    deadline = time.monotonic() + max(1, int(timeout))
    while True:
        rc = proc.poll()
        if rc is not None:
            return rc, ""
        if cancel is not None and cancel.is_set():
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            return None, "cancelled"
        if time.monotonic() >= deadline:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            return None, "timeout"
        time.sleep(0.25)


def refresh_counts(cfg: dict | None = None) -> dict:
    """只读刷新主页日更状态与各目标本地文件数，不联网、不改文件。"""
    cfg = cfg or config.load()
    hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    project = (cfg.get("project_dir") or "").strip()
    py = detect.resolve_python(project, cfg.get("python", "")) if project else ""
    cookie_path = resolve_cookie_path(project, hp.get("cookie_file", ""))
    cookie_ok = bool(_read_cookie_nonempty(cookie_path))
    relogin_path = resolve_relogin_script(project, hp.get("relogin_script", ""))
    saved = load_state()
    by_id = saved.get("targets") if isinstance(saved.get("targets"), dict) else {}
    last_run_id = str(saved.get("last_run_id") or "").strip()

    def _parse_ts(val: str) -> float:
        s = str(val or "").strip()
        if not s:
            return 0.0
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return dt.datetime.strptime(s[:19], fmt).timestamp()
            except ValueError:
                pass
        return 0.0

    # 判定属于最近一轮批次的目标 ID 集合（优先 run_id；兼容旧版无 last_run_id 时按完成时间聚类）
    last_run_ids: set[str] = set()
    if last_run_id:
        for tid_k, rec in by_id.items():
            if isinstance(rec, dict) and str(rec.get("run_id") or "").strip() == last_run_id:
                last_run_ids.add(tid_k)
    elif by_id:
        timed = []
        for tid_k, rec in by_id.items():
            if isinstance(rec, dict) and rec.get("finished_at"):
                ts_val = _parse_ts(rec.get("finished_at"))
                if ts_val > 0:
                    timed.append((ts_val, tid_k))
        if timed:
            timed.sort(reverse=True)
            anchor_ts = timed[0][0]
            saved_last_ts = _parse_ts(saved.get("last_run_at") or "")
            if saved_last_ts > 0 and abs(saved_last_ts - anchor_ts) <= 1800:
                anchor_ts = max(anchor_ts, saved_last_ts)
            prev_ts = anchor_ts
            for ts_val, tid_k in timed:
                if prev_ts - ts_val <= 1800:
                    last_run_ids.add(tid_k)
                    prev_ts = ts_val
                else:
                    break

    targets_out = []
    seen_dests: set[str] = set()
    total_files = 0
    enabled_count = 0
    due_count = 0
    total_new = 0
    any_error = False
    now_dt = dt.datetime.now()
    for t in hp.get("targets") or []:
        dest = (t.get("dest") or "").strip()
        dest_exists = bool(dest and os.path.isdir(dest))
        if dest_exists:
            norm_dest = os.path.normcase(os.path.abspath(dest))
            if norm_dest not in seen_dests:
                seen_dests.add(norm_dest)
                total_files += _count_files(dest)
        if t.get("enabled"):
            enabled_count += 1
        last = by_id.get(t["id"]) if isinstance(by_id.get(t["id"]), dict) else {}
        if last and last.get("ok") is False:
            any_error = True
        in_last_run = t["id"] in last_run_ids
        current_new = int(last.get("new_count") or 0) if (in_last_run and last and last.get("ok") is True) else 0
        total_new += current_new
        due_info = compute_due_info(t, last, now=now_dt)
        if due_info["due"]:
            due_count += 1
        if t.get("in_place"):
            subdir = ""
            target_dir = dest
            fcount = _count_files(dest) if dest_exists else 0
        else:
            subdir = str(last.get("subdir") or "").strip() if last else ""
            if dest_exists and (not subdir or not os.path.isdir(os.path.join(dest, subdir))):
                subdir = _detect_target_subdir(
                    dest,
                    mark=t.get("mark", ""),
                    name=t.get("name", ""),
                    added_files=last.get("new_files") if last else None,
                )
            if dest_exists and subdir and os.path.isdir(os.path.join(dest, subdir)):
                target_dir = os.path.join(dest, subdir)
                fcount = _count_files(target_dir)
            else:
                target_dir = dest
                fcount = _count_files(dest) if dest_exists else 0
        targets_out.append({
            **t,
            "dest_exists": dest_exists,
            "subdir": subdir,
            "target_dir": target_dir,
            "file_count": fcount,
            "last_run": last,
            "in_last_run": in_last_run,
            "current_new_count": current_new,
            "due": due_info["due"],
            "interval_label": due_info["interval_label"],
            "next_due_at": due_info["next_due_at"],
        })

    return {
        "enabled": bool(hp.get("enabled")),
        "auto_sync_on_start": bool(hp.get("auto_sync_on_start", True)),
        "cookie_file": hp.get("cookie_file", ""),
        "cookie_path": cookie_path,
        "cookie_ok": cookie_ok,
        "relogin_available": bool(relogin_path),
        "project_ok": bool(project and os.path.isdir(project)),
        "python_ok": bool(py and os.path.isfile(py)),
        "lock_holder": engine.lock_status(project) if project else "",
        "target_count": len(targets_out),
        "enabled_count": enabled_count,
        "due_count": due_count,
        "total_files": total_files,
        "total_new": total_new,
        "last_run_id": last_run_id,
        "any_error": any_error,
        "last_run_at": saved.get("last_run_at", ""),
        "last_summary": saved.get("last_summary", ""),
        "settings_sha_ok": saved.get("settings_sha_ok", None),
        "targets": targets_out,
    }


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


def run_target(target: dict, project_dir: str, python_exe: str, cookie_path: str,
               cancel=None, on_progress=None, timeout: int = TIMEOUT_SECS,
               earliest: str = "") -> dict:
    """运行单个主页日更目标，结束后严格原子恢复 `Volume/settings.json` 并校验 SHA256。"""
    tid = target.get("id") or ""
    name = target.get("name") or tid
    dest = (target.get("dest") or "").strip()
    url = (target.get("url") or "").strip()
    script_rel = (target.get("script") or "").strip()
    mark = _sanitize_mark(target.get("mark") or "")
    in_place = bool(target.get("in_place"))
    started_at = _now_str()

    def fail(code: str, message: str, **extra) -> dict:
        out = {
            "ok": False,
            "id": tid,
            "name": name,
            "error_code": code,
            "error": message,
            "started_at": started_at,
            "finished_at": _now_str(),
            "before_files": 0,
            "after_files": _count_files(dest) if dest else 0,
            "new_count": 0,
            "new_files": [],
            "settings_restored": True,
            "settings_sha_ok": True,
        }
        out.update(extra)
        return out

    if not project_dir or not os.path.isdir(project_dir):
        return fail("path", "项目目录不存在，请先在设置中配置")
    if not python_exe or not os.path.isfile(python_exe):
        return fail("path", "未找到项目 .venv Python 解释器")
    if not dest:
        return fail("path", "未设置输出目录")
    parent_drive, _ = os.path.splitdrive(dest)
    if parent_drive and not os.path.exists(parent_drive + os.sep):
        return fail("path", f"输出盘符不可用：{parent_drive}")
    isolated = _read_cookie_nonempty(cookie_path)
    if not isolated:
        return fail("cookie", "独立 Cookie 文件缺失或为空，请先点击「续登主页 Cookie」")

    settings_file = os.path.join(project_dir, "Volume", "settings.json")
    if not os.path.isfile(settings_file):
        return fail("path", "缺少 Volume/settings.json")

    if on_progress:
        on_progress(f"正在巡检：{name}…")

    with open(settings_file, "rb") as f:
        orig_raw = f.read()
    orig_sha = _sha256_bytes(orig_raw)
    bak_file = os.path.join(project_dir, "Volume", ".settings.json.hp_bak")
    _recover_backup_if_needed(settings_file, bak_file)
    if not os.path.isfile(bak_file):
        try:
            _atomic_write_bytes(bak_file, orig_raw)
        except OSError:
            pass

    before_set = set() if in_place else _snapshot_files(dest)
    before_count = 0 if in_place else len(before_set)
    log_path = os.path.join(data_dir(), f"_hp_{_safe_mark(tid)}.log")
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    dl_exit: int | None = None
    legacy_restored = True
    err_code = ""
    err_msg = ""
    stage_dir = ""
    moved_files: list[str] = []

    try:
        if url:
            main_py = os.path.join(project_dir, "main.py")
            if not os.path.isfile(main_py):
                err_code, err_msg = "path", "项目目录缺少 main.py"
            else:
                os.makedirs(dest, exist_ok=True)
                cfg_data = json.loads(orig_raw.decode("utf-8-sig"))
                if in_place:
                    seed_existing_aweme_ids(project_dir, dest)
                    stage_dir = os.path.join(data_dir(), f"_hp_stage_{_safe_mark(tid)}")
                    if os.path.isdir(stage_dir):
                        shutil.rmtree(stage_dir, ignore_errors=True)
                    os.makedirs(stage_dir, exist_ok=True)
                    cfg_data["root"] = os.path.normpath(stage_dir)
                    cfg_data["folder_mode"] = False
                else:
                    cfg_data["root"] = os.path.normpath(dest)
                cfg_data["cookie"] = isolated
                cfg_data["download"] = True
                cfg_data["run_command"] = "5 1 1 Q"
                cfg_data["accounts_urls"] = [{
                    "mark": mark,
                    "url": url,
                    "tab": "post",
                    "earliest": str(earliest or "").strip(),
                    "latest": "",
                    "enable": True,
                }]
                _atomic_write_bytes(
                    settings_file,
                    (json.dumps(cfg_data, indent=4, ensure_ascii=False) + "\n").encode("utf-8"),
                )
                with open(log_path, "w", encoding="utf-8") as logf:
                    proc = subprocess.Popen(
                        [python_exe, main_py],
                        cwd=project_dir,
                        env=env,
                        stdout=logf,
                        stderr=subprocess.STDOUT,
                        **_hidden_popen_kwargs(),
                    )
                    rc, wait_err = _wait_process(proc, cancel=cancel, timeout=timeout)
                if wait_err == "cancelled":
                    err_code, err_msg = "cancelled", "已取消巡检"
                elif wait_err == "timeout":
                    err_code, err_msg = "timeout", f"巡检超时（>{timeout}s）"
                else:
                    dl_exit = rc
                    if rc != 0:
                        err_code, err_msg = "script_error", f"下载器退出码非 0（exit={rc}）"
                    elif in_place and stage_dir:
                        moved_files = _move_staged_into_dest(stage_dir, dest)
        elif script_rel:
            sp = script_rel if os.path.isabs(script_rel) else os.path.join(project_dir, script_rel)
            if not os.path.isfile(sp):
                err_code, err_msg = "path", f"找不到目标脚本：{script_rel}"
            else:
                with open(log_path, "w", encoding="utf-8") as logf:
                    proc = subprocess.Popen(
                        [python_exe, sp],
                        cwd=project_dir,
                        env=env,
                        stdout=logf,
                        stderr=subprocess.STDOUT,
                        **_hidden_popen_kwargs(),
                    )
                    rc, wait_err = _wait_process(proc, cancel=cancel, timeout=timeout)
                if wait_err == "cancelled":
                    err_code, err_msg = "cancelled", "已取消巡检"
                elif wait_err == "timeout":
                    err_code, err_msg = "timeout", f"脚本超时（>{timeout}s）"
                else:
                    text = ""
                    try:
                        with open(log_path, encoding="utf-8", errors="replace") as rf:
                            text = rf.read()
                    except OSError:
                        pass
                    parsed_exit, parsed_restored = _parse_legacy_output(text)
                    dl_exit = parsed_exit if parsed_exit is not None else rc
                    legacy_restored = parsed_restored
                    if rc != 0 or dl_exit != 0:
                        err_code, err_msg = "script_error", f"脚本执行异常（exit={dl_exit}）"
                    elif not legacy_restored:
                        err_code, err_msg = "restore_error", "脚本未确认恢复 settings.json"
        else:
            err_code, err_msg = "path", "目标缺少主页链接或脚本路径"
    except Exception as exc:
        err_code, err_msg = "script_error", f"{type(exc).__name__}: {exc}"
    finally:
        settings_sha_ok = False
        restored = False
        try:
            _atomic_write_bytes(settings_file, orig_raw)
            with open(settings_file, "rb") as vf:
                after_sha = _sha256_bytes(vf.read())
            settings_sha_ok = (after_sha == orig_sha)
            restored = settings_sha_ok
            if settings_sha_ok and os.path.isfile(bak_file):
                os.remove(bak_file)
        except OSError as exc:
            err_code = err_code or "restore_error"
            err_msg = err_msg or f"恢复 settings.json 失败：{exc}"
        if stage_dir and os.path.isdir(stage_dir):
            shutil.rmtree(stage_dir, ignore_errors=True)

    if in_place:
        after_count = _count_files(dest)
        before_count = max(0, after_count - len(moved_files))
        added = sorted(moved_files)
    else:
        after_set = _snapshot_files(dest)
        after_count = len(after_set)
        added = sorted(after_set - before_set)
    log_text = ""
    try:
        if os.path.isfile(log_path):
            with open(log_path, encoding="utf-8", errors="replace") as rf:
                log_text = rf.read()
    except OSError:
        pass
    subdir = "" if in_place else _detect_target_subdir(dest, mark=mark, name=name, added_files=added, log_text=log_text)
    ok = (not err_code) and settings_sha_ok and legacy_restored
    if not settings_sha_ok and not err_code:
        err_code, err_msg = "restore_error", "settings.json SHA256 校验不一致"

    return {
        "ok": ok,
        "id": tid,
        "name": name,
        "dest": dest,
        "subdir": subdir,
        "download_exit": dl_exit,
        "error_code": err_code,
        "error": err_msg,
        "started_at": started_at,
        "finished_at": _now_str(),
        "before_files": before_count,
        "after_files": after_count,
        "new_count": len(added),
        "new_files": added[:MAX_NEW_FILES],
        "settings_restored": restored,
        "settings_sha_ok": settings_sha_ok,
        "settings_sha_prefix": orig_sha[:12],
    }


def _fast_probe_targets(targets: list[dict], project_dir: str, python_exe: str,
                        cookie_path: str, cancel=None, on_progress=None,
                        script_override: str | None = None,
                        timeout_secs: float = 75.0) -> dict:
    """单进程隐藏快速探测首页 18 条作品 ID（含 earliest 过滤、流式进度与秒级取消）。"""
    probe_items = []
    for t in targets:
        sec = _extract_sec_uid(t.get("url") or "")
        if sec:
            probe_items.append({
                "id": t["id"],
                "sec_uid": sec,
                "earliest_ts": int(t.get("earliest_ts") or 0),
            })
    if not probe_items or not _read_cookie_nonempty(cookie_path):
        return {}
    if not python_exe or not os.path.isfile(python_exe):
        return {}
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    inp = json.dumps({
        "project_dir": project_dir,
        "cookie_path": cookie_path,
        "targets": probe_items,
    }, ensure_ascii=False)
    lines: list[str] = []
    try:
        proc = subprocess.Popen(
            [python_exe, "-c", script_override if script_override is not None else _FAST_PROBE_SCRIPT],
            cwd=project_dir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **_hidden_popen_kwargs(),
        )
        if proc.stdin:
            try:
                proc.stdin.write(inp)
                proc.stdin.flush()
            except OSError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        def _reader():
            if not proc.stdout:
                return
            try:
                for raw_line in proc.stdout:
                    s = raw_line.rstrip("\r\n")
                    lines.append(s)
                    if s.startswith("HP_PROBE_PROGRESS=") and on_progress:
                        prog = s[len("HP_PROBE_PROGRESS="):].strip()
                        try:
                            on_progress(f"正在快速探测新作品：{prog}…")
                        except Exception:
                            pass
            except (OSError, ValueError):
                pass

        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()
        deadline = time.monotonic() + max(1.0, float(timeout_secs))
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                reader.join(timeout=1.0)
                return {}
            if time.monotonic() >= deadline:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                reader.join(timeout=1.0)
                return {}
            time.sleep(0.15)
        reader.join(timeout=2.0)
    except Exception:
        return {}
    for line in reversed(lines):
        if line.startswith("HP_PROBE_JSON="):
            try:
                data = json.loads(line[len("HP_PROBE_JSON="):])
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}
    return {}


def _update_streak(res: dict, prev_last: dict) -> dict:
    prev_streak = int((prev_last or {}).get("no_new_streak") or 0)
    if res.get("ok"):
        res["no_new_streak"] = 0 if int(res.get("new_count") or 0) > 0 else (prev_streak + 1)
    else:
        res["no_new_streak"] = prev_streak
    return res


def _run_post_sync_hook(hp: dict, python_exe: str = "", timeout: int = 60) -> dict:
    """主页日更收尾后静默执行可选的外部刷新脚本（失败不影响主流程）。"""
    hook = str((hp or {}).get("post_sync_hook") or "").strip()
    if not hook or not os.path.isfile(hook):
        return {"ran": False, "ok": True, "skipped": True}
    ext = os.path.splitext(hook)[1].lower()
    if ext == ".py":
        py = ""
        if python_exe and os.path.isfile(python_exe):
            py = python_exe
        elif not getattr(sys, "frozen", False):
            py = sys.executable
        else:
            py = shutil.which("python") or ""
        if not py:
            return {"ran": False, "ok": False, "error": "未找到 Python 解释器"}
        cmd = [py, hook]
    elif ext in (".bat", ".cmd"):
        cmd = ["cmd.exe", "/c", hook]
    else:
        cmd = [hook]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["DYSYNC_SETTINGS_PATH"] = config.settings_path()
    env["DYSYNC_HOMEPAGE_STATE_PATH"] = state_path()
    try:
        proc = subprocess.run(
            cmd,
            cwd=os.path.dirname(os.path.abspath(hook)),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_hidden_popen_kwargs(),
        )
        return {"ran": True, "ok": proc.returncode == 0, "exit": proc.returncode}
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "error": f"钩子超时（>{timeout}s）"}
    except Exception as exc:
        return {"ran": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def run_all(cfg: dict | None = None, target_id: str | None = None,
            cancel=None, on_progress=None, only_due: bool = False,
            on_target_start=None, on_target_done=None) -> dict:
    """持有项目互斥体按巡检计划执行单个、到期或全部已启用主页日更目标。"""
    cfg = cfg or config.load()
    hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    project = (cfg.get("project_dir") or "").strip()
    if not project or not os.path.isdir(project):
        return {"ok": False, "error_code": "path", "error": "项目目录未配置或不存在", "results": []}

    saved = load_state()
    saved_targets = saved.get("targets") if isinstance(saved.get("targets"), dict) else {}
    targets = hp.get("targets") or []
    if target_id:
        selected = [t for t in targets if t["id"] == target_id]
        if not selected:
            return {"ok": False, "error_code": "path", "error": f"找不到目标：{target_id}", "results": []}
    else:
        enabled = [t for t in targets if t.get("enabled")]
        if not enabled:
            return {"ok": True, "skipped": True, "summary": "暂无启用的主页日更目标", "results": [], "new_total": 0}
        if only_due:
            now_dt = dt.datetime.now()
            selected = [t for t in enabled if compute_due_info(t, saved_targets.get(t["id"]) or {}, now=now_dt)["due"]]
            if not selected:
                return {"ok": True, "skipped": True, "summary": "全部目标均在巡检冷却期内，本次跳过", "results": [], "new_total": 0}
        else:
            selected = enabled

    lock = engine.ProjectLock(project, kind="client")
    lock_err = lock.acquire()
    if lock_err:
        return {"ok": False, "error_code": "locked", "error": lock_err, "results": []}

    py = detect.resolve_python(project, cfg.get("python", ""))
    cookie_path = resolve_cookie_path(project, hp.get("cookie_file", ""))
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:19]
    results = []
    skipped_fast = 0
    pending_fast_saves = 0
    saved["last_run_id"] = run_id
    saved["last_summary"] = f"正在巡检 {len(selected)} 个目标…"
    save_state(saved)
    try:
        # 仅对已成功同步过的增量目标做单进程快速探测（附带 earliest_ts 防误报空跑）
        inc_candidates = []
        for t in selected:
            prev_rec = saved_targets.get(t["id"]) or {}
            if prev_rec.get("ok") and _extract_sec_uid(t.get("url") or ""):
                earliest_str = _incremental_earliest(prev_rec)
                inc_candidates.append({
                    **t,
                    "earliest_ts": _earliest_to_timestamp(earliest_str),
                })
        probe_map = {}
        if len(inc_candidates) >= 2 and not (cancel is not None and cancel.is_set()):
            if on_progress:
                on_progress(f"正在快速探测新作品：0/{len(inc_candidates)}…")
            probe_map = _fast_probe_targets(
                inc_candidates, project, py, cookie_path,
                cancel=cancel, on_progress=on_progress,
            )

        for idx, t in enumerate(selected, 1):
            if cancel is not None and cancel.is_set():
                break
            if on_target_start:
                on_target_start(t["id"])
            prev_last = saved_targets.get(t["id"]) or {}
            pr = probe_map.get(t["id"]) or {}
            if pr.get("probed") is True and pr.get("unseen_count") == 0:
                now_s = _now_str()
                dest = (t.get("dest") or "").strip()
                fcount = _count_files(dest) if (dest and os.path.isdir(dest)) else 0
                res = _update_streak({
                    "ok": True,
                    "id": t["id"],
                    "name": t["name"],
                    "dest": dest,
                    "subdir": "" if t.get("in_place") else str(prev_last.get("subdir") or ""),
                    "download_exit": 0,
                    "error_code": "",
                    "error": "",
                    "started_at": now_s,
                    "finished_at": now_s,
                    "before_files": fcount,
                    "after_files": fcount,
                    "new_count": 0,
                    "new_files": [],
                    "fast_probe": True,
                    "run_id": run_id,
                    "settings_restored": True,
                    "settings_sha_ok": True,
                }, prev_last)
                skipped_fast += 1
                pending_fast_saves += 1
                results.append(res)
                saved_targets[t["id"]] = res
                saved["targets"] = saved_targets
                saved["last_run_id"] = run_id
                saved["last_run_at"] = now_s
                saved["last_run_new"] = sum(int(r.get("new_count") or 0) for r in results)
                if pending_fast_saves >= 5 or idx == len(selected):
                    save_state(saved)
                    pending_fast_saves = 0
                if on_target_done:
                    on_target_done(res)
                continue

            if pending_fast_saves > 0:
                save_state(saved)
                pending_fast_saves = 0
            earliest = _incremental_earliest(prev_last) if prev_last.get("ok") else ""
            if on_progress:
                on_progress(f"[{idx}/{len(selected)}] 正在巡检：{t['name']}…")
            res = run_target(t, project, py, cookie_path, cancel=cancel, on_progress=on_progress, earliest=earliest)
            res["run_id"] = run_id
            res = _update_streak(res, prev_last)
            results.append(res)
            saved_targets[t["id"]] = res
            saved["targets"] = saved_targets
            saved["last_run_id"] = run_id
            saved["last_run_at"] = res.get("finished_at") or _now_str()
            saved["last_run_new"] = sum(int(r.get("new_count") or 0) for r in results)
            saved["settings_sha_ok"] = bool(res.get("settings_sha_ok"))
            save_state(saved)
            if on_target_done:
                on_target_done(res)
    finally:
        lock.release()

    new_total = sum(int(r.get("new_count") or 0) for r in results)
    all_ok = bool(results) and all(r.get("ok") for r in results)
    failed = [r for r in results if not r.get("ok")]
    if all_ok:
        extra = f"（{skipped_fast} 个无新作品秒跳过）" if skipped_fast else ""
        summary = f"已完成 {len(results)} 个目标 · 新增 {new_total} 个文件{extra}"
    elif failed:
        summary = f"{len(failed)}/{len(results)} 个目标失败：{failed[0].get('error') or '未知错误'}"
    else:
        summary = "已取消"

    saved["last_run_id"] = run_id
    saved["last_run_new"] = new_total
    saved["last_summary"] = summary
    saved["last_run_at"] = _now_str()
    save_state(saved)

    hook_res = _run_post_sync_hook(hp, python_exe=py) if results else {"ran": False, "ok": True, "skipped": True}

    return {
        "ok": all_ok,
        "summary": summary,
        "new_total": new_total,
        "fast_skipped": skipped_fast,
        "settings_sha_ok": all(r.get("settings_sha_ok") for r in results) if results else True,
        "hook": hook_res,
        "results": results,
    }


def refresh_cookie(cfg: dict | None = None) -> dict:
    """调用独立的 zhishiku Cookie 续登脚本，不碰收藏链路 Cookie。"""
    cfg = cfg or config.load()
    hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    project = (cfg.get("project_dir") or "").strip()
    if not project or not os.path.isdir(project):
        return {"ok": False, "error": "请先配置有效的项目目录"}
    py = detect.resolve_python(project, cfg.get("python", ""))
    if not py or not os.path.isfile(py):
        return {"ok": False, "error": "未找到项目 .venv 解释器"}
    script = resolve_relogin_script(project, hp.get("relogin_script", ""))
    if not script:
        return {"ok": False, "error": "当前项目未找到独立续登脚本（cdp_cookie_zhishiku.py）"}
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            [py, script],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=930,
        )
        if proc.returncode == 0:
            return {"ok": True, "message": "独立主页 Cookie 已更新"}
        tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()[-2:]
        return {"ok": False, "error": " / ".join(tail) or f"续登未完成（exit={proc.returncode}）"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "扫码续登超时"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

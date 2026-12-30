# -*- coding: utf-8 -*-
"""只读汇总刷新、外部收尾钩子、批量巡检编排与独立 Cookie 续登。"""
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


def refresh_counts(cfg: dict | None = None) -> dict:
    """只读刷新主页日更状态与各目标本地文件数，不联网、不改文件。"""
    cfg = cfg or _facade().config.load()
    hp = _facade().config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    project = (cfg.get("project_dir") or "").strip()
    py = _facade().detect.resolve_python(project, cfg.get("python", "")) if project else ""
    cookie_path = _facade().resolve_cookie_path(project, hp.get("cookie_file", ""))
    cookie_ok = bool(_facade()._read_cookie_nonempty(cookie_path))
    relogin_path = _facade().resolve_relogin_script(project, hp.get("relogin_script", ""))
    saved = _facade().load_state()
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
                total_files += _facade()._count_files(dest)
        if t.get("enabled"):
            enabled_count += 1
        last = by_id.get(t["id"]) if isinstance(by_id.get(t["id"]), dict) else {}
        if last and last.get("ok") is False:
            any_error = True
        in_last_run = t["id"] in last_run_ids
        current_new = int(last.get("new_count") or 0) if (in_last_run and last and last.get("ok") is True) else 0
        total_new += current_new
        due_info = _facade().compute_due_info(t, last, now=now_dt)
        if due_info["due"]:
            due_count += 1
        if t.get("in_place"):
            subdir = ""
            target_dir = dest
            fcount = _facade()._count_files(dest) if dest_exists else 0
        else:
            subdir = str(last.get("subdir") or "").strip() if last else ""
            if dest_exists and (not subdir or not os.path.isdir(os.path.join(dest, subdir))):
                subdir = _facade()._detect_target_subdir(
                    dest,
                    mark=t.get("mark", ""),
                    name=t.get("name", ""),
                    added_files=last.get("new_files") if last else None,
                )
            if dest_exists and subdir and os.path.isdir(os.path.join(dest, subdir)):
                target_dir = os.path.join(dest, subdir)
                fcount = _facade()._count_files(target_dir)
            else:
                target_dir = dest
                fcount = _facade()._count_files(dest) if dest_exists else 0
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
        "lock_holder": _facade().engine.lock_status(project) if project else "",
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
    env["DYSYNC_SETTINGS_PATH"] = _facade().config.settings_path()
    env["DYSYNC_HOMEPAGE_STATE_PATH"] = _facade().state_path()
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
            **_facade()._hidden_popen_kwargs(),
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
    cfg = cfg or _facade().config.load()
    hp = _facade().config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    project = (cfg.get("project_dir") or "").strip()
    if not project or not os.path.isdir(project):
        return {"ok": False, "error_code": "path", "error": "项目目录未配置或不存在", "results": []}

    saved = _facade().load_state()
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
            selected = [t for t in enabled if _facade().compute_due_info(t, saved_targets.get(t["id"]) or {}, now=now_dt)["due"]]
            if not selected:
                return {"ok": True, "skipped": True, "summary": "全部目标均在巡检冷却期内，本次跳过", "results": [], "new_total": 0}
        else:
            selected = enabled

    lock = _facade().engine.ProjectLock(project, kind="client")
    lock_err = lock.acquire()
    if lock_err:
        return {"ok": False, "error_code": "locked", "error": lock_err, "results": []}

    py = _facade().detect.resolve_python(project, cfg.get("python", ""))
    cookie_path = _facade().resolve_cookie_path(project, hp.get("cookie_file", ""))
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:19]
    results = []
    skipped_fast = 0
    pending_fast_saves = 0
    saved["last_run_id"] = run_id
    saved["last_summary"] = f"正在巡检 {len(selected)} 个目标…"
    _facade().save_state(saved)
    try:
        # 仅对已成功同步过的增量目标做单进程快速探测（附带 earliest_ts 防误报空跑）
        inc_candidates = []
        for t in selected:
            prev_rec = saved_targets.get(t["id"]) or {}
            if prev_rec.get("ok") and _facade()._extract_sec_uid(t.get("url") or ""):
                earliest_str = _facade()._incremental_earliest(prev_rec)
                inc_candidates.append({
                    **t,
                    "earliest_ts": _facade()._earliest_to_timestamp(earliest_str),
                })
        probe_map = {}
        if len(inc_candidates) >= 2 and not (cancel is not None and cancel.is_set()):
            if on_progress:
                on_progress(f"正在快速探测新作品：0/{len(inc_candidates)}…")
            probe_map = _facade()._fast_probe_targets(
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
                now_s = _facade()._now_str()
                dest = (t.get("dest") or "").strip()
                fcount = _facade()._count_files(dest) if (dest and os.path.isdir(dest)) else 0
                res = _facade()._update_streak({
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
                    _facade().save_state(saved)
                    pending_fast_saves = 0
                if on_target_done:
                    on_target_done(res)
                continue

            if pending_fast_saves > 0:
                _facade().save_state(saved)
                pending_fast_saves = 0
            earliest = _facade()._incremental_earliest(prev_last) if prev_last.get("ok") else ""
            if on_progress:
                on_progress(f"[{idx}/{len(selected)}] 正在巡检：{t['name']}…")
            res = _facade().run_target(t, project, py, cookie_path, cancel=cancel, on_progress=on_progress, earliest=earliest)
            res["run_id"] = run_id
            res = _facade()._update_streak(res, prev_last)
            results.append(res)
            saved_targets[t["id"]] = res
            saved["targets"] = saved_targets
            saved["last_run_id"] = run_id
            saved["last_run_at"] = res.get("finished_at") or _facade()._now_str()
            saved["last_run_new"] = sum(int(r.get("new_count") or 0) for r in results)
            saved["settings_sha_ok"] = bool(res.get("settings_sha_ok"))
            _facade().save_state(saved)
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
    saved["last_run_at"] = _facade()._now_str()
    _facade().save_state(saved)

    hook_res = _facade()._run_post_sync_hook(hp, python_exe=py) if results else {"ran": False, "ok": True, "skipped": True}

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
    cfg = cfg or _facade().config.load()
    hp = _facade().config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    project = (cfg.get("project_dir") or "").strip()
    if not project or not os.path.isdir(project):
        return {"ok": False, "error": "请先配置有效的项目目录"}
    py = _facade().detect.resolve_python(project, cfg.get("python", ""))
    if not py or not os.path.isfile(py):
        return {"ok": False, "error": "未找到项目 .venv 解释器"}
    script = _facade().resolve_relogin_script(project, hp.get("relogin_script", ""))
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

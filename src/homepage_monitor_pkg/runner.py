# -*- coding: utf-8 -*-
"""子进程等待/取消/超时、单目标巡检与快速首页探测。"""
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


def run_target(target: dict, project_dir: str, python_exe: str, cookie_path: str,
               cancel=None, on_progress=None, timeout: int = TIMEOUT_SECS,
               earliest: str = "") -> dict:
    """运行单个主页日更目标，结束后严格原子恢复 `Volume/settings.json` 并校验 SHA256。"""
    tid = target.get("id") or ""
    name = target.get("name") or tid
    dest = (target.get("dest") or "").strip()
    url = (target.get("url") or "").strip()
    script_rel = (target.get("script") or "").strip()
    mark = _facade()._sanitize_mark(target.get("mark") or "")
    in_place = bool(target.get("in_place"))
    started_at = _facade()._now_str()

    def fail(code: str, message: str, **extra) -> dict:
        out = {
            "ok": False,
            "id": tid,
            "name": name,
            "error_code": code,
            "error": message,
            "started_at": started_at,
            "finished_at": _facade()._now_str(),
            "before_files": 0,
            "after_files": _facade()._count_files(dest) if dest else 0,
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
    isolated = _facade()._read_cookie_nonempty(cookie_path)
    if not isolated:
        return fail("cookie", "独立 Cookie 文件缺失或为空，请先点击「续登主页 Cookie」")

    settings_file = os.path.join(project_dir, "Volume", "settings.json")
    if not os.path.isfile(settings_file):
        return fail("path", "缺少 Volume/settings.json")

    if on_progress:
        on_progress(f"正在巡检：{name}…")

    with open(settings_file, "rb") as f:
        orig_raw = f.read()
    orig_sha = _facade()._sha256_bytes(orig_raw)
    bak_file = os.path.join(project_dir, "Volume", ".settings.json.hp_bak")
    _facade()._recover_backup_if_needed(settings_file, bak_file)
    if not os.path.isfile(bak_file):
        try:
            _facade()._atomic_write_bytes(bak_file, orig_raw)
        except OSError:
            pass

    before_set = set() if in_place else _facade()._snapshot_files(dest)
    before_count = 0 if in_place else len(before_set)
    log_path = os.path.join(_facade().data_dir(), f"_hp_{_facade()._safe_mark(tid)}.log")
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
                    _facade().seed_existing_aweme_ids(project_dir, dest)
                    stage_dir = os.path.join(_facade().data_dir(), f"_hp_stage_{_facade()._safe_mark(tid)}")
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
                _facade()._atomic_write_bytes(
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
                        **_facade()._hidden_popen_kwargs(),
                    )
                    rc, wait_err = _facade()._wait_process(proc, cancel=cancel, timeout=timeout)
                if wait_err == "cancelled":
                    err_code, err_msg = "cancelled", "已取消巡检"
                elif wait_err == "timeout":
                    err_code, err_msg = "timeout", f"巡检超时（>{timeout}s）"
                else:
                    dl_exit = rc
                    if rc != 0:
                        err_code, err_msg = "script_error", f"下载器退出码非 0（exit={rc}）"
                    elif in_place and stage_dir:
                        moved_files = _facade()._move_staged_into_dest(stage_dir, dest)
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
                        **_facade()._hidden_popen_kwargs(),
                    )
                    rc, wait_err = _facade()._wait_process(proc, cancel=cancel, timeout=timeout)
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
                    parsed_exit, parsed_restored = _facade()._parse_legacy_output(text)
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
            _facade()._atomic_write_bytes(settings_file, orig_raw)
            with open(settings_file, "rb") as vf:
                after_sha = _facade()._sha256_bytes(vf.read())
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
        after_count = _facade()._count_files(dest)
        before_count = max(0, after_count - len(moved_files))
        added = sorted(moved_files)
    else:
        after_set = _facade()._snapshot_files(dest)
        after_count = len(after_set)
        added = sorted(after_set - before_set)
    log_text = ""
    try:
        if os.path.isfile(log_path):
            with open(log_path, encoding="utf-8", errors="replace") as rf:
                log_text = rf.read()
    except OSError:
        pass
    subdir = "" if in_place else _facade()._detect_target_subdir(dest, mark=mark, name=name, added_files=added, log_text=log_text)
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
        "finished_at": _facade()._now_str(),
        "before_files": before_count,
        "after_files": after_count,
        "new_count": len(added),
        "new_files": added[:_facade().MAX_NEW_FILES],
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
        sec = _facade()._extract_sec_uid(t.get("url") or "")
        if sec:
            probe_items.append({
                "id": t["id"],
                "sec_uid": sec,
                "earliest_ts": int(t.get("earliest_ts") or 0),
            })
    if not probe_items or not _facade()._read_cookie_nonempty(cookie_path):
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
    proc = None
    try:
        proc = subprocess.Popen(
            [python_exe, "-c", script_override if script_override is not None else _facade()._FAST_PROBE_SCRIPT],
            cwd=project_dir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **_facade()._hidden_popen_kwargs(),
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
    finally:
        if proc is not None:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.stdout:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    pass
    for line in reversed(lines):
        if line.startswith("HP_PROBE_JSON="):
            try:
                data = json.loads(line[len("HP_PROBE_JSON="):])
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}
    return {}

# -*- coding: utf-8 -*-
"""孤儿档案清洗、异常原始数据回滚与重建阶段编排。"""

import datetime as dt
import ctypes
import hashlib
import json
import os
import shutil
import threading
import time
import traceback
import config
import detect
import kbreport
import manifest
import pipeline
import subcat
from common import VERSION
import sys


from engine_pkg.base import _facade


def cleanup_orphans(project_dir, valid_ids):
    """按当前 favorites_raw 有效 ID 集合清洗全部 work 档案与孤儿转写稿（与 #16 口径一致）。"""
    removed = {
        "merged_ai": 0,
        "intros_100": 0,
        "intro_meta": 0,
        "intro_pending": 0,
        "concepts_merged": 0,
        "transcripts": 0,
        "total_cleaned": 0,
    }
    valid = {str(x).strip() for x in (valid_ids or ()) if str(x).strip()}
    if not project_dir or not valid:
        return removed
    work = os.path.join(project_dir, "work")

    ai_path = os.path.join(work, "merged_ai.jsonl")
    if os.path.isfile(ai_path):
        try:
            with open(ai_path, encoding="utf-8") as f:
                raw_lines = f.read().splitlines()
            kept_lines = []
            parsed_count = 0
            for ln in raw_lines:
                s = ln.strip()
                if not s:
                    continue
                obj = json.loads(s)
                aid = str(obj.get("id") or "").strip()
                if aid:
                    parsed_count += 1
                    if aid in valid:
                        kept_lines.append(s)
                else:
                    kept_lines.append(s)
            diff_cnt = max(0, sum(1 for x in raw_lines if x.strip()) - len(kept_lines))
            if parsed_count and diff_cnt:
                _facade()._atomic_write_text(ai_path, "\n".join(kept_lines) + ("\n" if kept_lines else ""))
                removed["merged_ai"] = diff_cnt
        except (OSError, ValueError):
            pass

    for key, fname in (
        ("intros_100", "intros_100.json"),
        ("intro_meta", "intro_meta.json"),
        ("intro_pending", "intro_pending.json"),
        ("concepts_merged", "concepts_merged.json"),
    ):
        p = os.path.join(work, fname)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                kept = {k: v for k, v in data.items() if str(k).strip() in valid}
                cnt = len(data) - len(kept)
                if cnt > 0:
                    _facade()._atomic_dump_json(p, kept)
                    removed[key] = cnt
        except (OSError, ValueError):
            pass

    tdir = os.path.join(work, "transcripts")
    if os.path.isdir(tdir):
        try:
            for name in os.listdir(tdir):
                if not name.lower().endswith(".txt"):
                    continue
                stem = os.path.splitext(name)[0]
                if stem not in valid:
                    try:
                        os.remove(os.path.join(tdir, name))
                        removed["transcripts"] += 1
                    except OSError:
                        pass
        except OSError:
            pass

    removed["total_cleaned"] = sum(
        removed[k] for k in ("merged_ai", "intros_100", "intro_meta",
                             "intro_pending", "concepts_merged", "transcripts")
    )
    return removed


def _rollback_bad_raw(project, backup_path):
    """账号校验失败或采集失败时，将异常 favorites_raw.json 隔离并从备份无损还原。"""
    raw = os.path.join(project, "output", "favorites_raw.json")
    work = os.path.join(project, "work")
    quarantined = ""
    restored = False
    if os.path.isfile(raw):
        try:
            os.makedirs(work, exist_ok=True)
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            dst = os.path.join(work, f"wrong_account_snapshot_{stamp}.json")
            i = 2
            while os.path.exists(dst):
                dst = os.path.join(work, f"wrong_account_snapshot_{stamp}_{i}.json")
                i += 1
            shutil.move(raw, dst)
            quarantined = dst
        except OSError:
            quarantined = ""
    if backup_path and os.path.isfile(backup_path):
        try:
            os.makedirs(os.path.dirname(raw), exist_ok=True)
            shutil.copy2(backup_path, raw)
            restored = True
        except OSError:
            restored = False
    return restored, quarantined


def _run_rebuild_phase(python, project, logs, kb_enabled, on_event, on_progress,
                       cancel, state_obj, fail_fn, stopped_fn):
    """执行重建环节：write_intros --audit（若存在）→ make_tables → gen_obsidian → audit_obsidian。"""
    audit_rc, audit_lines = None, []
    intro_audit_rc = None
    steps = []
    if os.path.isfile(os.path.join(project, "write_intros.py")):
        steps.append(("intro_audit", "write_intros.py", ["--audit"], "校验百字介绍质量门…"))
    steps.append(("tables", "make_tables.py", [], "重建 Excel / CSV…"))
    if kb_enabled:
        steps += [("notes", "gen_obsidian.py", [], "重建知识库笔记…"),
                  ("audit", "audit_obsidian.py", [], "体检知识库…")]
    else:
        _facade()._emit(on_event, {"type": "stage", "name": "notes", "state": "skip"})
        _facade()._emit(on_event, {"type": "stage", "name": "audit", "state": "skip"})
    for key, script, args, label in steps:
        if cancel is not None and cancel.is_set():
            return False, None, [], None, stopped_fn()
        _facade()._say(on_progress, label)
        _facade()._emit(on_event, {"type": "stage", "name": key, "state": "start"})
        log = os.path.join(logs, f"{key}.log")
        rr = _facade().pipeline.run_script(python, os.path.join(project, script), args, project,
                                 log, cancel=cancel)
        state_obj["logs"][key] = log
        if rr.get("cancelled"):
            return False, None, [], None, stopped_fn()
        if key == "intro_audit":
            intro_audit_rc = rr["code"]
        if key == "audit":
            audit_rc, audit_lines = rr["code"], rr.get("lines") or []
        if rr["code"] != 0:
            _facade()._emit(on_event, {"type": "stage", "name": key, "state": "failed"})
            tail = " / ".join((rr.get("lines") or [])[-3:])
            cmd_lbl = f"{script} {' '.join(args)}".strip()
            return False, audit_rc, audit_lines, intro_audit_rc, fail_fn(
                f"{cmd_lbl} 失败（exit {rr['code']}）：{tail}")
        _facade()._emit(on_event, {"type": "stage", "name": key, "state": "done"})
    return True, audit_rc, audit_lines, intro_audit_rc, None

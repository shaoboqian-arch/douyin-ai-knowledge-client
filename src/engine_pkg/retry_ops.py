# -*- coding: utf-8 -*-
"""失败批次续跑与缺失转写补跑（均持项目锁并清理临时文件）。"""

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


def retry(batch_path, on_event=None, on_progress=None, cancel=None):
    """对已采集成功的批次，重跑重建 + 导出，写成**新的一批**（不重新采集）。

    · 不原地改写旧批次：旧批次保留为证据，新批次名带 `-r2`、`-r3`，绝不覆盖。
    · 采集阶段就中止的批次不能靠续跑补救 —— 那需要重新采集，直接点「⚠️ 全仓同步」。
    · 重建要动项目文件，所以与 `sync` 一样全程持项目锁（入口拿、`finally` 放）。
    """
    old = (batch_path or "").strip()
    state = _facade().read_state(old)
    if not state:
        return {"ok": False, "error": "批次目录里没有 _整理状态.json，无法续跑"}
    stage = state.get("stage")
    if stage == "done":
        return {"ok": False, "error": "这一批已经完成，无需续跑"}
    if not (state.get("collect") or {}).get("gates_ok"):
        return {"ok": False, "error": "这一批在采集阶段就中止了，需要重新点「⚠️ 全仓同步」"}
    # 旧版本（V0.1.5 及以前）可能在账号标识解析不到时仍把 gates_ok 置 True；
    # 这种批次的身份没有真正核对过，不允许靠续跑把数据重建进知识库（F-1）。
    old_acct = (state.get("collect") or {}).get("account") or {}
    if old_acct and old_acct.get("matched") is not True:
        return {"ok": False,
                "error": "这一批的账号身份未通过核对，不能续跑；请重新点「⚠️ 全仓同步」"}
    cfg = _facade().config.load()
    st = _facade().status(state.get("project_dir") or None, cfg)
    if not st["python_ok"]:
        return {"ok": False, "error": "项目解释器不可用"}
    lock_err = _facade()._weekly_lock_check(st["project_dir"])
    if lock_err:
        return {"ok": False, "error": lock_err}
    lock = _facade().ProjectLock(st["project_dir"], "client")
    lock_err = lock.acquire()
    if lock_err:
        return {"ok": False, "error": lock_err}
    try:
        return _facade()._retry_locked(old, state, cfg, st, on_event, on_progress, cancel)
    finally:
        lock.release()


def _retry_locked(old, state, cfg, st, on_event, on_progress, cancel):
    """`retry` 的正体：调用方已校验旧批次并持项目锁。"""
    project, python = st["project_dir"], st["python"]
    rng = state.get("range") or {}
    dest = os.path.normpath(state.get("dest") or os.path.dirname(old))
    batch = _facade()._unique_batch(dest, _facade().batch_label(rng.get("from", ""), rng.get("to", "")) + "-r")
    logs = os.path.join(batch, _facade().LOG_DIR)
    os.makedirs(logs, exist_ok=True)
    new_state = {
        "version": 1, "app_version": _facade().VERSION, "stage": "rebuild", "ok": False,
        "started_at": _facade()._now(), "finished_at": "", "error": "",
        "project_dir": project, "kb_dir": st["kb_dir"], "dest": dest, "batch": batch,
        "range": {"from": rng.get("from", ""), "to": rng.get("to", "")},
        "account": state.get("account") or {},
        "collect": state.get("collect") or {},
        "ids": state.get("ids") or {},
        "resumed_from": old,
        "logs": {},
    }
    _facade()._write_state(batch, new_state)

    def fail(message):
        new_state.update(stage="rebuild", ok=False, error=message, finished_at=_facade()._now())
        _facade()._write_state(batch, new_state)
        return {"ok": False, "error": message, "batch_path": batch,
                "stage": "rebuild", "state": new_state}

    def stopped():
        res = fail("已停止本轮整理；已采集的原始数据保留在项目里，未生成交付。")
        res["cancelled"] = True
        return res

    _facade()._emit(on_event, {"type": "phase", "name": "rebuild"})
    kb_enabled = bool(cfg.get("kb_enabled", True))
    raw_path = os.path.join(project, "output", "favorites_raw.json")
    raw_list = _facade().kbreport._read_json(raw_path, []) if os.path.isfile(raw_path) else []
    cleaned = _facade().cleanup_orphans(project, _facade().kbreport.ids_of(raw_list)) if raw_list else None
    if cleaned is not None:
        new_state["cleanup"] = cleaned
    ok_rb, audit_rc, audit_lines, intro_audit_rc, rb_err = _facade()._run_rebuild_phase(
        python, project, logs, kb_enabled, on_event, on_progress, cancel,
        new_state, fail, stopped)
    if not ok_rb:
        return rb_err
    if cancel is not None and cancel.is_set():
        return stopped()

    _facade()._emit(on_event, {"type": "phase", "name": "export"})
    _facade()._say(on_progress, "写出本批交付…")
    try:
        rows = _facade().load_rows(project)
        res = _facade().manifest.build(
            rows, batch, rng.get("from", ""), rng.get("to", ""),
            transcripts_dir=os.path.join(project, "work", "transcripts"),
            concepts_map=_facade().load_concepts(project),
            on_item=lambda it: _facade()._emit(on_event, {"type": "item", "item": it}),
            on_gap=lambda g: _facade()._emit(on_event, {"type": "gap", "gap": g}),
            on_plan=lambda n: _facade()._emit(on_event, {"type": "plan", "total": n}))
    except (OSError, ValueError) as e:
        return fail(f"写出交付失败：{e}")
    if not res.get("ok"):
        return fail(res.get("error", "写出交付失败"))
    try:
        report = _facade().kbreport.build(
            project, st["kb_dir"], cfg, new_state.get("collect") or {},
            new_state.get("ids") or {}, rows, [],
            _facade().load_concepts(project), audit_rc, audit_lines,
            kb_enabled=kb_enabled, mode="retry",
            cleanup=cleaned, intro_audit_rc=intro_audit_rc)
        _facade().kbreport.write(batch, report,
                       append_to=os.path.join(batch, _facade().manifest.REPORT_NAME))
    except Exception as e:
        report = {"ok": False, "error": f"{type(e).__name__}: {e}", "rows": []}
    new_state.update(stage="done", ok=True, finished_at=_facade()._now(),
                     export={"total": res["total"], "stats": res["stats"],
                             "gaps": len(res["gaps"]), "gap_items": res["gaps"][:200]},
                     report=report)
    _facade()._write_state(batch, new_state)
    _facade()._emit(on_event, {"type": "phase", "name": "done"})
    return {"ok": True, "batch_path": batch, "total": res["total"],
            "stats": res["stats"], "gap_count": len(res["gaps"]),
            "gaps": res["gaps"], "report": report, "resumed": True}


def transcribe_missing(ids=None, on_line=None, on_progress=None, cancel=None,
                       project_dir=None):
    """调用项目里的 transcribe_videos.py 转写缺失音频的视频（持项目锁防并发）。"""
    cfg = _facade().config.load()
    st = _facade().status(project_dir, cfg)
    project = st.get("project_dir") or ""
    if not st.get("project_ok") or not st.get("python_ok"):
        return {"ok": False, "error": "项目或解释器未就绪，请先检查设置"}
    script = _facade().detect.find_transcribe_script(project)
    if not script:
        return {"ok": False, "error": "当前项目缺少 transcribe_videos.py，无法在客户端转写"}
    lock_err = _facade()._weekly_lock_check(project)
    if lock_err:
        return {"ok": False, "error": lock_err}
    lock = _facade().ProjectLock(project, "client")
    lock_err = lock.acquire()
    if lock_err:
        return {"ok": False, "error": lock_err}

    clean_ids = [str(x).strip() for x in (ids or []) if str(x).strip()]
    ids_path = ""
    try:
        args = []
        if clean_ids:
            work = os.path.join(project, "work")
            os.makedirs(work, exist_ok=True)
            ids_path = os.path.join(work, "_client_transcribe_ids.json")
            _facade()._atomic_dump_json(ids_path, {"new_ids": clean_ids})
            args = ["--ids-file", ids_path]
        _facade()._say(on_progress, f"正在转写 {len(clean_ids)} 条视频…" if clean_ids else "正在转写缺失视频…")
        log_path = os.path.join(project, "work", "client_transcribe.log")
        r = _facade().pipeline.run_script(st["python"], script, args, project, log_path,
                                on_line=on_line, cancel=cancel)
        if r.get("cancelled"):
            return {"ok": False, "cancelled": True, "code": r["code"],
                    "log": log_path, "error": "已停止转写"}
        if r["code"] != 0:
            tail = " / ".join((r.get("lines") or [])[-2:])
            return {"ok": False, "cancelled": False, "code": r["code"],
                    "log": log_path, "error": f"转写失败（exit {r['code']}）：{tail}"}
        return {"ok": True, "cancelled": False, "code": 0,
                "count": len(clean_ids), "log": log_path, "lines": r.get("lines") or []}
    finally:
        if ids_path and os.path.isfile(ids_path):
            try:
                os.remove(ids_path)
            except OSError:
                pass
        lock.release()

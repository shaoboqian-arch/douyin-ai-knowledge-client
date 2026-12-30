# -*- coding: utf-8 -*-
"""整批同步编排与只导出流程（持锁入口 + 锁内执行体）。"""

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


def sync(dest, frm="", to="", on_event=None, on_progress=None, cancel=None,
         project_dir=None, skip_if_unchanged=True, incremental=False,
         categories=None, keyword=""):
    """采集 → 对比 → 清洗与质量门重建 → 导出，写成一批交付。

    incremental=True 时透传 `--incremental` 给采集脚本（遇已存连续 2 页即早停并合并旧库）；
    若本地无旧 favorites_raw.json 基线，则自动回退全仓采集。

    锁的范围就是这一整段：入口拿、`finally` 放（中途抛异常也不会漏放）；
    拿到锁后先查「每周增量入库」是否在跑，活跃即中止让路。
    """
    cfg = _facade().config.load()
    st = _facade().status(project_dir, cfg)
    if not st["ready"]:
        return {"ok": False, "error": ("环境未就绪：" + st["message"]) if st["message"]
                else "环境未就绪", "status": st}
    ok, frm, to, err = _facade().parse_range(frm, to)
    if not ok:
        return {"ok": False, "error": err}
    cats = _facade().manifest.normalize_categories(categories)
    kw = _facade().manifest.normalize_keyword(keyword)
    dest = os.path.normpath((dest or "").strip()) if (dest or "").strip() else ""
    if not dest:
        return {"ok": False, "error": "未选择交付目录"}
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": f"无法创建交付目录：{e}"}

    lock_err = _facade()._weekly_lock_check(st["project_dir"])
    if lock_err:
        return {"ok": False, "error": lock_err}
    lock = _facade().ProjectLock(st["project_dir"], "client")
    lock_err = lock.acquire()
    if lock_err:
        return {"ok": False, "error": lock_err}
    try:
        return _facade()._sync_locked(dest, frm, to, cfg, st, on_event, on_progress,
                            cancel, skip_if_unchanged=skip_if_unchanged,
                            incremental=incremental, categories=cats, keyword=kw)
    finally:
        lock.release()


def _sync_locked(dest, frm, to, cfg, st, on_event, on_progress, cancel,
                 skip_if_unchanged=True, incremental=False,
                 categories=None, keyword=""):
    """`sync` 的正体：调用方已校验参数并持项目锁，这里只做编排。"""
    project = st["project_dir"]
    python = st["python"]
    cats = _facade().manifest.normalize_categories(categories)
    kw = _facade().manifest.normalize_keyword(keyword)
    batch = _facade()._unique_batch(dest, _facade().batch_label(frm, to, has_filter=bool(cats or kw)))
    logs = os.path.join(batch, _facade().LOG_DIR)
    os.makedirs(logs, exist_ok=True)
    state = {
        "version": 1, "app_version": _facade().VERSION, "stage": "check", "ok": False,
        "started_at": _facade()._now(), "finished_at": "", "error": "",
        "project_dir": project, "kb_dir": st["kb_dir"], "dest": dest, "batch": batch,
        "range": {"from": frm, "to": to},
        "filters": {"categories": cats, "keyword": kw},
        "account": {"nickname": cfg.get("expect_nickname", ""),
                    "sec_uid": _facade().detect.mask_sec_uid(cfg.get("expect_sec_uid", ""))},
        "logs": {},
    }
    _facade()._write_state(batch, state)

    def fail(stage, message, extra=None):
        state.update(stage=stage, ok=False, error=message, finished_at=_facade()._now())
        if extra:
            state.update(extra)
        _facade()._write_state(batch, state)
        return {"ok": False, "error": message, "batch_path": batch,
                "stage": stage, "state": state}

    def stopped():
        res = fail(state["stage"], "已停止本轮整理；已采集的原始数据保留在项目里，未生成交付。")
        res["cancelled"] = True
        return res

    # ---- 1 校验
    _facade()._emit(on_event, {"type": "phase", "name": "check"})
    _facade()._say(on_progress, "校验账号与项目…")
    raw = os.path.join(project, "output", "favorites_raw.json")
    backup = ""
    if os.path.isfile(raw):
        backup = os.path.join(project, "work", "backup_favorites_raw_prev.json")
        try:
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            shutil.copy2(raw, backup)
            _facade()._emit(on_event, {"type": "stage", "name": "backup", "state": "done",
                             "message": f"已备份上一轮原始数据（{os.path.getsize(backup):,} B）"})
        except OSError as e:
            return fail("check", f"备份上一轮原始数据失败：{e}")
    if cancel is not None and cancel.is_set():
        return stopped()

    # ---- 2 采集
    effective_inc = bool(incremental) and os.path.isfile(raw) and os.path.getsize(raw) > 10
    collect_mode = "incremental" if effective_inc else "full"
    _facade()._emit(on_event, {"type": "phase", "name": "collect"})
    if effective_inc:
        _facade()._say(on_progress, "正在快速增量采集（遇已存即停）…")
        collect_args = ["--folders", "--incremental"]
    else:
        if incremental:
            _facade()._say(on_progress, "本地无旧基线，自动走全仓同步…")
        else:
            _facade()._say(on_progress, "正在采集收藏（每页约 1.5 秒）…")
        collect_args = ["--folders"]
    collect_log = os.path.join(logs, "collect.log")

    def on_line(line):
        s = line.strip()
        if s.startswith("[collect] 第") and "页完成" in s:
            parts = s.replace("[collect] 第", "").replace("页完成", "").split(",")
            page = parts[0].strip()
            count = parts[1].replace("累计", "").replace("条", "").strip() if len(parts) > 1 else ""
            _facade()._emit(on_event, {"type": "page", "index": int(page) if page.isdigit() else 0,
                             "count": int(count) if count.isdigit() else 0})
            prefix = "正在增量采集" if effective_inc else "正在采集"
            _facade()._say(on_progress, f"{prefix}：第 {page} 页 · 累计 {count} 条")

    r = _facade().pipeline.run_script(python, os.path.join(project, "extract_favorites.py"),
                            collect_args, project, collect_log, on_line=on_line, cancel=cancel)
    state["logs"]["collect"] = collect_log
    if r.get("cancelled"):
        return stopped()
    info = _facade().pipeline.scan_stdout(r.get("lines") or [])
    if r["code"] != 0:
        restored, bad_dst = _facade()._rollback_bad_raw(project, backup)
        tail = " / ".join((r.get("lines") or [])[-2:])
        suffix = "（已还原上一轮备份）" if restored else ""
        return fail("collect", f"采集失败（exit {r['code']}）：{tail or r.get('error', '')}{suffix}",
                    {"collect": {"code": r["code"], "restored_backup": restored,
                                 "quarantined_raw": bad_dst}})

    acct = info.get("account") or {}
    expect = (cfg.get("expect_sec_uid") or "").strip()
    got = (acct.get("sec_uid") or "").strip()
    # 账号硬门 fail-closed：确认账号缺失、标识解析不到、标识不一致，
    # 三种情况一律中止并隔离异常 raw、还原上一轮备份（V0.1.6 / F-1 + V0.2.1）。
    if not expect:
        restored, bad_dst = _facade()._rollback_bad_raw(project, backup)
        suffix = "（已隔离异常快照并还原备份）" if (bad_dst or restored) else ""
        return fail("collect",
                    f"账号未确认：请先在「初始化本机环境」里校验并采用账号；"
                    f"已中止，未重建交付物。{suffix}",
                    {"collect": {"account": acct, "total": info.get("total"),
                                 "gates_ok": False,
                                 "identity_reason": "account_not_confirmed",
                                 "restored_backup": restored,
                                 "quarantined_raw": bad_dst}})
    if not got:
        restored, bad_dst = _facade()._rollback_bad_raw(project, backup)
        suffix = "（已隔离异常快照并还原备份）" if (bad_dst or restored) else ""
        return fail("collect",
                    f"账号无法核对：本轮采集日志没有给出可比的 sec_uid"
                    f"（上游输出格式可能已变化，或 Cookie 已换号）；"
                    f"已中止，未重建交付物。请确认采集脚本与登录态。{suffix}",
                    {"collect": {"account": acct, "total": info.get("total"),
                                 "gates_ok": False,
                                 "identity_reason": "sec_uid_missing",
                                 "restored_backup": restored,
                                 "quarantined_raw": bad_dst}})
    if got != expect:
        restored, bad_dst = _facade()._rollback_bad_raw(project, backup)
        suffix = "（已隔离异常快照并还原上一轮备份）" if restored else (
            "（已隔离异常快照）" if bad_dst else "")
        return fail("collect",
                    f"账号不符：本轮采集到的是「{acct.get('nickname') or '未知'}」，"
                    f"与设置的账号不一致；已中止，未重建交付物。{suffix}",
                    {"collect": {"account": acct, "total": info.get("total"),
                                 "gates_ok": False,
                                 "identity_reason": "mismatch",
                                 "restored_backup": restored,
                                 "quarantined_raw": bad_dst}})
    total = info.get("total")
    if total is None:
        try:
            with open(raw, encoding="utf-8") as rf:
                total = len(json.load(rf))
        except (OSError, ValueError):
            total = 0
    state["collect"] = {"code": r["code"], "elapsed": r["elapsed"], "pages": info.get("pages"),
                        "total": total, "collect_mode": collect_mode}
    _facade()._write_state(batch, state)
    state["collect"].update({
        "gates_ok": True,
        "account": {"nickname": acct.get("nickname", ""),
                    "sec_uid_masked": _facade().detect.mask_sec_uid(acct.get("sec_uid", "")),
                    "matched": bool(expect) and acct.get("sec_uid") == expect},
        "scope": {"from": frm, "to": to},
    })
    # 采集后、重建前抓基线：make_tables 会把 rows_merged 备份成 prev，
    # 一旦它跑过，「新增/取消」的旧集合就变了，所以必须在这里取。
    snap = _facade().kbreport.snapshot(project)
    state["ids"] = {
        "old": sorted(snap["old_ids"]),
        "new": sorted(snap["raw_ids"] - snap["old_ids"]),
        "removed": sorted(snap["old_ids"] - snap["raw_ids"]),
    }
    _facade()._write_state(batch, state)
    _facade()._emit(on_event, {"type": "stage", "name": "collect", "state": "done",
                     "message": f"{total} 条收藏 · {info.get('pages') or 0} 页"})
    if cancel is not None and cancel.is_set():
        return stopped()

    # ---- 3 对比
    _facade()._emit(on_event, {"type": "phase", "name": "diff"})
    _facade()._say(on_progress, "对比上一轮，算新增…")
    diff_log = os.path.join(logs, "diff.log")
    rd = _facade().pipeline.run_script(python, os.path.join(project, "weekly_prepare.py"),
                             [], project, diff_log, cancel=cancel)
    state["logs"]["diff"] = diff_log
    if rd.get("cancelled"):
        return stopped()
    if rd["code"] not in (0, 10):
        return fail("diff", f"对比新增失败（exit {rd['code']}）")
    new_count = len(state["ids"]["new"])
    if not new_count:
        for line in rd.get("lines") or []:
            if "发现新增" in line:
                token = line.split("发现新增", 1)[1].strip().split()[0]
                if token.isdigit():
                    new_count = int(token)
    state["diff"] = {"code": rd["code"], "new_count": new_count}
    cleaned = _facade().cleanup_orphans(project, snap["raw_ids"])
    state["cleanup"] = cleaned
    _facade()._write_state(batch, state)
    _facade()._emit(on_event, {"type": "stage", "name": "diff", "state": "done",
                     "message": ("无新增" if new_count == 0 else f"新增 {new_count} 条")})

    rows_file = os.path.join(project, "work", "rows_merged.json")
    if (skip_if_unchanged and not state["ids"]["new"] and new_count == 0
            and not state["ids"]["removed"] and cleaned["total_cleaned"] == 0
            and os.path.isfile(rows_file)):
        for stg in ("tables", "notes", "audit", "export"):
            _facade()._emit(on_event, {"type": "stage", "name": stg, "state": "skip"})
        _facade()._emit(on_event, {"type": "phase", "name": "done"})
        _facade()._say(on_progress, "")
        state.update(stage="done", ok=True, unchanged=True, finished_at=_facade()._now())
        shutil.rmtree(batch, ignore_errors=True)
        pre = _facade().safe_call(_facade().preflight, frm, to, project, categories=cats, keyword=kw)
        pre_stats = pre.get("stats") if pre.get("ok") else {}
        pre_gaps = pre.get("gaps") if pre.get("ok") else []
        pre_total = pre.get("in_range") if pre.get("ok") else total
        return {
            "ok": True,
            "unchanged": True,
            "batch_path": "",
            "total": pre_total,
            "stats": pre_stats or {},
            "gap_count": len(pre_gaps or []),
            "gaps": pre_gaps or [],
            "new_count": 0,
            "removed_count": 0,
            "collect_total": total,
            "cleanup": cleaned,
            "report": {},
            "message": "本轮收藏无新增、无取消，知识库未变动，未生成重复批次目录。",
            "state": state,
        }

    # ---- 4 重建（介绍质量门 → 出表 → 笔记 → 体检）
    _facade()._emit(on_event, {"type": "phase", "name": "rebuild"})
    kb_enabled = bool(cfg.get("kb_enabled", True))
    ok_rb, audit_rc, audit_lines, intro_audit_rc, rb_err = _facade()._run_rebuild_phase(
        python, project, logs, kb_enabled, on_event, on_progress, cancel,
        state, lambda m: fail("rebuild", m), stopped)
    if not ok_rb:
        return rb_err
    state["rebuild"] = {"ok": True, "kb_enabled": kb_enabled,
                        "intro_audit_rc": intro_audit_rc}
    _facade()._write_state(batch, state)
    if cancel is not None and cancel.is_set():
        return stopped()

    # ---- 5 导出
    _facade()._emit(on_event, {"type": "phase", "name": "export"})
    _facade()._say(on_progress, "写出本批交付…")
    try:
        rows = _facade().load_rows(project)
        res = _facade().manifest.build(
            rows, batch, frm, to,
            transcripts_dir=os.path.join(project, "work", "transcripts"),
            concepts_map=_facade().load_concepts(project),
            on_item=lambda it: _facade()._emit(on_event, {"type": "item", "item": it}),
            on_gap=lambda g: _facade()._emit(on_event, {"type": "gap", "gap": g}),
            on_plan=lambda n: _facade()._emit(on_event, {"type": "plan", "total": n}),
            categories=cats, keyword=kw)
    except (OSError, ValueError) as e:
        return fail("export", f"写出交付失败：{e}")
    if not res.get("ok"):
        return fail("export", res.get("error", "写出交付失败"))

    # ---- 6 入库报告 + 完成
    try:
        report = _facade().kbreport.build(
            project, st["kb_dir"], cfg, state.get("collect") or {},
            state.get("ids") or {}, rows, snap.get("prev_rows") or [],
            _facade().load_concepts(project), audit_rc, audit_lines,
            kb_enabled=kb_enabled, mode="sync",
            cleanup=cleaned, intro_audit_rc=intro_audit_rc)
        _facade().kbreport.write(batch, report,
                       append_to=os.path.join(batch, _facade().manifest.REPORT_NAME))
    except Exception as e:
        report = {"ok": False, "error": f"{type(e).__name__}: {e}", "rows": []}
    state.update(stage="done", ok=True, finished_at=_facade()._now(),
                 export={"total": res["total"], "stats": res["stats"],
                         "gaps": len(res["gaps"]), "gap_items": res["gaps"][:200]},
                 report=report)
    _facade()._write_state(batch, state)
    _facade()._emit(on_event, {"type": "phase", "name": "done"})
    _facade()._say(on_progress, "")
    return {"ok": True, "batch_path": batch, "total": res["total"],
            "stats": res["stats"], "gap_count": len(res["gaps"]),
            "gaps": res["gaps"], "new_count": new_count,
            "collect_total": total, "cleanup": cleaned,
            "report": report, "state": state}


def export_only(dest, frm="", to="", on_event=None, on_progress=None, project_dir=None,
                categories=None, keyword=""):
    """用项目里已有的 rows_merged.json 写一批交付；不采集、不重建、不联网。"""
    cfg = _facade().config.load()
    st = _facade().status(project_dir, cfg)
    if not st["project_ok"]:
        return {"ok": False, "error": "未找到抖音项目目录"}
    ok, frm, to, err = _facade().parse_range(frm, to)
    if not ok:
        return {"ok": False, "error": err}
    cats = _facade().manifest.normalize_categories(categories)
    kw = _facade().manifest.normalize_keyword(keyword)
    dest = os.path.normpath((dest or "").strip()) if (dest or "").strip() else ""
    if not dest:
        return {"ok": False, "error": "未选择交付目录"}
    try:
        rows = _facade().load_rows(st["project_dir"])
    except FileNotFoundError:
        return {"ok": False,
                "error": "还没有整理结果：请先点右上角「全仓同步」跑一次，再用「导出文件夹」"}
    except (OSError, ValueError) as e:
        return {"ok": False, "error": f"读取整理结果失败：{e}"}
    os.makedirs(dest, exist_ok=True)
    batch = _facade()._unique_batch(dest, _facade().batch_label(frm, to, has_filter=bool(cats or kw)))
    _facade()._emit(on_event, {"type": "phase", "name": "export"})
    _facade()._say(on_progress, "写出本批交付…")
    try:
        res = _facade().manifest.build(
            rows, batch, frm, to,
            transcripts_dir=os.path.join(st["project_dir"], "work", "transcripts"),
            concepts_map=_facade().load_concepts(st["project_dir"]),
            on_item=lambda it: _facade()._emit(on_event, {"type": "item", "item": it}),
            on_gap=lambda g: _facade()._emit(on_event, {"type": "gap", "gap": g}),
            on_plan=lambda n: _facade()._emit(on_event, {"type": "plan", "total": n}),
            categories=cats, keyword=kw)
    except (OSError, ValueError) as e:
        return {"ok": False, "error": f"写出交付失败：{e}", "batch_path": batch}
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "写出交付失败"), "batch_path": batch}
    state = {
        "version": 1, "app_version": _facade().VERSION, "stage": "done", "ok": True,
        "started_at": _facade()._now(), "finished_at": _facade()._now(), "error": "",
        "project_dir": st["project_dir"], "kb_dir": st["kb_dir"], "dest": dest,
        "batch": batch, "range": {"from": frm, "to": to},
        "filters": {"categories": cats, "keyword": kw},
        "mode": "export_only",
        "export": {"total": res["total"], "stats": res["stats"],
                   "gaps": len(res["gaps"]), "gap_items": res["gaps"][:200]},
    }
    _facade()._write_state(batch, state)
    _facade()._emit(on_event, {"type": "phase", "name": "done"})
    return {"ok": True, "batch_path": batch, "total": res["total"],
            "stats": res["stats"], "gap_count": len(res["gaps"]),
            "gaps": res["gaps"], "new_count": 0, "state": state}

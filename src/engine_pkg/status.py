# -*- coding: utf-8 -*-
"""只读环境状态汇总与导出预检。"""

import datetime as dt
import ctypes
import hashlib
import json
import os
import re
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

_INVISIBLE_AUTHOR_RX = re.compile(r"[\u200b-\u200f\u2060\ufeff\ufe00-\ufe0f]+")


def _clean_author_name(raw) -> str:
    s = _INVISIBLE_AUTHOR_RX.sub("", str(raw or "")).strip()
    return s


def status(project_dir=None, cfg=None):
    cfg = cfg or _facade().config.load()
    project = (project_dir or cfg.get("project_dir") or "").strip()
    if not project or not _facade().detect.is_project_dir(project):
        cands = _facade().detect.candidate_project_dirs(cfg.get("project_dir"))
        if not project and cands:
            project = cands[0]
    project_ok = _facade().detect.is_project_dir(project)
    python = _facade().detect.resolve_python(project, cfg.get("python", "")) if project_ok else ""
    python_ok = bool(python) and os.path.isfile(python)
    cookie = _facade().detect.read_project_settings(project) if project_ok else {}
    cookie_ok = bool(cookie.get("has_cookie"))
    kb_dir = (cfg.get("kb_dir") or "").strip() or (_facade().detect.detect_kb_dir(project) if project_ok else "")
    kb_enabled = bool(cfg.get("kb_enabled", True))
    kb_ok, kb_error = _facade().detect.kb_ready(kb_dir)
    obsidian = _facade().detect.obsidian_info(cfg.get("obsidian_exe", ""))
    expect = (cfg.get("expect_sec_uid") or "").strip()
    missing = []
    if not project_ok:
        # 首启只报第一个缺口，别把依赖它的解释器/Cookie 一起报出来
        missing.append("项目目录")
    else:
        if not python_ok:
            missing.append("项目解释器")
        if not cookie_ok:
            missing.append("抖音登录 Cookie")
        if not expect:
            missing.append("账号确认")
        if kb_enabled and not kb_ok:
            missing.append("知识库目录")
    ready = not missing
    rows_path = os.path.join(project, "work", "rows_merged.json") if project_ok else ""
    rows_ok = bool(rows_path) and os.path.isfile(rows_path)
    rows_mtime = ""
    rows_mtime_ts = 0.0
    if rows_ok:
        try:
            rows_mtime_ts = float(os.path.getmtime(rows_path))
            rows_mtime = dt.datetime.fromtimestamp(
                rows_mtime_ts).strftime("%Y-%m-%d %H:%M")
        except OSError:
            rows_mtime = ""
            rows_mtime_ts = 0.0
    kb_stats = {}
    if kb_ok and project_ok:
        try:
            kb_stats = _facade().kbreport.snapshot_stats(project, kb_dir)
        except Exception:
            kb_stats = {}
    warnings = []
    if kb_enabled and not obsidian.get("installed"):
        warnings.append("未检测到 Obsidian；Markdown 仍会写入，但不会自动打开")
    msg = ""
    if not ready:
        msg = "；".join(filter(None, [
            "缺少 " + "、".join(missing) if missing else "",
            kb_error if not kb_ok else "",
            (cookie.get("error") or "") if project_ok and not cookie_ok else "",
        ]))
    return {
        "ok": True, "ready": ready, "message": msg,
        "project_dir": project, "project_ok": project_ok,
        "python": python, "python_ok": python_ok,
        "cookie_ok": cookie_ok, "cookie_len": int(cookie.get("cookie_len") or 0),
        "account": {"nickname": cfg.get("expect_nickname", ""),
                    "sec_uid": expect,
                    "masked": _facade().detect.mask_sec_uid(expect)},
        "kb_dir": kb_dir, "kb_ok": kb_ok, "kb_error": kb_error,
        "kb_enabled": kb_enabled, "kb_stats": kb_stats,
        "obsidian": {"installed": bool(obsidian.get("installed")),
                     "exe": obsidian.get("exe", ""),
                     "vaults": obsidian.get("vaults") or [],
                     "message": obsidian.get("message", "")},
        "rows_ok": rows_ok, "rows_mtime": rows_mtime,
        "rows_mtime_ts": rows_mtime_ts,
        "missing": missing, "warnings": warnings,
    }


def preflight(frm="", to="", project_dir=None, categories=None, keyword=""):
    """只读。统计符合筛选条件的条目与待加工明细，并始终返回全库类别树。"""
    ok, frm, to, err = _facade().parse_range(frm, to)
    if not ok:
        return {"ok": False, "error": err}
    cats = _facade().manifest.normalize_categories(categories)
    kw = _facade().manifest.normalize_keyword(keyword)
    cfg = _facade().config.load()
    st = _facade().status(project_dir, cfg)
    project = st["project_dir"]
    if not st["project_ok"]:
        return {"ok": False, "error": "未找到抖音项目目录"}
    t0 = dt.datetime.now()
    try:
        rows = _facade().load_rows(project)
    except (OSError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    concepts = _facade().load_concepts(project)
    tdir = os.path.join(project, "work", "transcripts")
    all_ai_tree = {}
    all_other_subs = {}
    all_other_tree = {}
    author_map = {}
    all_ai_total = all_other_total = all_pending = 0
    picked_items = []
    for r in rows:
        wid = str(r.get("作品ID") or "")
        tp = os.path.join(tdir, f"{wid}.txt")
        ttext = ""
        if wid and os.path.isfile(tp):
            try:
                with open(tp, encoding="utf-8", errors="replace") as f:
                    ttext = f.read()
            except OSError:
                ttext = ""
        a = str(r.get("AI相关") or "").strip()
        is_album_row = str(r.get("类型") or "") == "图集"
        author = _clean_author_name(r.get("作者"))
        if author:
            an = author_map.setdefault(author, {"name": author, "count": 0, "ai": 0, "other": 0, "video": 0, "album": 0})
            an["count"] += 1
            if a == "是":
                an["ai"] += 1
            elif a == "否":
                an["other"] += 1
            if is_album_row:
                an["album"] += 1
            else:
                an["video"] += 1
        sub_name = ""
        if a in ("是", "否"):
            sub_name = _facade().subcat.classify(r, ttext)["子类别"]
            if a == "是":
                all_ai_total += 1
                top_cat = str(r.get("AI类别") or "").strip() or "未分类"
                node = all_ai_tree.setdefault(top_cat, {"count": 0, "subs": {}})
                node["count"] += 1
                node["subs"][sub_name] = node["subs"].get(sub_name, 0) + 1
            else:
                all_other_total += 1
                all_other_subs[sub_name] = all_other_subs.get(sub_name, 0) + 1
                ogrp, odetail = _facade().subcat.classify_other_group(r, ttext, sub_name=sub_name)
                onode = all_other_tree.setdefault(ogrp, {"count": 0, "subs": {}})
                onode["count"] += 1
                onode["subs"][odetail] = onode["subs"].get(odetail, 0) + 1
        else:
            all_pending += 1
        if _facade().manifest.matches_filters(
                r, frm, to, categories=cats, keyword=kw,
                transcript=ttext, concepts=concepts.get(wid), sub_name=sub_name):
            picked_items.append((r, ttext, sub_name))

    picked_items.sort(
        key=lambda item: (_facade().manifest.parse_date(item[0].get("发布时间")) or "0000-00-00",
                          str(item[0].get("作品ID") or "")),
        reverse=True,
    )
    by_type = {"视频": 0, "图集": 0}
    by_sub = {}
    stats = {g: {"total": 0, "ok": 0, "gap": 0} for g in ("video", "album", "ai")}
    gaps = []
    ai = pending = gap = 0
    for idx, (r, ttext, sub_name) in enumerate(picked_items, 1):
        seq = f"{idx:03d}"
        k = str(r.get("类型") or "")
        kind = "图集" if k == "图集" else "视频"
        by_type[kind] += 1
        a = str(r.get("AI相关") or "").strip()
        wid = str(r.get("作品ID") or "")
        if a in ("是", "否") and sub_name:
            by_sub[sub_name] = by_sub.get(sub_name, 0) + 1
        reasons = _facade().manifest.gap_reasons(r, kind, concepts.get(wid), ttext)
        bucket = "album" if kind == "图集" else "video"
        stats[bucket]["total"] += 1
        if a == "是":
            ai += 1
            stats["ai"]["total"] += 1
        elif a not in ("否",):
            pending += 1
        if reasons:
            gap += 1
            stats[bucket]["gap"] += 1
            if a == "是":
                stats["ai"]["gap"] += 1
            gaps.append({
                "序号": seq,
                "作品ID": wid,
                "标题": str(r.get("标题/文案") or "")[:80],
                "作品链接": str(r.get("作品链接") or "").strip(),
                "原因": "、".join(reasons),
                "建议": "在项目里对该条跑 AI 判定 / 转写 / 介绍 / 概念标引，"
                        "补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次",
            })
        else:
            stats[bucket]["ok"] += 1
            if a == "是":
                stats["ai"]["ok"] += 1
    ai_groups = []
    for cat_name, node in sorted(all_ai_tree.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        ai_groups.append({
            "name": cat_name,
            "count": node["count"],
            "subs": [
                {"name": sn, "count": sc}
                for sn, sc in sorted(node["subs"].items(), key=lambda kv: (-kv[1], kv[0]))
            ],
        })
    other_groups = []
    for grp_name, node in sorted(
        all_other_tree.items(),
        key=lambda kv: (1 if kv[0] == "综合与未归类" else 0, -kv[1]["count"], kv[0]),
    ):
        other_groups.append({
            "name": grp_name,
            "count": node["count"],
            "subs": [
                {"name": sn, "count": sc}
                for sn, sc in sorted(node["subs"].items(), key=lambda kv: (-kv[1], kv[0]))
            ],
        })
    top_authors = sorted(
        author_map.values(),
        key=lambda x: (-x["count"], -x["ai"], x["name"]),
    )[:20]
    category_tree = {
        "ai": {"total": all_ai_total, "groups": ai_groups},
        "other": {
            "total": all_other_total,
            "subs": [
                {"name": sn, "count": sc}
                for sn, sc in sorted(all_other_subs.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
            "groups": other_groups,
        },
        "authors": {
            "total_authors": len(author_map),
            "total_works": len(rows),
            "top": top_authors,
        },
        "pending": all_pending,
    }
    return {
        "ok": True, "from": frm, "to": to,
        "categories": cats, "keyword": kw,
        "total": len(rows), "in_range": len(picked_items),
        "by_type": by_type,
        "by_sub": sorted(({"子类别": k, "条数": v} for k, v in by_sub.items()),
                         key=lambda x: -x["条数"]),
        "category_tree": category_tree,
        "stats": stats,
        "gaps": gaps,
        "ai": ai, "ai_pending": pending, "gap": gap,
        "kb_dir": st["kb_dir"],
        "elapsed_ms": int((dt.datetime.now() - t0).total_seconds() * 1000),
    }

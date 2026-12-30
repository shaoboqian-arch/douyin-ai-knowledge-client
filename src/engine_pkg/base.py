# -*- coding: utf-8 -*-
"""引擎基础工具、日期范围、批次命名与状态/数据读写。"""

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


def _facade():
    """动态回查 engine 薄门面，确保 patch(\"engine.xxx\") 在运行时生效。"""
    mod = sys.modules.get('engine')
    if mod is None:
        import engine as mod
    return mod


STATE_NAME = "_整理状态.json"


LOG_DIR = "_日志"


def safe_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc(limit=6)}


def _emit(cb, payload):
    if cb:
        try:
            cb(payload)
        except Exception:
            pass


def _say(cb, text):
    if cb:
        try:
            cb(text)
        except Exception:
            pass


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_range(frm, to):
    """起止都含当天；允许两端都空、只填一端或两端都填。返回 (ok, frm, to, error)。"""
    frm, to = (frm or "").strip(), (to or "").strip()
    if not frm and not to:
        return True, "", "", ""
    d1 = d2 = None
    try:
        if frm:
            d1 = dt.date.fromisoformat(frm)
        if to:
            d2 = dt.date.fromisoformat(to)
    except ValueError:
        return False, frm, to, "日期格式：YYYY-MM-DD"
    if d1 and d2 and d2 < d1:
        return False, frm, to, "结束日期早于起始日期"
    return True, frm, to, ""


def batch_label(frm, to, has_filter=False):
    if not frm and not to:
        base = "all"
    elif frm and to:
        base = f"{frm}_{to}"
    elif frm:
        base = f"{frm}_latest"
    else:
        base = f"earliest_{to}"
    return f"{base}-filtered" if has_filter else base


def _unique_batch(dest, label):
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(dest, f"export-{label}-{stamp}")
    if not os.path.exists(base):
        return base
    i = 2
    while os.path.exists(f"{base}-{i}"):
        i += 1
    return f"{base}-{i}"


def _write_state(batch, payload):
    path = os.path.join(batch, _facade().STATE_NAME)
    os.makedirs(batch, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(path, 0x02)   # 内部状态，隐藏
    except Exception:
        pass
    return path


def read_state(batch):
    try:
        with open(os.path.join(batch, _facade().STATE_NAME), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def load_rows(project_dir):
    path = os.path.join(project_dir, "work", "rows_merged.json")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"缺少 {path}（先完整跑一次整理）")
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    if not isinstance(rows, list):
        raise ValueError("rows_merged.json 不是列表")
    return rows


def load_concepts(project_dir):
    path = os.path.join(project_dir, "work", "concepts_merged.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _atomic_dump_json(path, obj):
    _facade()._atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")

# -*- coding: utf-8 -*-
"""抖音收藏整理 · WebView2 液态玻璃界面本地桥接服务（仅绑定 127.0.0.1 随机端口）。"""
import datetime as dt
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlparse

import config
import detect
import engine
import homepage_monitor
import kbreport
import manifest
import mcp_config as mcpcfg
import media_gallery
import pipeline
import uke_viewer
from common import (
    APP_NAME, PHASES, VERSION, app_dir, build_ai_patch_prompt,
    data_dir, format_gap_rows, gap_heading, is_frozen, prefs_path, strip_gap_prefix,
)

GROUPS = (("video", "视频"), ("album", "图集"), ("ai", "其中 · AI 笔记"))
_GALLERY_BOOT_LOCK = threading.Lock()


def _ui_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "ui")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")


def _host_exe():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "host", "GlassHost.exe")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "host", "bin", "GlassHost.exe")


def _icon_path():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = os.path.join(sys._MEIPASS, "app.ico")
        if os.path.isfile(p):
            return p
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico")
    return p if os.path.isfile(p) else ""


def _default_dest():
    if is_frozen():
        return os.path.join(os.path.expanduser("~"), "Documents", APP_NAME)
    return os.path.join(os.path.dirname(app_dir()), "整理输出")


def _load_prefs():
    try:
        with open(prefs_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_prefs(**kw):
    try:
        cur = _load_prefs()
        cur.update({k: v for k, v in kw.items() if v is not None})
        os.makedirs(os.path.dirname(prefs_path()), exist_ok=True)
        with open(prefs_path(), "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
    except OSError:
        pass


def _blank_stats():
    return {g: {"total": 0, "ok": 0, "gap": 0} for g, _ in GROUPS}


def _load_cfg_safe():
    try:
        cfg = config.load()
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _ensure_gallery_manager(ctrl):
    """惰性创建并复用画廊管理器（兼容 object.__new__ 绕过 __init__ 的控制器）。"""
    mgr = getattr(ctrl, "_gallery_mgr", None)
    if mgr is None:
        with _GALLERY_BOOT_LOCK:
            mgr = getattr(ctrl, "_gallery_mgr", None)
            if mgr is None:
                mgr = media_gallery.GalleryManager()
                try:
                    ctrl._gallery_mgr = mgr
                except Exception:
                    pass
    return mgr


def _gallery_runtime_url(ctrl, sid, mgr=None, group=""):
    """优先复用主服务已挂载的画廊路由；未挂载时惰性拉起 127.0.0.1 临时画廊服务。"""
    mgr = mgr or _ensure_gallery_manager(ctrl)
    qs = {"sid": sid}
    with _GALLERY_BOOT_LOCK:
        base = getattr(ctrl, "_gallery_base_url", "") or ""
        tok = getattr(ctrl, "_gallery_token", "") or ""
        if not base:
            srv, port, srv_tok = media_gallery.create_gallery_server(manager=mgr)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            ctrl._gallery_local_srv = srv
            base = f"http://127.0.0.1:{port}"
            tok = srv_tok
            ctrl._gallery_base_url = base
            ctrl._gallery_token = tok
        if tok:
            qs["token"] = tok
        if group:
            qs["group"] = group
        return f"{base}/gallery/?{urlencode(qs)}"


def _try_open_gallery(ctrl, roots, title, profile, initial_group="", group_meta=None):
    """注册根目录并拉起内置画廊窗口；成功返回 (True, url, sid)，失败返回 (False, '', '')。"""
    try:
        if not os.path.isfile(media_gallery.gallery_index_html_path()):
            return False, "", ""
        mgr = _ensure_gallery_manager(ctrl)
        kwargs = {"title": title, "profile": profile, "initial_group": initial_group}
        if group_meta:
            kwargs["group_meta"] = group_meta
        sid = mgr.register_roots(roots, **kwargs)
        url = _gallery_runtime_url(ctrl, sid, mgr, group=initial_group)
        if media_gallery.open_gallery_window(url, title=title):
            return True, url, sid
    except Exception:
        pass
    return False, "", ""


def _open_via_explorer(path):
    try:
        os.startfile(path)
        return {"ok": True, "via": "explorer"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def _uke_dir_from_cfg():
    return str(_load_cfg_safe().get("uke_dir") or "").strip()


def _impl_open_batch(ctrl, mode="uke"):
    """路由 /api/open-folder：默认 UKE → 内置画廊（profile=folder）→ 资源管理器。"""
    p = str(getattr(ctrl, "last_batch", "") or "").strip()
    if not p or not os.path.isdir(p):
        return {"ok": False, "error": "目录不存在"}
    mode = str(mode or "uke").strip().lower()
    if mode == "explorer":
        return _open_via_explorer(p)
    if mode == "uke":
        try:
            res = uke_viewer.open_vault_dir_in_uke(
                p, uke_dir=_uke_dir_from_cfg(), title="抖音收藏资料库"
            )
        except Exception:
            res = {"ok": False}
        if isinstance(res, dict) and res.get("ok"):
            out = {"ok": True, "via": "uke"}
            if res.get("url"):
                out["url"] = res["url"]
            return out
    ok, url, sid = _try_open_gallery(
        ctrl, [p], title="抖音收藏导出批次", profile="folder"
    )
    if ok:
        return {"ok": True, "via": "gallery", "url": url, "sid": sid}
    return _open_via_explorer(p)


def _open_kb_fallback(kb):
    try:
        if detect.open_in_obsidian(kb):
            return {"ok": True, "via": "obsidian"}
    except Exception:
        pass
    return _open_via_explorer(kb)


def _impl_open_kb(ctrl, kb_dir="", mode="uke"):
    """路由 /api/settings/open-kb：默认 UKE 纯净视图 → Obsidian → 资源管理器。"""
    kb = str(kb_dir or "").strip()
    if not kb:
        cfg = _load_cfg_safe()
        kb = str(cfg.get("kb_dir") or "").strip() or detect.detect_kb_dir(
            str(cfg.get("project_dir") or "")
        )
    if not kb or not os.path.isdir(kb):
        return {"ok": False, "error": "知识库目录不可用"}
    mode = str(mode or "uke").strip().lower()
    if mode == "explorer":
        return _open_via_explorer(kb)
    if mode == "obsidian":
        return _open_kb_fallback(kb)
    try:
        res = uke_viewer.open_douyin_kb_in_uke(
            uke_dir=_uke_dir_from_cfg(), title="抖音收藏资料库"
        )
    except Exception:
        res = {"ok": False}
    if isinstance(res, dict) and res.get("ok"):
        return {"ok": True, "via": "uke"}
    return _open_kb_fallback(kb)


def _impl_homepage_open_folder(ctrl, dest, name="", mode="gallery"):
    """路由 /api/homepage/open-folder：默认内置画廊（profile=douyin），可指定 explorer。"""
    p = str(dest or "").strip()
    if not p or not os.path.isdir(p):
        return {"ok": False, "error": "目录不存在"}
    mode = str(mode or "gallery").strip().lower()
    if mode == "explorer":
        return _open_via_explorer(p)
    title = str(name or "").strip() or os.path.basename(os.path.normpath(p)) or p
    ok, url, sid = _try_open_gallery(ctrl, [p], title=title, profile="douyin")
    if ok:
        _track_hp_gallery_sid(ctrl, sid)
        return {"ok": True, "via": "gallery", "url": url, "sid": sid}
    return _open_via_explorer(p)


def _track_hp_gallery_sid(ctrl, sid):
    if not sid:
        return
    try:
        sids = getattr(ctrl, "_hp_gallery_sids", None)
        if not isinstance(sids, set):
            sids = set()
            ctrl._hp_gallery_sids = sids
        sids.add(str(sid))
    except Exception:
        pass


def _is_same_or_descendant(path_a: str, ancestor: str) -> bool:
    """判断 norm path_a 是否与 ancestor 相同或位于其下。"""
    try:
        na = os.path.normcase(os.path.realpath(path_a))
        nb = os.path.normcase(os.path.realpath(ancestor))
        return os.path.commonpath([na, nb]) == nb
    except (ValueError, OSError):
        return False


def _resolve_safe_trash_folder(cfg, hp, target_id, target_obj):
    """安全判定待移入回收站的人物资料文件夹。

    返回 (real_cand, err)：
    - real_cand == "" 且 err == ""：磁盘目录不存在，无需回收站操作；
    - err 非空：触发安全围栏，拒绝删除；
    - real_cand 非空且 err == ""：可安全移入回收站。
    """
    snap_targets = []
    try:
        snap = homepage_monitor.refresh_counts(cfg) or {}
        snap_targets = snap.get("targets") or []
    except Exception:
        snap_targets = []
    snap_map = {
        str(t.get("id")): t for t in snap_targets if isinstance(t, dict) and t.get("id")
    }
    st = snap_map.get(str(target_id or "")) or {}
    dest = str(target_obj.get("dest") or "").strip()
    in_place = bool(target_obj.get("in_place"))

    if in_place:
        cand = str(st.get("target_dir") or dest or "").strip()
    else:
        subdir = str(st.get("subdir") or "").strip()
        tdir = str(st.get("target_dir") or "").strip()
        if subdir and tdir and os.path.isdir(tdir):
            cand = tdir
        else:
            if not dest or not os.path.isdir(dest):
                return "", ""
            return None, "该条目未启用原路径且未定位到专属子目录，已阻止删除共享父目录"

    if not cand or not os.path.isdir(cand):
        return "", ""

    real_cand = os.path.realpath(cand)
    # 1) 禁止盘符根目录
    if os.path.dirname(real_cand) == real_cand:
        return None, "已阻止删除磁盘根目录"
    # 2) 禁止用户主目录
    try:
        home_real = os.path.realpath(os.path.expanduser("~"))
        if os.path.normcase(real_cand) == os.path.normcase(home_real):
            return None, "已阻止删除用户主目录"
    except OSError:
        pass
    # 3) 禁止与主配置关键目录相同或互为祖先
    for key, label in (("project_dir", "项目目录"), ("kb_dir", "知识库目录"), ("dest", "默认输出目录")):
        protected = str(cfg.get(key) or "").strip()
        if not protected:
            continue
        if _is_same_or_descendant(real_cand, protected) or _is_same_or_descendant(protected, real_cand):
            return None, f"该目录与{label}重合或存在包含关系，已阻止移入回收站"
    # 4) 禁止与其他追踪目标目录相同或包含其他追踪目标目录
    for other in hp.get("targets") or []:
        oid = str(other.get("id") or "")
        if oid == str(target_id or ""):
            continue
        ost = snap_map.get(oid) or {}
        for odir in (str(other.get("dest") or "").strip(), str(ost.get("target_dir") or "").strip()):
            if not odir:
                continue
            if _is_same_or_descendant(odir, real_cand):
                return None, "该目录与其他追踪目标共用或包含其他目标目录，已阻止移入回收站"
    return real_cand, ""


def _homepage_target_entries(cfg, hp):
    """从主页日更快照提取各目标 (id, 实际目录, 友好名, 本轮新增数)。"""
    snap_targets = []
    try:
        snap = homepage_monitor.refresh_counts(cfg) or {}
        snap_targets = snap.get("targets") or []
    except Exception:
        snap_targets = []
    snap_map = {
        str(t.get("id")): t for t in snap_targets if isinstance(t, dict) and t.get("id")
    }
    out = []
    for t in hp.get("targets") or []:
        tid = str(t.get("id") or "")
        dest = str(t.get("dest") or "").strip()
        st = snap_map.get(tid) or {}
        tdir = str(st.get("target_dir") or "").strip()
        local = tdir if (tdir and os.path.isdir(tdir)) else dest
        if local and os.path.isdir(local):
            real_dir = os.path.realpath(local)
            friendly = str(t.get("name") or "").strip() or os.path.basename(os.path.normpath(real_dir))
            try:
                latest_new = max(0, int(st.get("current_new_count") or 0))
            except (TypeError, ValueError):
                latest_new = 0
            out.append((tid, real_dir, friendly, latest_new))
    return out


def _homepage_target_dir_map(cfg, hp):
    """从主页日更快照提取各目标实际落盘目录（取不到快照时回退 target.dest）。"""
    return [(tid, real_dir) for tid, real_dir, _, _ in _homepage_target_entries(cfg, hp)]


def _impl_homepage_open_gallery(ctrl, initial_target_id="", initial_group=""):
    """路由 /api/homepage/open-gallery：把全部实际存在的日更目录聚合成多根画廊。"""
    cfg = _load_cfg_safe()
    hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
    entries = _homepage_target_entries(cfg, hp)
    dirs = []
    group_meta = []
    dir_owner = {}
    for tid, real_dir, friendly, latest_new in entries:
        key = os.path.normcase(real_dir)
        if key in dir_owner:
            owner_idx = dir_owner[key]
            group_meta[owner_idx]["latestNew"] += latest_new
            if not group_meta[owner_idx]["name"] and friendly:
                group_meta[owner_idx]["name"] = friendly
            continue
        dir_owner[key] = len(dirs)
        dirs.append(real_dir)
        group_meta.append({
            "name": friendly,
            "alias": os.path.basename(os.path.normpath(real_dir)) or friendly,
            "latestNew": latest_new,
        })
    if not dirs:
        return {"ok": False, "error": "暂无已存在的本地日更目录"}

    initial_group = str(initial_group or "").strip()
    if not initial_group and initial_target_id:
        wanted = str(initial_target_id)
        for tid, real_dir, _, _ in entries:
            if tid == wanted and os.path.normcase(real_dir) in dir_owner:
                initial_group = f"@{dir_owner[os.path.normcase(real_dir)]}"
                break

    ok, url, sid = _try_open_gallery(
        ctrl, dirs, title="主页日更画廊", profile="douyin",
        initial_group=initial_group, group_meta=group_meta,
    )
    if ok:
        _track_hp_gallery_sid(ctrl, sid)
        return {
            "ok": True, "via": "gallery", "url": url, "sid": sid,
            "count": len(dirs), "roots": list(dirs), "initial_group": initial_group,
        }
    res = _open_via_explorer(dirs[0])
    if res.get("ok"):
        res["count"] = len(dirs)
    return res


class DouyinWebController:
    def __init__(self):
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.tr_cancel = threading.Event()
        prefs = _load_prefs()
        cfg = config.load()

        self.dest = cfg.get("dest") or prefs.get("dest") or _default_dest()
        self.frm = cfg.get("frm") or ""
        self.to = cfg.get("to") or ""
        self.categories = []
        self.keyword = ""
        self.busy = False
        self.refreshing = False
        self.tr_busy = False
        self.tr_status = ""
        self.env_ready = False
        self.rows_ok = False
        self.rows_mtime = ""
        self.rows_mtime_ts = 0.0
        self.env_message = ""
        self.summary_text = "正在读取知识库现状…"
        self.range_hint = "留空表示全部；只影响导出的笔记，不影响采集"
        self.range_level = "muted"
        self.last_batch = ""
        self.report = {}
        self.panel_visible = False
        self.hint_text = ""
        self.retry_visible = False
        self.phase = ""
        self.phase_modes = {k: "pending" for k, _ in PHASES}
        self.progress = {"value": 0, "max": 1, "indeterminate": False}
        self.stats = _blank_stats()
        self._hp_gallery_sids = set()
        self.category_tree = None
        self.gaps = []
        self._prev_snapshot = None
        self.transient_notice = None
        self.state_text = "正在检查环境…"
        self.state_level = "muted"
        self.full_state = ""
        self.restored_stale = False
        self.last_preflight = None
        self.relogin_busy = False
        self.relogin_msg = ""
        self._gallery_mgr = None
        self._gallery_local_srv = None
        self._gallery_base_url = ""
        self._gallery_token = ""

        # 主页日更状态
        self.hp_cancel = threading.Event()
        self.hp_busy = False
        self.hp_current_target_id = ""
        self.hp_progress_text = ""
        self.hp_relogin_busy = False
        self.hp_relogin_msg = ""
        self.hp_snapshot = homepage_monitor.refresh_counts(cfg)

        self._restore_last(prefs)
        if cfg.get("auto_refresh_on_start", True):
            threading.Thread(target=self.refresh_env, kwargs={"preserve_state": False}, daemon=True).start()
        else:
            self.set_state("已关闭启动自动刷新；可点「刷新数据」读取最新状态", "muted")
        hp_cfg = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
        if (hp_cfg.get("enabled")
                and hp_cfg.get("auto_sync_on_start", True)
                and any(t.get("enabled") for t in hp_cfg.get("targets") or [])
                and os.environ.get("DYSYNC_NO_AUTO_SYNC") != "1"):
            threading.Thread(target=self._auto_homepage_sync, daemon=True).start()

    def set_state(self, text, level="muted"):
        self.full_state = str(text or "")
        self.state_text = self.full_state
        self.state_level = level

    def set_phase(self, name, skip_before=False):
        order = [k for k, _ in PHASES]
        idx = order.index(name) if name in order else -1
        modes = {}
        for i, k in enumerate(order):
            if skip_before and idx >= 0 and i < idx:
                modes[k] = "pending"
            elif name == "done" or (idx >= 0 and i < idx):
                modes[k] = "done"
            elif i == idx:
                modes[k] = "now"
            else:
                modes[k] = "pending"
        self.phase = name
        self.phase_modes = modes

    def _batch_time_ts(self, batch, st):
        for key in ("finished_at", "started_at"):
            val = str((st or {}).get(key) or "").strip()
            if val:
                try:
                    return dt.datetime.strptime(val, "%Y-%m-%d %H:%M:%S").timestamp()
                except ValueError:
                    pass
        for fp in (os.path.join(batch, engine.STATE_NAME), batch):
            try:
                return float(os.path.getmtime(fp))
            except OSError:
                pass
        return 0.0

    def _rows_mtime_ts(self):
        if self.rows_mtime_ts:
            return float(self.rows_mtime_ts)
        project = (config.load().get("project_dir") or "").strip()
        if not project:
            return 0.0
        rp = os.path.join(project, "work", "rows_merged.json")
        try:
            return float(os.path.getmtime(rp)) if os.path.isfile(rp) else 0.0
        except OSError:
            return 0.0

    def _restore_last(self, prefs):
        batch = (prefs or {}).get("last_batch") or ""
        if not batch or not os.path.isdir(batch):
            return
        st = engine.read_state(batch)
        if not st:
            return
        self.last_batch = batch
        try:
            rep = st.get("report") or kbreport.load(batch)
            if rep and rep.get("rows"):
                self.report = rep
        except Exception:
            pass
        if st.get("ok"):
            exp = st.get("export") or {}
            if exp.get("stats"):
                self.stats = exp["stats"]
            restored_gaps = exp.get("gap_items")
            if restored_gaps is None and int(exp.get("gaps") or 0) > 0:
                try:
                    restored_gaps = manifest.read_report(batch).get("gaps") or []
                except Exception:
                    restored_gaps = []
            if restored_gaps:
                self.gaps = list(restored_gaps)
            rows_ts = self._rows_mtime_ts()
            batch_ts = self._batch_time_ts(batch, st)
            rng = st.get("range") or {}
            same_rng = (str(rng.get("from") or ""), str(rng.get("to") or "")) == (self.frm, self.to)
            stale = (rows_ts > batch_ts + 1.0) or (rows_ts > 0 and not same_rng)
            self.restored_stale = bool(stale)
            self.panel_visible = True
            if stale:
                self.phase_modes = {k: ("done" if k == "check" else "pending") for k, _ in PHASES}
                self.set_state("上次导出批次已完成；知识库有更新，正在同步最新计数…", "text")
            else:
                self.set_phase("done")
                self.set_state("上次导出批次已完成；点「打开文件夹」查看批次", "text")
                self.hint_text = ""
        elif (st.get("collect") or {}).get("gates_ok"):
            self.panel_visible = True
            self.retry_visible = True
            self.set_state(st.get("error") or "上次未完成", "warn")
            self.hint_text = "上次在重建阶段中止，可用「续跑」重试，不必重新采集。"

    def snapshot(self):
        with self.lock:
            gap_rows = []
            for title, reason, full in format_gap_rows(self.gaps):
                gap_rows.append({
                    "title": str(title or "（无标题）"),
                    "reason": strip_gap_prefix(reason),
                    "full": str(full or ""),
                })
            project = (config.load().get("project_dir") or "").strip()
            tr_ids = [
                str(it.get("作品ID") or "").strip() for it in self.gaps
                if str(it.get("作品ID") or "").strip() and "语音转写" in str(it.get("原因") or "")
            ]
            has_tr = bool(tr_ids and detect.find_transcribe_script(project))
            now = time.time()
            tn = getattr(self, "transient_notice", None)
            notice_out = None
            if isinstance(tn, dict):
                rem_ms = int((float(tn.get("expires_at") or 0) - now) * 1000)
                if rem_ms > 0:
                    notice_out = {
                        "id": tn.get("id") or "",
                        "text": tn.get("text") or "",
                        "level": tn.get("level") or "err",
                        "duration_ms": int(tn.get("duration_ms") or 5000),
                        "remaining_ms": rem_ms,
                    }
                else:
                    self.transient_notice = None
            return {
                "app": APP_NAME,
                "version": VERSION,
                "dest": self.dest,
                "frm": self.frm,
                "to": self.to,
                "categories": list(getattr(self, "categories", []) or []),
                "keyword": str(getattr(self, "keyword", "") or ""),
                "busy": self.busy,
                "refreshing": self.refreshing,
                "tr_busy": self.tr_busy,
                "tr_status": self.tr_status,
                "has_tr": has_tr,
                "tr_count": len(tr_ids),
                "env_ready": self.env_ready,
                "rows_ok": self.rows_ok,
                "env_message": self.env_message,
                "summary_text": self.summary_text,
                "range_hint": self.range_hint,
                "range_level": self.range_level,
                "last_batch": self.last_batch,
                "has_folder": bool(self.last_batch and os.path.isdir(self.last_batch)),
                "has_report": bool(self.report and (self.report.get("rows") or [])),
                "panel_visible": self.panel_visible,
                "hint_text": self.hint_text,
                "retry_visible": self.retry_visible,
                "phase": self.phase,
                "phase_modes": dict(self.phase_modes),
                "progress": dict(self.progress),
                "stats": {k: dict(v) for k, v in self.stats.items()},
                "category_tree": getattr(self, "category_tree", None),
                "gap_count": len(self.gaps),
                "gap_heading": gap_heading(len(self.gaps)),
                "gaps": gap_rows,
                "state_text": self.state_text,
                "state_level": self.state_level,
                "full_state": self.full_state,
                "transient_notice": notice_out,
                "homepage": self._hp_payload_locked(),
            }

    def _hp_payload_locked(self):
        snap = dict(self.hp_snapshot or {})
        snap["busy"] = self.hp_busy
        snap["current_target_id"] = self.hp_current_target_id
        snap["progress_text"] = self.hp_progress_text
        snap["relogin_busy"] = self.hp_relogin_busy
        snap["relogin_msg"] = self.hp_relogin_msg
        return snap

    def _auto_homepage_sync(self):
        time.sleep(0.8)
        self.start_homepage_sync(target_id=None, auto=True, only_due=True)

    def homepage_state(self):
        with self.lock:
            return self._hp_payload_locked()

    def homepage_refresh(self):
        snap = homepage_monitor.refresh_counts()
        with self.lock:
            self.hp_snapshot = snap
            return self._hp_payload_locked()

    def start_homepage_sync(self, target_id=None, auto=False, only_due=False):
        with self.lock:
            if self.hp_busy:
                return {"ok": False, "error": "主页日更正在巡检中"}
            if self.busy:
                return {"ok": False, "error": "收藏同步正在运行，请稍后再试"}
            cfg = config.load()
            hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
            if not hp.get("enabled") and auto:
                return {"ok": False, "error": "主页日更未启用"}
            if target_id:
                targets = [t for t in hp.get("targets") or [] if t["id"] == target_id]
                if not targets:
                    return {"ok": False, "error": "找不到目标"}
            else:
                targets = [t for t in hp.get("targets") or [] if t.get("enabled")]
                if not targets:
                    return {"ok": False, "error": "暂无启用的追踪目标"}
            if auto and only_due:
                saved_targets = (homepage_monitor.load_state().get("targets") or {})
                due_list = [
                    t for t in targets
                    if homepage_monitor.compute_due_info(t, saved_targets.get(t["id"]) or {})["due"]
                ]
                if not due_list:
                    self.hp_progress_text = "全部目标均在巡检冷却期内"
                    return {"ok": True, "skipped": True}
            self.hp_busy = True
            self.hp_cancel.clear()
            self.hp_current_target_id = targets[0]["id"]
            self.hp_progress_text = ("启动自动巡检到期目标…" if auto else "正在准备巡检…")

        def on_prog(text):
            with self.lock:
                self.hp_progress_text = str(text or "")

        def on_t_start(tid):
            with self.lock:
                self.hp_current_target_id = str(tid or "")

        def on_t_done(_res):
            snap_mid = homepage_monitor.refresh_counts()
            with self.lock:
                self.hp_snapshot = snap_mid

        def work():
            res = homepage_monitor.run_all(
                target_id=target_id or None,
                cancel=self.hp_cancel,
                on_progress=on_prog,
                only_due=bool(only_due and not target_id),
                on_target_start=on_t_start,
                on_target_done=on_t_done,
            )
            snap = homepage_monitor.refresh_counts()
            with self.lock:
                self.hp_busy = False
                self.hp_current_target_id = ""
                self.hp_snapshot = snap
                self.hp_progress_text = res.get("summary") or res.get("error") or ""

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def stop_homepage_sync(self):
        self.hp_cancel.set()
        with self.lock:
            if self.hp_busy:
                self.hp_progress_text = "正在停止巡检…"
        return {"ok": True}

    def homepage_save_target(self, data):
        cfg = config.load()
        hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
        raw = {
            "id": data.get("id") or "",
            "name": data.get("name") or "",
            "url": data.get("url") or "",
            "mark": data.get("mark") or "",
            "dest": data.get("dest") or "",
            "script": data.get("script") or "",
            "enabled": data.get("enabled", True),
            "in_place": data.get("in_place", False),
            "schedule": data.get("schedule") or "auto",
        }
        norm = config.normalize_target(raw)
        if not norm:
            return {"ok": False, "error": "请填写目标名称和主页链接"}
        if not (norm["url"] or norm["script"]):
            return {"ok": False, "error": "请填写抖音主页链接"}
        if not norm["dest"]:
            return {"ok": False, "error": "请选择输出目录"}
        targets = list(hp.get("targets") or [])
        replaced = False
        for i, item in enumerate(targets):
            if item["id"] == norm["id"]:
                if not norm["script"] and item.get("script"):
                    norm["script"] = item["script"]
                targets[i] = norm
                replaced = True
                break
        if not replaced:
            seen = {t["id"] for t in targets}
            base = norm["id"]
            n = 2
            while norm["id"] in seen:
                norm["id"] = f"{base[:36]}-{n}"
                n += 1
            targets.append(norm)
        hp["targets"] = targets
        cfg["homepage_monitor"] = hp
        config.save(cfg)
        return {"ok": True, "target": norm, "homepage": self.homepage_refresh()}

    def homepage_toggle_target(self, target_id, enabled):
        cfg = config.load()
        hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
        found = False
        for item in hp.get("targets") or []:
            if item["id"] == target_id:
                item["enabled"] = bool(enabled)
                found = True
                break
        if not found:
            return {"ok": False, "error": "找不到目标"}
        cfg["homepage_monitor"] = hp
        config.save(cfg)
        return {"ok": True, "homepage": self.homepage_refresh()}

    def homepage_delete_target(self, target_id, trash_folder=False, trasher=None):
        tid = str(target_id or "")
        cfg = config.load()
        hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
        targets = list(hp.get("targets") or [])
        target_obj = next((t for t in targets if t["id"] == tid), None)
        if target_obj is None:
            return {"ok": False, "error": "找不到目标"}

        trashed_folder = ""
        if trash_folder:
            if getattr(self, "hp_busy", False):
                return {"ok": False, "error": "主页日更巡检进行中，请先停止后再删除"}
            real_cand, err = _resolve_safe_trash_folder(cfg, hp, tid, target_obj)
            if err:
                return {"ok": False, "error": err}
            if real_cand:
                do_trash = trasher or media_gallery._default_trash
                try:
                    out = do_trash([real_cand])
                except Exception as exc:
                    return {"ok": False, "error": f"移入回收站失败：{exc}"}
                if isinstance(out, tuple):
                    ok_trash, msg_trash = bool(out[0]), str(out[1] if len(out) > 1 else "")
                elif isinstance(out, dict):
                    ok_trash, msg_trash = bool(out.get("ok")), str(out.get("error") or "")
                else:
                    ok_trash, msg_trash = bool(out), ""
                if not ok_trash:
                    return {"ok": False, "error": f"移入回收站失败：{msg_trash or '未知错误'}"}
                trashed_folder = real_cand

        hp["targets"] = [t for t in targets if t["id"] != tid]
        cfg["homepage_monitor"] = hp
        config.save(cfg)

        # 同步清理 homepage_state.json 中该目标的运行状态
        try:
            saved = homepage_monitor.load_state()
            by_id = saved.get("targets") if isinstance(saved.get("targets"), dict) else None
            if by_id is not None and tid in by_id:
                by_id.pop(tid, None)
                homepage_monitor.save_state(saved)
        except Exception:
            pass

        # 注销活跃的主页画廊会话，避免旧会话残留已清空人物缓存
        if trash_folder:
            sids = list(getattr(self, "_hp_gallery_sids", None) or ())
            if sids:
                mgr = getattr(self, "_gallery_mgr", None)
                if mgr is not None:
                    for sid in sids:
                        try:
                            mgr.unregister(sid)
                        except Exception:
                            pass
                try:
                    self._hp_gallery_sids.clear()
                except Exception:
                    pass

        res = {"ok": True, "homepage": self.homepage_refresh()}
        if trash_folder:
            res["trashed_folder"] = trashed_folder
        return res

    def homepage_relogin(self):
        with self.lock:
            if self.hp_relogin_busy:
                return {"ok": False, "error": "独立主页 Cookie 续登进行中"}
            self.hp_relogin_busy = True
            self.hp_relogin_msg = "正在打开独立浏览器窗口，请完成扫码登录…"

        def work():
            res = homepage_monitor.refresh_cookie()
            snap = homepage_monitor.refresh_counts()
            with self.lock:
                self.hp_relogin_busy = False
                self.hp_snapshot = snap
                self.hp_relogin_msg = res.get("message") or res.get("error") or ""

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def _ensure_gallery_manager(self):
        return _ensure_gallery_manager(self)

    def _gallery_runtime_url(self, sid, mgr=None):
        return _gallery_runtime_url(self, sid, mgr)

    def open_folder(self, mode="uke"):
        return _impl_open_batch(self, mode=mode)

    def open_kb(self, kb_dir="", mode="uke"):
        return _impl_open_kb(self, kb_dir=kb_dir, mode=mode)

    def homepage_open_folder(self, dest, name="", mode="gallery"):
        return _impl_homepage_open_folder(self, dest, name=name, mode=mode)

    def homepage_open_gallery(self, initial_target_id="", initial_group=""):
        return _impl_homepage_open_gallery(self, initial_target_id, initial_group)

    def refresh_env(self, preserve_state=False):
        payload = engine.safe_call(engine.status)
        with self.lock:
            self._apply_env_locked(payload, preserve_state=preserve_state)
        if self.rows_ok and not self.busy:
            self.check_range(self.frm, self.to)
        return payload

    def _apply_env_locked(self, payload, preserve_state=False):
        p = payload if isinstance(payload, dict) else {}
        self.env_ready = bool(p.get("ready"))
        self.rows_ok = bool(p.get("rows_ok"))
        self.rows_mtime = p.get("rows_mtime") or ""
        self.rows_mtime_ts = float(p.get("rows_mtime_ts") or 0.0)
        missing = p.get("missing") or []
        acct = (p.get("account") or {}).get("nickname") or ""
        stats = p.get("kb_stats") or {}
        if stats:
            self.summary_text = (
                f"知识库：{stats.get('total', 0):,} 收藏 · "
                f"{stats.get('ai', 0):,} AI 笔记 · {stats.get('concepts', 0):,} 概念 · "
                f"{stats.get('pairs', 0):,} 共现"
            )
        else:
            self.summary_text = "尚未建立知识库；首次使用先做一次「全仓同步」"
        if self.env_ready:
            self.env_message = ""
            if not self.busy and not preserve_state:
                self.set_state(f"已就绪 · {acct}" if acct else "已就绪", "ok")
        else:
            self.env_message = p.get("message") or "环境未就绪"
            if not self.busy:
                self.set_state(("缺少 " + "、".join(missing)) if missing else self.env_message, "err")

    def check_range(self, frm, to, categories=None, keyword=None):
        with self.lock:
            cur_cats = list(getattr(self, "categories", []) or [])
            cur_kw = str(getattr(self, "keyword", "") or "")
        cats = manifest.normalize_categories(cur_cats if categories is None else categories)
        kw = manifest.normalize_keyword(cur_kw if keyword is None else keyword)
        ok, f_val, t_val, err = engine.parse_range(str(frm or "").strip(), str(to or "").strip())
        if not ok:
            msg = err or "日期格式：YYYY-MM-DD"
            with self.lock:
                self.range_hint = msg
                self.range_level = "warn"
            return {"ok": False, "error": msg}
        pre = engine.safe_call(engine.preflight, f_val, t_val, categories=cats, keyword=kw)
        with self.lock:
            self.frm, self.to, self.categories, self.keyword = f_val, t_val, cats, kw
            if pre.get("ok"):
                self.last_preflight = {"key": (f_val, t_val, tuple(cats), kw), "at": time.time(), "data": pre}
                self.category_tree = pre.get("category_tree")
                n = int(pre.get("in_range") or 0)
                has_filter = bool(cats or kw)
                if n:
                    bt = pre.get("by_type") or {}
                    prefix = "符合条件" if has_filter else "范围内"
                    self.range_hint = f"{prefix} {n:,} 条（视频 {bt.get('视频', 0):,} · 图集 {bt.get('图集', 0):,}）；采集仍为全量"
                    self.range_level = "ok"
                else:
                    self.range_hint = (
                        "符合条件 0 条：调整日期、类别或关键词，或留空导出全部"
                        if has_filter else "范围内 0 条：换一个日期，或留空导出全部"
                    )
                    self.range_level = "warn"
                if self.restored_stale and not self.busy:
                    self.restored_stale = False
                    self.stats = pre.get("stats") or _blank_stats()
                    self.gaps = pre.get("gaps") or []
                    self.phase_modes = {k: ("done" if k == "check" else "pending") for k, _ in PHASES}
                    gn = len(self.gaps)
                    state_suffix = f"待加工 {gn:,}" if gn else "全部就绪"
                    self.set_state(f"当前知识库 · {n:,} 条 · {state_suffix}（上次导出已旧）", "ok")
                    self.hint_text = ""
            else:
                self.range_hint = "留空表示全部；只影响导出的笔记，不影响采集"
                self.range_level = "muted"
        return pre

    def _preflight_cached(self, frm, to, categories=None, keyword=""):
        cats = manifest.normalize_categories(categories)
        kw = manifest.normalize_keyword(keyword)
        with self.lock:
            c = self.last_preflight
            if c and c.get("key") == (frm, to, tuple(cats), kw) and time.time() - c.get("at", 0) < 30:
                return c["data"]
        return engine.safe_call(engine.preflight, frm, to, categories=cats, keyword=kw)

    def _on_event(self, e):
        typ = (e or {}).get("type")
        with self.lock:
            if typ == "phase":
                self.set_phase(e.get("name", ""))
            elif typ == "plan":
                total = int(e.get("total") or 0)
                if total:
                    self.progress = {"value": 0, "max": total, "indeterminate": False}
            elif typ == "item":
                it = e.get("item") or {}
                g = it.get("group") if it.get("group") in ("video", "album") else "video"
                self.stats[g]["total"] += 1
                self.stats[g]["ok" if it.get("ok") else "gap"] += 1
                if it.get("ai"):
                    self.stats["ai"]["total"] += 1
                    self.stats["ai"]["ok" if it.get("ok") else "gap"] += 1
                if not self.progress.get("indeterminate"):
                    self.progress["value"] = int(self.progress.get("value") or 0) + 1
            elif typ == "gap":
                self.gaps.append(e.get("gap") or {})
            elif typ == "stage":
                name, state = e.get("name"), e.get("state")
                if name in self.phase_modes:
                    if state == "failed":
                        self.phase_modes[name] = "failed"
                    elif state == "skip":
                        self.phase_modes[name] = "done"

    def refresh_data(self, frm, to, categories=None, keyword=None):
        with self.lock:
            if self.busy or self.refreshing:
                return {"ok": False, "error": "忙"}
            cur_cats = list(getattr(self, "categories", []) or [])
            cur_kw = str(getattr(self, "keyword", "") or "")
            cats = manifest.normalize_categories(cur_cats if categories is None else categories)
            kw = manifest.normalize_keyword(cur_kw if keyword is None else keyword)
            ok, f_val, t_val, err = engine.parse_range(str(frm or "").strip(), str(to or "").strip())
            if not ok:
                return {"ok": False, "error": err}
            self.refreshing = True
            self.restored_stale = False
            self.last_preflight = None
            self.set_state("正在读取本机最新数据…", "muted")

        def work():
            st = engine.safe_call(engine.status)
            pre = (engine.safe_call(engine.preflight, f_val, t_val, categories=cats, keyword=kw)
                   if st.get("rows_ok") else None)
            with self.lock:
                self.refreshing = False
                self._apply_env_locked(st, preserve_state=True)
                if pre and pre.get("ok"):
                    self.frm, self.to, self.categories, self.keyword = f_val, t_val, cats, kw
                    self.last_preflight = {"key": (f_val, t_val, tuple(cats), kw), "at": time.time(), "data": pre}
                    n = int(pre.get("in_range") or 0)
                    bt = pre.get("by_type") or {}
                    has_filter = bool(cats or kw)
                    if n:
                        prefix = "符合条件" if has_filter else "范围内"
                        self.range_hint = f"{prefix} {n:,} 条（视频 {bt.get('视频', 0):,} · 图集 {bt.get('图集', 0):,}）；采集仍为全量"
                        self.range_level = "ok"
                    else:
                        self.range_hint = (
                            "符合条件 0 条：调整日期、类别或关键词，或留空导出全部"
                            if has_filter else "范围内 0 条：换一个日期，或留空导出全部"
                        )
                        self.range_level = "warn"
                    self.stats = pre.get("stats") or _blank_stats()
                    self.category_tree = pre.get("category_tree")
                    self.gaps = pre.get("gaps") or []
                    if not self.panel_visible:
                        self.phase_modes = {k: ("done" if k == "check" else "pending") for k, _ in PHASES}
                        self.panel_visible = True
                    gn = len(self.gaps)
                    state_suffix = f"待加工 {gn:,}" if gn else "全部就绪"
                    self.set_state(f"已刷新本地数据 · {n:,} 条 · {state_suffix}", "ok")
                    self.hint_text = ""
                elif not st.get("rows_ok"):
                    self.set_state("已刷新：还没有整理结果，请先点「全仓同步」", "warn")
                elif pre:
                    self.set_state(pre.get("error") or "刷新失败", "err")

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def start_sync(self, dest, frm, to, confirm_empty=False, incremental=False,
                   categories=None, keyword=""):
        dest = str(dest or "").strip()
        cats = manifest.normalize_categories(categories)
        kw = manifest.normalize_keyword(keyword)
        ok, f_val, t_val, err = engine.parse_range(str(frm or "").strip(), str(to or "").strip())
        with self.lock:
            if self.busy:
                return {"ok": False, "error": "任务进行中"}
            if not self.env_ready:
                return {"ok": False, "error": "环境未就绪，请先初始化本机环境"}
        if not dest:
            return {"ok": False, "error": "请先选导出目录"}
        if not ok:
            return {"ok": False, "error": err}
        pre = self._preflight_cached(f_val, t_val, categories=cats, keyword=kw)
        if pre.get("ok") and int(pre.get("in_range") or 0) == 0 and not confirm_empty:
            msg = ("所选筛选条件下 0 条，仍要快速增量拉取新收藏吗？"
                   if incremental else "所选筛选条件下 0 条，仍要全量扫描吗？")
            return {"ok": False, "needs_confirm": True, "error": msg}

        with self.lock:
            self.dest, self.frm, self.to = dest, f_val, t_val
            self.categories, self.keyword = cats, kw
            self._prev_snapshot = {
                "last_batch": self.last_batch,
                "report": self.report,
                "stats": {k: dict(v) for k, v in (self.stats or _blank_stats()).items()},
                "gaps": list(self.gaps or []),
                "category_tree": getattr(self, "category_tree", None),
                "state_text": self.state_text,
                "state_level": self.state_level,
                "full_state": self.full_state,
                "hint_text": self.hint_text,
            }
            self.transient_notice = None
            self.busy = True
            self.cancel.clear()
            self.restored_stale = False
            self.last_preflight = None
            self.stats = _blank_stats()
            self.category_tree = None
            self.gaps = []
            self.hint_text = ""
            self.retry_visible = False
            self.panel_visible = True
            self.set_phase("check")
            self.progress = {"value": 0, "max": 1, "indeterminate": True}
            self.set_state("校验账号与项目…", "muted")
        _save_prefs(dest=dest, frm=f_val, to=t_val)

        inc_flag = bool(incremental)

        def work():
            r = engine.safe_call(
                engine.sync, dest, f_val, t_val,
                on_event=self._on_event,
                on_progress=lambda m: self._set_prog_text(m),
                cancel=self.cancel,
                incremental=inc_flag,
                categories=cats,
                keyword=kw,
            )
            self._finish(r, mode="sync")

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def start_export(self, dest, frm, to, categories=None, keyword=""):
        dest = str(dest or "").strip()
        cats = manifest.normalize_categories(categories)
        kw = manifest.normalize_keyword(keyword)
        ok, f_val, t_val, err = engine.parse_range(str(frm or "").strip(), str(to or "").strip())
        with self.lock:
            if self.busy:
                return {"ok": False, "error": "任务进行中"}
            if not self.env_ready:
                return {"ok": False, "error": "环境未就绪"}
        if not dest:
            return {"ok": False, "error": "请先选导出目录"}
        if not ok:
            return {"ok": False, "error": err}
        pre = self._preflight_cached(f_val, t_val, categories=cats, keyword=kw)
        if pre.get("ok") and int(pre.get("in_range") or 0) == 0:
            return {"ok": False, "error": "所选筛选条件下 0 条，未生成批次。调整日期、类别或关键词，或留空导出全部。"}

        with self.lock:
            self.dest, self.frm, self.to = dest, f_val, t_val
            self.categories, self.keyword = cats, kw
            self._prev_snapshot = {
                "last_batch": self.last_batch,
                "report": self.report,
                "stats": {k: dict(v) for k, v in (self.stats or _blank_stats()).items()},
                "gaps": list(self.gaps or []),
                "category_tree": getattr(self, "category_tree", None),
                "state_text": self.state_text,
                "state_level": self.state_level,
                "full_state": self.full_state,
                "hint_text": self.hint_text,
            }
            self.transient_notice = None
            self.busy = True
            self.cancel.clear()
            self.restored_stale = False
            self.stats = _blank_stats()
            self.category_tree = None
            self.gaps = []
            self.hint_text = ""
            self.retry_visible = False
            self.panel_visible = True
            self.set_phase("export", skip_before=True)
            self.progress = {"value": 0, "max": 1, "indeterminate": True}
            self.set_state("用现有数据写批次…", "muted")
        _save_prefs(dest=dest, frm=f_val, to=t_val)

        def work():
            r = engine.safe_call(
                engine.export_only, dest, f_val, t_val,
                on_event=self._on_event,
                on_progress=lambda m: self._set_prog_text(m),
                categories=cats,
                keyword=kw,
            )
            self._finish(r, mode="export")

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def start_retry(self):
        with self.lock:
            if self.busy or not self.last_batch:
                return {"ok": False, "error": "没有可续跑的批次"}
            batch = self.last_batch
            self._prev_snapshot = {
                "last_batch": self.last_batch,
                "report": self.report,
                "stats": {k: dict(v) for k, v in (self.stats or _blank_stats()).items()},
                "gaps": list(self.gaps or []),
                "category_tree": getattr(self, "category_tree", None),
                "state_text": self.state_text,
                "state_level": self.state_level,
                "full_state": self.full_state,
                "hint_text": self.hint_text,
            }
            self.transient_notice = None
            self.busy = True
            self.cancel.clear()
            self.stats = _blank_stats()
            self.gaps = []
            self.panel_visible = True
            self.set_phase("rebuild")
            self.progress = {"value": 0, "max": 1, "indeterminate": True}
            self.set_state("重跑重建与导出（不重新采集）…", "muted")

        def work():
            r = engine.safe_call(
                engine.retry, batch,
                on_event=self._on_event,
                on_progress=lambda m: self._set_prog_text(m),
                cancel=self.cancel,
            )
            self._finish(r, mode="retry")

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def stop(self):
        self.cancel.set()
        with self.lock:
            if self.busy:
                self.set_state("正在停止…", "warn")
        return {"ok": True}

    def _set_prog_text(self, text):
        with self.lock:
            if self.busy and text:
                self.set_state(text, "muted")

    def _finish(self, payload, mode="sync"):
        p = payload or {}
        with self.lock:
            prev = getattr(self, "_prev_snapshot", None) or {}
            self._prev_snapshot = None
            self.busy = False
            self.progress = {"value": 1, "max": 1, "indeterminate": False}
            if p.get("ok") and p.get("unchanged"):
                if not self.last_batch and prev.get("last_batch"):
                    self.last_batch = prev["last_batch"]
                if not self.report and prev.get("report"):
                    self.report = prev["report"]
                if p.get("stats"):
                    self.stats = p["stats"]
                elif prev.get("stats"):
                    self.stats = prev["stats"]
                if p.get("gaps") is not None:
                    self.gaps = p["gaps"]
                self.set_phase("done")
                self.env_message = ""
                ct = int(p.get("collect_total") or 0)
                self.set_state(f"无变动 · 收藏 {ct:,} 条（0 新增 / 0 取消），未生成重复批次", "ok")
                self.hint_text = ""
            elif p.get("ok"):
                self.last_batch = p.get("batch_path") or self.last_batch or prev.get("last_batch") or ""
                _save_prefs(last_batch=self.last_batch)
                if p.get("stats"):
                    self.stats = p["stats"]
                if p.get("gaps") is not None:
                    self.gaps = p["gaps"]
                if mode == "sync":
                    self.set_phase("done")
                else:
                    self.phase_modes["export"] = "done"
                    self.phase_modes["done"] = "done"
                self.env_message = ""
                if p.get("report"):
                    self.report = p["report"]
                elif mode == "export" and prev.get("report"):
                    self.report = prev["report"]
                elif not self.report and prev.get("report"):
                    self.report = prev["report"]
                total = int(p.get("total") or 0)
                gn = int(p.get("gap_count") or 0)
                state_suffix = f"待加工 {gn:,}" if gn else "全部就绪"
                if mode == "export":
                    self.set_state(f"导出完成 · {total:,} 条 · {state_suffix}", "ok")
                elif mode == "retry":
                    self.set_state(f"续跑完成 · {total:,} 条 · {state_suffix}", "ok")
                else:
                    new = int(p.get("new_count") or 0)
                    self.set_state(f"完成 · {total:,} 条 · 新增 {new:,} · {state_suffix}", "ok")
                self.hint_text = ""
            elif p.get("cancelled") or self.cancel.is_set():
                if prev:
                    self.last_batch = prev.get("last_batch") or self.last_batch
                    self.report = prev.get("report") or self.report
                    self.stats = prev.get("stats") or self.stats
                    self.gaps = prev.get("gaps") if prev.get("gaps") is not None else self.gaps
                    self.category_tree = prev.get("category_tree")
                    self.hint_text = prev.get("hint_text") or ""
                    self.set_state(prev.get("state_text") or "已就绪", prev.get("state_level") or "ok")
                else:
                    self.set_state("已就绪", "ok")
                self.retry_visible = False
                self.transient_notice = {
                    "id": f"stop-{int(time.time() * 1000)}",
                    "text": p.get("error") or "已停止本轮整理；已采集的原始数据保留在项目里，未生成交付。",
                    "level": "err",
                    "duration_ms": 5000,
                    "expires_at": time.time() + 5.0,
                }
            else:
                self.set_state(p.get("error") or "操作失败", "err")
                batch = p.get("batch_path")
                st = p.get("state") or {}
                if batch:
                    self.last_batch = batch
                    _save_prefs(last_batch=batch)
                if batch and (st.get("collect") or {}).get("gates_ok") and st.get("stage") != "done":
                    self.hint_text = "这一批在重建阶段中止，已采集的数据可用「续跑」重试，不必重新采集。"
                    self.retry_visible = True
                else:
                    self.hint_text = ""
                    self.retry_visible = False
        threading.Thread(target=self.refresh_env, kwargs={"preserve_state": True}, daemon=True).start()

    def report_payload(self):
        with self.lock:
            rep = getattr(self, "report", None) or {}
            last_batch = getattr(self, "last_batch", "") or ""
            gaps = list(getattr(self, "gaps", None) or [])
            stats = getattr(self, "stats", None) or {}
        if not rep and last_batch:
            try:
                rep = kbreport.load(last_batch) or {}
            except Exception:
                rep = {}
        md = kbreport.render_md(rep) if rep else ""
        gap_count = len(gaps)
        live_total = int((stats.get("video") or {}).get("total", 0)) + int((stats.get("album") or {}).get("total", 0))
        live_ai = int((stats.get("ai") or {}).get("total", 0))
        rep_metrics = (rep or {}).get("metrics") or {}
        hist_pending = int(rep_metrics.get("new_pending") or 0) + int(rep_metrics.get("pending") or 0)
        has_hist_warn = any(str(r.get("状态") or "").lower() == "warn" for r in ((rep or {}).get("rows") or []))
        stale_vs_report = bool(
            rep and (
                (live_total and rep_metrics.get("total") is not None and live_total != int(rep_metrics.get("total") or 0))
                or (live_ai and rep_metrics.get("ai") is not None and live_ai != int(rep_metrics.get("ai") or 0))
                or ((hist_pending > 0 or has_hist_warn) and gap_count == 0)
            )
        )
        return {
            "ok": bool(rep),
            "report": rep or {},
            "markdown": md,
            "live": {
                "gap_count": gap_count,
                "total": live_total,
                "ai": live_ai,
                "stale_vs_report": stale_vs_report,
            },
        }

    def gaps_payload(self):
        with self.lock:
            project = (config.load().get("project_dir") or "").strip()
            lines = []
            for i, it in enumerate(self.gaps, 1):
                title = (it.get("标题") or "").strip() or "（无标题）"
                reason = strip_gap_prefix(it.get("原因", ""))
                lines.append(f"{i}. [{it.get('序号','')}] {title}")
                lines.append(f"   缺：{reason}")
                if it.get("作品链接"):
                    lines.append(f"   作品：{it['作品链接']}")
            tr_ids = [
                str(it.get("作品ID") or "").strip() for it in self.gaps
                if str(it.get("作品ID") or "").strip() and "语音转写" in str(it.get("原因") or "")
            ]
            has_tr = bool(tr_ids and detect.find_transcribe_script(project))
            return {
                "ok": True,
                "count": len(self.gaps),
                "text": "\n".join(lines),
                "ai_prompt": build_ai_patch_prompt(self.gaps, project) if self.gaps else "",
                "has_tr": has_tr,
                "tr_count": len(tr_ids),
                "tr_busy": self.tr_busy,
                "tr_status": self.tr_status,
            }

    def start_transcribe(self):
        with self.lock:
            if self.busy:
                return {"ok": False, "error": "主界面正在执行同步，请稍后再转写"}
            if self.tr_busy:
                return {"ok": False, "error": "转写进行中"}
            project = (config.load().get("project_dir") or "").strip()
            tr_ids = [
                str(it.get("作品ID") or "").strip() for it in self.gaps
                if str(it.get("作品ID") or "").strip() and "语音转写" in str(it.get("原因") or "")
            ]
            if not tr_ids or not detect.find_transcribe_script(project):
                return {"ok": False, "error": "没有可转写的缺失视频"}
            self.tr_busy = True
            self.tr_cancel.clear()
            self.tr_status = f"正在转写 {len(tr_ids)} 条缺失视频…"

        def work():
            res = engine.safe_call(
                engine.transcribe_missing, tr_ids,
                on_line=lambda ln: self._set_tr_status(ln),
                cancel=self.tr_cancel,
                project_dir=project,
            )
            with self.lock:
                self.tr_busy = False
                if res.get("ok"):
                    self.tr_status = "转写完成，正在刷新数据…"
                else:
                    self.tr_status = res.get("error") or "转写未完成"
            if res.get("ok"):
                self.refresh_data(self.frm, self.to)

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def _set_tr_status(self, line):
        s = str(line or "").strip()
        if s:
            with self.lock:
                self.tr_status = s if len(s) <= 80 else s[:77] + "…"

    def settings_load(self):
        cfg = config.load()
        project = cfg.get("project_dir", "")
        kb = cfg.get("kb_dir", "") or detect.detect_kb_dir(project)
        acct = cfg.get("expect_nickname") or ""
        sec = detect.mask_sec_uid(cfg.get("expect_sec_uid", ""))
        obs_exe = detect.find_obsidian(cfg.get("obsidian_exe", ""))
        obs_n = len(detect.obsidian_vaults()) if obs_exe else 0
        st = engine.safe_call(engine.status)
        return {
            "ok": True,
            "project_dir": project,
            "kb_dir": kb,
            "kb_enabled": bool(cfg.get("kb_enabled", True)),
            "account_display": f"{acct}  {sec}".strip(),
            "expect_nickname": acct,
            "expect_sec_uid": cfg.get("expect_sec_uid", ""),
            "obsidian_installed": bool(obs_exe),
            "obsidian_vault_count": obs_n,
            "kb_stats": (st or {}).get("kb_stats") or {},
            "mcp_path": mcpcfg.mcp_json_path(),
            "mcp_fragment": mcpcfg.fragment_text(),
            "relogin_busy": self.relogin_busy,
            "relogin_msg": self.relogin_msg,
            "auto_refresh_on_start": bool(cfg.get("auto_refresh_on_start", True)),
            "uke_dir": str(cfg.get("uke_dir") or ""),
            "homepage_monitor": config.normalize_homepage_monitor(cfg.get("homepage_monitor")),
        }

    def settings_save(self, data):
        project = str(data.get("project_dir") or "").strip()
        kb = str(data.get("kb_dir") or "").strip()
        kb_on = bool(data.get("kb_enabled", True))
        cfg = config.load()
        cfg["project_dir"] = project
        cfg["kb_dir"] = kb
        cfg["kb_enabled"] = kb_on
        if "auto_refresh_on_start" in data:
            cfg["auto_refresh_on_start"] = bool(data.get("auto_refresh_on_start"))
        if "uke_dir" in data and isinstance(data.get("uke_dir"), str):
            cfg["uke_dir"] = data["uke_dir"].strip()
        hp = config.normalize_homepage_monitor(cfg.get("homepage_monitor"))
        if "hp_enabled" in data:
            hp["enabled"] = bool(data.get("hp_enabled"))
        if "hp_auto_sync" in data:
            hp["auto_sync_on_start"] = bool(data.get("hp_auto_sync"))
        if "hp_cookie_file" in data and isinstance(data.get("hp_cookie_file"), str):
            hp["cookie_file"] = data["hp_cookie_file"].strip()
        cfg["homepage_monitor"] = hp
        config.save(cfg)
        self.homepage_refresh()
        threading.Thread(target=self.refresh_env, kwargs={"preserve_state": False}, daemon=True).start()
        return {"ok": True}

    def refresh_cookie(self, project):
        project = str(project or config.load().get("project_dir", "")).strip()
        cfg = config.load()
        py = detect.resolve_python(project, cfg.get("python", ""))
        if not detect.is_project_dir(project) or not py:
            return {"ok": False, "error": "请先配置正确的项目目录与 .venv 解释器"}
        script = detect.find_cookie_refresh_script(project)
        if not script:
            return {"ok": False, "error": "当前项目未提供扫码续登脚本（cdp_cookie_tieniu.py）"}
        with self.lock:
            if self.relogin_busy:
                return {"ok": False, "error": "扫码续登正在进行中"}
            self.relogin_busy = True
            self.relogin_msg = "正在启动独立浏览器窗口，请在弹出窗口中完成抖音扫码登录…"

        def work():
            r_login = pipeline.run_script(
                py, script, [], project,
                os.path.join(data_dir(), "_cookie_refresh.log"), timeout=930)
            r_probe, info = None, {}
            if r_login.get("code") == 0:
                r_probe = pipeline.run_script(
                    py, os.path.join(project, "probe_account.py"), [], project,
                    os.path.join(data_dir(), "_probe.log"))
                info = pipeline.scan_stdout(r_probe.get("lines") or [])
            with self.lock:
                self.relogin_busy = False
                if r_login.get("code") != 0:
                    tail = " / ".join((r_login.get("lines") or [])[-2:])
                    self.relogin_msg = f"扫码续登未完成：{tail or r_login.get('error') or '请重试'}"
                    return
                acct = (info or {}).get("account") or {}
                got = (acct.get("sec_uid") or "").strip()
                expect = (config.load().get("expect_sec_uid") or "").strip()
                if not r_probe or r_probe.get("code") != 0 or not got:
                    self.relogin_msg = "扫码已完成，但校验账号失败；请重新校验确认登录态"
                    return
                if expect and got != expect:
                    nick = acct.get("nickname") or detect.mask_sec_uid(got)
                    self.relogin_msg = f"扫码账号「{nick}」与当前设置不一致"
                    return
                nick = acct.get("nickname") or detect.mask_sec_uid(got)
                self.relogin_msg = f"扫码续登并校验通过：{nick}"
            self.refresh_env(preserve_state=True)

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}


class _Handler(BaseHTTPRequestHandler):
    controller = None
    token = ""
    ui_root = ""
    gallery_manager = None

    def log_message(self, format, *args):
        return

    def _get_gallery_manager(self):
        mgr = getattr(self, "gallery_manager", None)
        if mgr is None and self.controller is not None:
            mgr = getattr(self.controller, "_gallery_mgr", None)
        if mgr is None:
            mgr = _ensure_gallery_manager(self.controller) if self.controller is not None else media_gallery.GalleryManager()
        self.gallery_manager = mgr
        return mgr

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _check_token(self):
        got = self.headers.get("X-Auth-Token") or ""
        return bool(got) and secrets.compare_digest(got, self.token)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or "0")
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 2 * 1024 * 1024))
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _serve_static(self, rel_path):
        rel = rel_path.lstrip("/") or "index.html"
        if ".." in rel or rel.startswith("/"):
            self.send_error(403)
            return
        full = os.path.normpath(os.path.join(self.ui_root, rel))
        if not full.startswith(os.path.normpath(self.ui_root)):
            self.send_error(403)
            return
        if not os.path.isfile(full):
            self.send_error(404)
            return
        ctype, _ = mimetypes.guess_type(full)
        if full.endswith(".woff2"):
            ctype = "font/woff2"
        elif full.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif full.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif full.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        with open(full, "rb") as f:
            data = f.read()
        if full.endswith("index.html"):
            inject = f'<script>window.__APP_TOKEN__={json.dumps(self.token)};</script>'.encode("utf-8")
            data = data.replace(b"</head>", inject + b"</head>", 1)
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if media_gallery.is_gallery_path(path):
            media_gallery.dispatch_gallery_get(self, self._get_gallery_manager(), token=self.token)
            return
        if path.startswith("/api/"):
            if not self._check_token():
                self._send_json(403, {"ok": False, "error": "unauthorized"})
                return
            if path == "/api/state":
                self._send_json(200, self.controller.snapshot())
            elif path == "/api/gaps":
                self._send_json(200, self.controller.gaps_payload())
            elif path == "/api/report":
                self._send_json(200, self.controller.report_payload())
            elif path == "/api/settings/status":
                self._send_json(200, self.controller.settings_load())
            elif path == "/api/homepage/state":
                self._send_json(200, self.controller.homepage_state())
            else:
                self._send_json(404, {"ok": False, "error": "not found"})
            return
        self._serve_static(path)

    def do_HEAD(self):
        path = urlparse(self.path).path
        if media_gallery.is_gallery_path(path):
            media_gallery.dispatch_gallery_get(self, self._get_gallery_manager(), token=self.token)
            return
        self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/api/gallery/"):
            data = self._read_json()
            media_gallery.dispatch_gallery_post(self, data, self._get_gallery_manager(), token=self.token)
            return
        if not path.startswith("/api/"):
            self.send_error(404)
            return
        if not self._check_token():
            self._send_json(403, {"ok": False, "error": "unauthorized"})
            return
        data = self._read_json()
        if path == "/api/range-check":
            self._send_json(200, self.controller.check_range(
                data.get("frm"), data.get("to"),
                categories=data.get("categories"), keyword=data.get("keyword")))
        elif path == "/api/sync":
            self._send_json(200, self.controller.start_sync(
                data.get("dest"), data.get("frm"), data.get("to"),
                bool(data.get("confirm_empty")), bool(data.get("incremental")),
                categories=data.get("categories"), keyword=data.get("keyword") or ""))
        elif path == "/api/export":
            self._send_json(200, self.controller.start_export(
                data.get("dest"), data.get("frm"), data.get("to"),
                categories=data.get("categories"), keyword=data.get("keyword") or ""))
        elif path == "/api/refresh":
            self._send_json(200, self.controller.refresh_data(
                data.get("frm"), data.get("to"),
                categories=data.get("categories"), keyword=data.get("keyword")))
        elif path == "/api/retry":
            self._send_json(200, self.controller.start_retry())
        elif path == "/api/stop":
            self._send_json(200, self.controller.stop())
        elif path == "/api/open-folder":
            if callable(getattr(self.controller, "open_folder", None)):
                res = self.controller.open_folder(mode=data.get("mode") or "uke")
            else:
                res = _impl_open_batch(self.controller, mode=data.get("mode") or "uke")
            self._send_json(200, res)
        elif path == "/api/open-work":
            project = (config.load().get("project_dir") or "").strip()
            p = os.path.join(project, "work") if project else ""
            if p and os.path.isdir(p):
                os.startfile(p)
                self._send_json(200, {"ok": True})
            else:
                self._send_json(200, {"ok": False, "error": "work 目录不存在"})
        elif path == "/api/transcribe":
            self._send_json(200, self.controller.start_transcribe())
        elif path == "/api/settings/save":
            self._send_json(200, self.controller.settings_save(data))
        elif path == "/api/settings/autodetect":
            cur = str(data.get("project_dir") or "").strip()
            hits = detect.candidate_project_dirs(cur) or detect.candidate_project_dirs(cur, deep=True)
            if hits:
                self._send_json(200, {"ok": True, "project_dir": hits[0], "kb_dir": detect.detect_kb_dir(hits[0])})
            else:
                self._send_json(200, {"ok": False, "error": "没找到 TikTokDownloader；请用「浏览…」指定"})
        elif path == "/api/settings/open-kb":
            kb_dir = str(data.get("kb_dir") or "").strip()
            mode = str(data.get("mode") or "uke")
            if callable(getattr(self.controller, "open_kb", None)):
                res = self.controller.open_kb(kb_dir=kb_dir, mode=mode)
            else:
                res = _impl_open_kb(self.controller, kb_dir=kb_dir, mode=mode)
            self._send_json(200, res)
        elif path == "/api/settings/refresh-cookie":
            self._send_json(200, self.controller.refresh_cookie(data.get("project_dir")))
        elif path == "/api/settings/write-mcp":
            self._send_json(200, engine.safe_call(mcpcfg.merge_into))
        elif path == "/api/settings/test-mcp":
            self._send_json(200, engine.safe_call(mcpcfg.test_connection))
        elif path == "/api/homepage/refresh":
            self._send_json(200, {"ok": True, "homepage": self.controller.homepage_refresh()})
        elif path == "/api/homepage/run":
            self._send_json(200, self.controller.start_homepage_sync(
                data.get("target_id") or None,
                auto=False,
                only_due=bool(data.get("only_due")),
            ))
        elif path == "/api/homepage/stop":
            self._send_json(200, self.controller.stop_homepage_sync())
        elif path == "/api/homepage/target/save":
            self._send_json(200, self.controller.homepage_save_target(data))
        elif path == "/api/homepage/target/toggle":
            self._send_json(200, self.controller.homepage_toggle_target(
                str(data.get("id") or ""), bool(data.get("enabled"))))
        elif path == "/api/homepage/target/delete":
            self._send_json(200, self.controller.homepage_delete_target(
                str(data.get("id") or ""),
                trash_folder=bool(data.get("trash_folder")),
            ))
        elif path == "/api/homepage/open-folder":
            dest = str(data.get("dest") or "").strip()
            name = str(data.get("name") or "")
            mode = str(data.get("mode") or "gallery")
            if callable(getattr(self.controller, "homepage_open_folder", None)):
                res = self.controller.homepage_open_folder(dest, name=name, mode=mode)
            else:
                res = _impl_homepage_open_folder(self.controller, dest, name=name, mode=mode)
            self._send_json(200, res)
        elif path == "/api/homepage/open-gallery":
            initial_target_id = str(data.get("initial_target_id") or "").strip()
            initial_group = str(data.get("initial_group") or "").strip()
            if callable(getattr(self.controller, "homepage_open_gallery", None)):
                res = self.controller.homepage_open_gallery(
                    initial_target_id=initial_target_id, initial_group=initial_group
                )
            else:
                res = _impl_homepage_open_gallery(
                    self.controller, initial_target_id=initial_target_id,
                    initial_group=initial_group,
                )
            self._send_json(200, res)
        elif path == "/api/homepage/relogin":
            self._send_json(200, self.controller.homepage_relogin())
        else:
            self._send_json(404, {"ok": False, "error": "not found"})


def create_server(controller=None, token=None):
    ctrl = controller or DouyinWebController()
    tok = token or secrets.token_urlsafe(24)
    ui_dir_path = _ui_dir()
    mgr = _ensure_gallery_manager(ctrl)

    class BoundHandler(_Handler):
        controller = ctrl
        token = tok
        ui_root = ui_dir_path
        gallery_manager = mgr

    srv = ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
    port = srv.server_address[1]
    try:
        ctrl._gallery_base_url = f"http://127.0.0.1:{port}"
        ctrl._gallery_token = tok
    except Exception:
        pass
    return srv, port, tok, ctrl


def run():
    host = _host_exe()
    ui_root = _ui_dir()
    if not os.path.isfile(host) or not os.path.isfile(os.path.join(ui_root, "index.html")):
        return False
    srv, port, _tok, _ctrl = create_server()
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{port}/index.html"
        userdata = os.path.join(
            os.environ.get("LOCALAPPDATA") or data_dir(),
            "抖音收藏整理", "WebView2",
        )
        cmd = [
            host,
            "--url", url,
            "--title", f"{APP_NAME}  {VERSION}",
            "--width", "760",
            "--height", "324",
            "--min-width", "700",
            "--min-height", "296",
            "--userdata", userdata,
            "--parent-pid", str(os.getpid()),
        ]
        ico = _icon_path()
        if ico:
            cmd.extend(["--icon", ico])
        proc = subprocess.Popen(cmd, cwd=os.path.dirname(host))
        rc = proc.wait()
        if rc == 42:
            return False
        return True
    except Exception:
        return False
    finally:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass

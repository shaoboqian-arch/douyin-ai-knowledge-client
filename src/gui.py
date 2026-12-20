# -*- coding: utf-8 -*-
"""主界面：先写清「导出到哪、导出哪段」，再按职责分开动作（全仓同步 / 刷新数据 / 导出文件夹）。"""
import datetime as dt
import json
import os
import queue
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

import config
import detect
import engine
import manifest
import settings as settings_ui
import setup_env
from common import (
    APP_NAME, PHASES, VERSION, DeferredCall, app_dir,
    build_ai_patch_prompt, format_gap_rows, gap_heading, is_frozen,
    prefs_path, strip_gap_prefix,
)
from ui_kit import (
    ACCENT, BG, BORDER, CARD, CARD_LINE, CYAN, DONE_BG, ERR, ERR_BG, ERR_BORDER,
    MUTED, PANEL, ROW_ALT, SURFACE, TEXT, TRACK, WARN,
    CapsuleButton, DatePicker, GlassCard, GlassScrollbar, PhaseBadge, ProgressBar,
    RoundedEntry, Tooltip, apply_icon, apply_theme, center, fonts, num_font,
)

W = 780
BASE_H = 342
PANEL_H = 420
PANEL_COMPACT_H = 264
HINT_H = 78

GROUPS = (("video", "视频"), ("album", "图集"), ("ai", "其中 · AI 笔记"))


def default_dest():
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


def _card(parent, title, title_font):
    """QuotaView V3 圆角炭灰玻璃分区卡片，返回 (outer, body)。"""
    outer = GlassCard(parent, parent_bg=BG, fill=CARD, radius=14, padx=20, pady=15)
    inner = outer.body
    tk.Label(inner, text=title, font=title_font,
             bg=CARD, fg=TEXT, anchor="w").pack(fill="x", pady=(0, 12))
    body = tk.Frame(inner, bg=CARD)
    body.pack(fill="both", expand=True)
    return outer, body


class App:
    def __init__(self, root, font_main, font_small, family):
        self.root = root
        self.q = queue.Queue()
        self.busy = False
        self._refreshing = False
        self.cancel = threading.Event()
        self.dirty = False
        self.panel_visible = False
        self.hint_visible = False
        self.full_state = ""
        self.env_message = ""
        self.env_ready = False
        self.rows_ok = False
        self.rows_mtime = ""
        self.rows_mtime_ts = 0.0
        self._env_seq = 0
        self._restored_stale = False
        self._panel_source = ""
        self.last_batch = ""
        # 日期范围提示的预检要读全量 rows + 转写稿，放后台线程，别卡住窗口（F-3）。
        # with_args 让回调知道这份结果对应哪段日期，供点击动作复用。
        self._range_call = DeferredCall(root, engine.preflight, self._on_preflight,
                                        with_args=True)
        self._last_preflight = None
        self.last_state = {}
        self.report = {}
        self.stats = _blank_stats()
        self.gaps = []
        self.font_main = font_main
        self.font_small = font_small
        self.family = family

        root.title(f"{APP_NAME}  {VERSION}")
        root.resizable(True, True)
        root.minsize(W, BASE_H)
        root.configure(bg=BG)
        apply_icon(root)
        apply_theme(root)
        center(root, W, BASE_H)

        f = tk.Frame(root, bg=BG, padx=24, pady=18)
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(6, weight=1)

        # 标题行
        head = tk.Frame(f, bg=BG)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(1, weight=1)
        tk.Label(head, text="抖音收藏整理", font=(family, 16, "bold"),
                 bg=BG, fg=TEXT, anchor="w").grid(row=0, column=0, sticky="w")
        ver_pill = PhaseBadge(head, text=f"V{VERSION}", font=(family, 8), width=52, height=20, bg=BG)
        ver_pill.grid(row=0, column=1, sticky="w", padx=(10, 0), pady=(2, 0))
        self.btn = CapsuleButton(head, text="⚠️ 全仓同步", command=self.primary_action,
                                 primary=True, width=118, height=34,
                                 font=(family, 10, "bold"))
        self.btn.grid(row=0, column=2, sticky="e", padx=(0, 8))
        Tooltip(self.btn, lambda: "必做的一次全收藏扫描：扫完重建知识库，再导出所选范围；"
                                  "每条收藏约 1 秒，用时随收藏数等比变化",
                font=font_small)
        self.refresh_btn = CapsuleButton(head, text="刷新数据", command=self.refresh_data,
                                         width=88, height=34, font=font_small)
        self.refresh_btn.grid(row=0, column=3, sticky="e", padx=(0, 8))
        Tooltip(self.refresh_btn,
                lambda: "重读本机项目与知识库最新结果，刷新计数与待加工清单，不联网采集、不生成文件夹",
                font=font_small)
        CapsuleButton(head, text="设置", command=self.open_settings, width=68,
                      height=34, font=font_small).grid(row=0, column=4, sticky="e")

        self.summary = tk.Label(f, text="正在读取知识库现状…", font=font_small,
                                bg=BG, fg=MUTED, anchor="w")
        self.summary.grid(row=1, column=0, sticky="w", pady=(2, 14))

        # 导出设置
        card, body = _card(f, "导出设置", (family, 11, "bold"))
        card.grid(row=2, column=0, sticky="ew")
        body.columnconfigure(1, weight=1)

        tk.Label(body, text="导出到", font=font_main, bg=CARD, fg=MUTED).grid(
            row=0, column=0, sticky="w", pady=(0, 12))
        self.dest = RoundedEntry(body, font=font_main, path=True, path_font=font_small,
                                 panel_bg=CARD)
        self.dest.grid(row=0, column=1, sticky="ew", padx=(14, 10), pady=(0, 12))
        CapsuleButton(body, text="浏览…", command=self.pick, width=100, height=36,
                      font=font_small).grid(row=0, column=2, pady=(0, 12))
        self.export_btn = CapsuleButton(body, text="导出文件夹", command=self.start_export,
                                        width=100, height=36, font=font_small)
        self.export_btn.grid(row=1, column=2, pady=(0, 2))
        self.export_hint = "按所选日期范围把本地整理结果写出成新文件夹，不采集、不联网，秒级完成"
        Tooltip(self.export_btn, lambda: self.export_hint, font=font_small)

        tk.Label(body, text="作品发布日期", font=font_main, bg=CARD, fg=MUTED).grid(
            row=1, column=0, sticky="w")
        rng = tk.Frame(body, bg=CARD)
        rng.grid(row=1, column=1, sticky="ew", padx=(14, 10))
        rng.columnconfigure(0, weight=1)
        rng.columnconfigure(2, weight=1)
        self.frm = RoundedEntry(rng, font=font_main, width=10, pxwidth=170,
                                placeholder="不限", panel_bg=CARD)
        self.to = RoundedEntry(rng, font=font_main, width=10, pxwidth=170,
                               placeholder="不限", panel_bg=CARD)
        self.frm.grid(row=0, column=0, sticky="ew")
        self.to.grid(row=0, column=2, sticky="ew")
        tk.Label(rng, text="—", font=font_main, bg=CARD, fg=MUTED).grid(
            row=0, column=1, padx=10)
        self._cal_from = DatePicker(self.frm, font=font_small, embedded=True,
                                    on_pick=self._schedule_range_check)
        self._cal_to = DatePicker(self.to, font=font_small, embedded=True,
                                  on_pick=self._schedule_range_check)
        self.frm.bind("<KeyRelease>", lambda _e: self._schedule_range_check())
        self.to.bind("<KeyRelease>", lambda _e: self._schedule_range_check())

        self.range_hint = tk.Label(body, text="留空表示全部；只影响导出的笔记，不影响采集",
                                   font=font_small, bg=CARD, fg=MUTED, anchor="w")
        self.range_hint.grid(row=2, column=1, sticky="w",
                             padx=(14, 10), pady=(6, 0))

        self.first_hint = tk.Label(
            f, text="首次使用：先做一次「全仓同步」（必做的全收藏扫描，每条约 1 秒）\n"
                    "完成后「导出文件夹」才可用",
            font=font_small, bg=BG, fg=WARN, anchor="w", justify="left")
        self.first_hint.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self.first_hint.grid_remove()

        self.prog = ProgressBar(f, height=6)
        self.prog.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        self.prog.grid_remove()

        sf = tk.Frame(f, bg=BG)
        sf.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        sf.columnconfigure(0, weight=1)
        self.state = tk.Label(sf, text="", font=font_small, fg=MUTED, bg=BG,
                              anchor="w", wraplength=360, justify="left", takefocus=1)
        self.state.grid(row=0, column=0, sticky="w")
        self.info = tk.Label(sf, text="ⓘ", font=font_small, fg=WARN, bg=BG,
                             cursor="question_arrow", takefocus=1)
        self.info.grid(row=0, column=1, padx=(6, 0))
        self.info.grid_remove()
        self.report_btn = CapsuleButton(sf, text="入库报告", command=self.open_report,
                                        width=88, height=32, font=font_small)
        self.report_btn.grid(row=0, column=2, padx=(6, 0))
        self.report_btn.grid_remove()
        self.retry_btn = CapsuleButton(sf, text="续跑", command=self.start_retry,
                                       width=64, height=32, font=font_small)
        self.retry_btn.grid(row=0, column=3, padx=(6, 0))
        self.retry_btn.grid_remove()
        self.open_btn = CapsuleButton(sf, text="打开文件夹", command=self.open_result,
                                      width=96, height=32, font=font_small)
        self.open_btn.grid(row=0, column=4, padx=(6, 0))
        self.open_btn.grid_remove()
        Tooltip(self.state, lambda: self.full_state, font=font_small)
        Tooltip(self.info, lambda: self.env_message, font=font_small)
        for w, getter in ((self.state, lambda: self.full_state),
                          (self.info, lambda: self.env_message)):
            w.bind("<Button-1>", lambda _e, g=getter: self.show_full(g()))
            w.bind("<Return>", lambda _e, g=getter: self.show_full(g()))
            w.bind("<space>", lambda _e, g=getter: self.show_full(g()))

        self.panel = self._build_panel(f)
        self.panel.grid(row=6, column=0, sticky="nsew", pady=(12, 0))
        self.panel.grid_remove()

        prefs = _load_prefs()
        cfg = config.load()
        self.dest.insert(0, cfg.get("dest") or prefs.get("dest") or default_dest())
        self.frm.insert(0, cfg.get("frm") or "")
        self.to.insert(0, cfg.get("to") or "")

        root.bind("<Return>", self._on_root_return)
        root.bind("<Escape>", lambda _e: self.close())
        root.bind("<Configure>", self._on_configure)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Destroy>",
                  lambda e: self._range_call.destroy()
                  if getattr(e, "widget", None) is root else None, add="+")
        self._after_id = root.after(60, self.poll)
        self.refresh_env()
        self.root.after(120, lambda: self._restore_last(prefs))
        self.root.after_idle(self.dest.reveal_end)
        self.root.after(500, self._schedule_range_check)

    # ---------------------------------------------------------------- 进度表
    def _build_panel(self, parent):
        outer = GlassCard(parent, parent_bg=BG, fill=CARD, radius=14, padx=20, pady=16)
        p = outer.body
        p.columnconfigure(0, weight=1)
        p.rowconfigure(3, weight=1)

        hdr = tk.Frame(p, bg=CARD)
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew")
        hdr.columnconfigure(6, weight=1)
        self.badges = {}
        for i, (key, label) in enumerate(PHASES):
            b = PhaseBadge(hdr, text=label, font=self.font_small, width=66, height=24, bg=CARD)
            b.grid(row=0, column=i, padx=(0, 6))
            self.badges[key] = b

        # QuotaView V3 三栏 KPI 玻璃指标卡（替代老旧 Consolas 文本方框表格）
        kpi_row = tk.Frame(p, bg=CARD)
        kpi_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 12))
        for j in range(len(GROUPS)):
            kpi_row.columnconfigure(j, weight=1, uniform="kpi")
        self.cell = {}
        tile_fill = "#1A1A1A"
        for j, (g, name) in enumerate(GROUPS):
            pad_r = (0, 10) if j < len(GROUPS) - 1 else (0, 0)
            tile = GlassCard(
                kpi_row, parent_bg=CARD, fill=tile_fill, radius=12,
                padx=14, pady=10, top_rim=0.14, bot_rim=0.05, side_rim=0.02,
            )
            tile.grid(row=0, column=j, sticky="ew", padx=pad_r)
            tb = tile.body
            tk.Label(tb, text=name, font=self.font_small, fg=MUTED, bg=tile_fill,
                     anchor="w").pack(fill="x")
            total_lbl = tk.Label(tb, text="0", font=num_font(17, bold=True), fg=TEXT,
                                 bg=tile_fill, anchor="w")
            total_lbl.pack(fill="x", pady=(2, 4))
            self.cell[(g, "total")] = total_lbl

            sub = tk.Frame(tb, bg=tile_fill)
            sub.pack(fill="x")
            tk.Label(sub, text="已写出 ", font=self.font_small, fg=MUTED,
                     bg=tile_fill).pack(side="left")
            ok_lbl = tk.Label(sub, text="0", font=num_font(9, bold=True), fg=CYAN,
                              bg=tile_fill)
            ok_lbl.pack(side="left")
            tk.Label(sub, text="  ·  待加工 ", font=self.font_small, fg=MUTED,
                     bg=tile_fill).pack(side="left")
            gap_lbl = tk.Label(sub, text="0", font=num_font(9, bold=True), fg=MUTED,
                               bg=tile_fill)
            gap_lbl.pack(side="left")
            self.cell[(g, "ok")] = ok_lbl
            self.cell[(g, "gap")] = gap_lbl

        gap_row = tk.Frame(p, bg=CARD)
        gap_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(2, 6))
        gap_row.columnconfigure(0, weight=1)
        self.gap_title = tk.Label(gap_row, text="待加工 0", font=self.font_small,
                                  fg=MUTED, bg=CARD, anchor="w", justify="left",
                                  wraplength=560)
        self.gap_title.grid(row=0, column=0, sticky="w")
        self.patch_btn = CapsuleButton(gap_row, text="补加工", command=self.open_gaps,
                                       width=76, height=28, font=self.font_small, bg=CARD)
        self.patch_btn.grid(row=0, column=1, sticky="e")
        self.patch_btn.grid_remove()
        self.tree = ttk.Treeview(p, columns=("name", "reason"), show="headings", height=4)
        self.tree.heading("name", text="条目", anchor="w")
        self.tree.heading("reason", text="缺什么", anchor="w")
        self.tree.column("name", width=480, minwidth=240, anchor="w", stretch=True)
        self.tree.column("reason", width=180, minwidth=150, anchor="w", stretch=False)
        self.tree.tag_configure("even", background=CARD)
        self.tree.tag_configure("odd", background=ROW_ALT)
        self._tree_font = tkfont.Font(root=self.root, font=self.font_small)
        self._reclip_job = None
        self.tree_sb = GlassScrollbar(p, orient="vertical", command=self.tree.yview, bg=CARD, width=10)
        self.tree.configure(yscrollcommand=self.tree_sb.set)
        self.tree.grid(row=3, column=0, sticky="nsew")
        self.tree_sb.grid(row=3, column=1, sticky="ns")
        self.tree.grid_remove()
        self.tree_sb.grid_remove()
        self.gap_empty = tk.Label(
            p, text="全部条目已就绪，无待加工项",
            font=self.font_small, fg=CYAN, bg=CARD, anchor="w")
        self.gap_empty.grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 4))
        self._gap_full = {}
        self.tree.bind("<ButtonRelease-1>", self._open_gap)
        self.tree.bind("<Return>", self._open_gap)
        self.tree.bind("<Double-1>", self._open_gap)

        self.hint = GlassCard(
            p, parent_bg=CARD, fill=ERR_BG, radius=10, padx=14, pady=10,
            top_rim=0.24, bot_rim=0.08, side_rim=0.04, rim_hex=ERR,
        )
        self.hint.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.hint_label = tk.Label(self.hint.body, text="", font=self.font_small,
                                   fg=TEXT, bg=ERR_BG, justify="left", anchor="w",
                                   wraplength=620)
        self.hint_label.pack(fill="x")
        self.hint.grid_remove()
        return outer

    def resize(self):
        h = BASE_H
        if self.busy or self.prog.winfo_manager():
            h += 20
        if self.first_hint.winfo_manager():
            h += 40          # 两行提示 + 上边距；24 会把底部状态行裁掉
        if self.panel_visible:
            has_list = bool(self.gaps)
            h += PANEL_H if has_list else PANEL_COMPACT_H
            if self.hint_visible:
                h += HINT_H
        else:
            has_list = False
        prev_list = getattr(self, "_panel_has_list", None)
        self._panel_has_list = has_list
        self.root.minsize(W, h)
        self.root.update_idletasks()
        w = max(W, int(self.root.winfo_width() or W))
        cur_h = int(self.root.winfo_height() or 0)
        if cur_h < h or not self.panel_visible or (prev_list is True and not has_list):
            self.root.geometry(f"{w}x{h}")

    def _on_configure(self, event):
        if event.widget is not self.root:
            return
        state_w = max(180, int(event.width) - 380)
        hint_w = max(220, int(event.width) - 100)
        if int(self.state.cget("wraplength") or 0) != state_w:
            self.state.configure(wraplength=state_w)
        if int(self.hint_label.cget("wraplength") or 0) != hint_w:
            self.hint_label.configure(wraplength=hint_w)
        if int(self.gap_title.cget("wraplength") or 0) != hint_w:
            self.gap_title.configure(wraplength=hint_w)
        if self.panel_visible and self.gaps:
            try:
                if getattr(self, "_reclip_job", None):
                    self.root.after_cancel(self._reclip_job)
            except (tk.TclError, ValueError):
                pass
            try:
                self._reclip_job = self.root.after(80, self.refresh_table)
            except tk.TclError:
                pass

    def show_panel(self):
        self.panel_visible = True
        self.panel.grid()
        self.resize()

    def hide_panel(self):
        self.panel_visible = False
        self.panel.grid_remove()
        self.resize()

    def set_phase(self, name, skip_before=False):
        order = [k for k, _ in PHASES]
        idx = order.index(name) if name in order else -1
        for i, (k, _) in enumerate(PHASES):
            if skip_before and idx >= 0 and i < idx:
                mode = "pending"
            elif name == "done" or (idx >= 0 and i < idx):
                mode = "done"
            elif i == idx:
                mode = "now"
            else:
                mode = "pending"
            self.badges[k].set_mode(mode)

    def _clip_px(self, text, max_px):
        s = str(text or "")
        if not s or max_px <= 20:
            return s
        try:
            if self._tree_font.measure(s) <= max_px:
                return s
            lo, hi = 1, len(s)
            best = ""
            while lo <= hi:
                mid = (lo + hi) // 2
                cand = s[:mid].rstrip() + "…"
                if self._tree_font.measure(cand) <= max_px:
                    best = cand
                    lo = mid + 1
                else:
                    hi = mid - 1
            return best or "…"
        except tk.TclError:
            return s

    def refresh_table(self):
        for (g, key), lbl in self.cell.items():
            val = int(self.stats[g][key])
            if key == "gap":
                lbl.configure(text=f"{val:,}", fg=ERR if val > 0 else MUTED)
            else:
                lbl.configure(text=f"{val:,}")
        n = len(self.gaps)
        self.gap_title.configure(text=gap_heading(n), fg=ERR if n else MUTED)
        self.tree.delete(*self.tree.get_children())
        self._gap_full = {}
        if n:
            self.gap_empty.grid_remove()
            self.patch_btn.grid()
            self.tree.grid()
            self.tree_sb.grid()
            try:
                col_w = int(self.tree.column("name", "width") or 480)
                tw = int(self.tree.winfo_width() or 0)
                if tw > 220:
                    reason_w = int(self.tree.column("reason", "width") or 180)
                    col_w = max(200, tw - reason_w - 28)
            except (tk.TclError, TypeError, ValueError):
                col_w = 480
            max_px = max(140, col_w - 16)
            for idx, (title, reason, full) in enumerate(format_gap_rows(self.gaps)):
                shown_title = self._clip_px(title or "（无标题）", max_px)
                shown_reason = strip_gap_prefix(reason)
                iid = self.tree.insert(
                    "", "end", values=(shown_title, shown_reason),
                    tags=("odd" if idx % 2 else "even",))
                self._gap_full[iid] = full
        else:
            self.patch_btn.grid_remove()
            self.tree.grid_remove()
            self.tree_sb.grid_remove()
            self.gap_empty.configure(
                text="整理进行中，完成后更新待加工清单" if self.busy else "全部条目已就绪，无待加工项",
                fg=MUTED if self.busy else CYAN,
            )
            self.gap_empty.grid()
        self.dirty = False
        if self.panel_visible:
            self.resize()

    def open_gaps(self):
        """把待加工条目整理成可复制的清单与 AI 补齐指令。"""
        if not self.gaps:
            return
        win = tk.Toplevel(self.root)
        win.title(f"待加工 · {len(self.gaps)} 条")
        win.configure(bg=BG)
        win.minsize(640, 420)
        apply_icon(win)
        apply_theme(win)
        project = config.load().get("project_dir", "")
        tr_ids = [str(it.get("作品ID") or "").strip() for it in self.gaps
                  if str(it.get("作品ID") or "").strip() and "语音转写" in str(it.get("原因") or "")]
        has_tr = bool(tr_ids and detect.find_transcribe_script(project))
        win_w = 840 if has_tr else 760
        center(win, win_w, 560)
        tr_cancel = threading.Event()
        tr_q = queue.Queue()
        tr_busy = {"on": False}
        tr_job = {"id": None}

        def _cleanup_tr(_e=None):
            if _e is not None and getattr(_e, "widget", None) is not win:
                return
            tr_cancel.set()
            if tr_job["id"]:
                try:
                    win.after_cancel(tr_job["id"])
                except (tk.TclError, ValueError):
                    pass
                tr_job["id"] = None

        def _close_win():
            _cleanup_tr()
            win.destroy()

        win.bind("<Escape>", lambda _e: _close_win())
        win.protocol("WM_DELETE_WINDOW", _close_win)
        win.bind("<Destroy>", _cleanup_tr, add="+")
        f = tk.Frame(win, bg=BG, padx=18, pady=14)
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(2, weight=1)
        tk.Label(f, text=f"待加工 {len(self.gaps)} 条", font=(self.family, 13, "bold"),
                 bg=BG, fg=TEXT, anchor="w").grid(row=0, column=0, sticky="ew")
        tk.Label(f, text="这些条目缺 AI 判定 / 转写 / 介绍 / 概念；补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次，"
                        "不必重新采集。", font=self.font_small, bg=BG, fg=MUTED,
                 anchor="w", justify="left").grid(row=1, column=0, sticky="ew", pady=(2, 10))
        box_card = GlassCard(f, parent_bg=BG, fill=PANEL, radius=12, padx=12, pady=10)
        box_card.grid(row=2, column=0, sticky="nsew")
        box_wrap = box_card.body
        box_wrap.columnconfigure(0, weight=1)
        box_wrap.rowconfigure(0, weight=1)
        box = tk.Text(box_wrap, font=self.font_small, bg=PANEL, fg=TEXT,
                      insertbackground=TEXT, selectbackground=TRACK,
                      selectforeground=TEXT, relief="flat", borderwidth=0, highlightthickness=0,
                      wrap="word", padx=4, pady=2, height=10)
        sb = GlassScrollbar(box_wrap, orient="vertical", command=box.yview, bg=PANEL, width=10)
        box.configure(yscrollcommand=sb.set)
        box.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        lines = []
        for i, it in enumerate(self.gaps, 1):
            title = (it.get("标题") or "").strip() or "（无标题）"
            reason = strip_gap_prefix(it.get("原因", ""))
            lines.append(f"{i}. [{it.get('序号','')}] {title}")
            lines.append(f"   缺：{reason}")
            if it.get("作品链接"):
                lines.append(f"   作品：{it['作品链接']}")
        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")
        row = tk.Frame(f, bg=BG)
        row.grid(row=3, column=0, sticky="ew", pady=(10, 2))
        row.columnconfigure(0, weight=1)
        dlg_state = tk.Label(row, text="", font=self.font_small, fg=CYAN, bg=BG, anchor="w")
        dlg_state.grid(row=0, column=0, sticky="w", padx=(0, 8))

        def copy_ai():
            cur_project = config.load().get("project_dir", "")
            prompt = build_ai_patch_prompt(self.gaps, cur_project)
            try:
                win.clipboard_clear()
                win.clipboard_append(prompt)
                dlg_state.configure(text="已复制 AI 补齐指令", fg=CYAN)
                self.set_state("AI 补齐指令已复制", CYAN)
            except tk.TclError:
                pass

        def copy():
            try:
                win.clipboard_clear()
                win.clipboard_append("\n".join(lines))
                dlg_state.configure(text="已复制待加工清单", fg=CYAN)
                self.set_state("待加工清单已复制", CYAN)
            except tk.TclError:
                pass

        def open_work():
            cur_project = config.load().get("project_dir", "")
            p = os.path.join(cur_project, "work") if cur_project else ""
            if p and os.path.isdir(p):
                os.startfile(p)

        tr_btn = None

        def _poll_tr():
            tr_job["id"] = None
            try:
                while True:
                    kind, payload = tr_q.get_nowait()
                    if kind == "line":
                        s = (payload or "").strip()
                        if s:
                            dlg_state.configure(
                                text=(s if len(s) <= 44 else s[:41] + "…"), fg=MUTED)
                    elif kind == "done":
                        tr_busy["on"] = False
                        if tr_btn is not None:
                            tr_btn.configure(state="normal", text="转写缺失视频")
                        if payload.get("ok"):
                            dlg_state.configure(text="转写完成，正在刷新数据…", fg=CYAN)
                            self.set_state("缺失视频转写完成，正在刷新数据…", CYAN)
                            self.refresh_data()
                        else:
                            err = payload.get("error") or "转写未完成"
                            dlg_state.configure(text=err[:60], fg=ERR)
                            self.set_state(err, ERR)
            except queue.Empty:
                pass
            except tk.TclError:
                return
            if tr_busy["on"]:
                try:
                    if win.winfo_exists():
                        tr_job["id"] = win.after(120, _poll_tr)
                except tk.TclError:
                    pass

        def run_transcribe():
            if tr_busy["on"]:
                return
            if self.busy:
                dlg_state.configure(text="主界面正在执行同步，请稍后再转写", fg=WARN)
                return
            tr_busy["on"] = True
            tr_cancel.clear()
            if tr_btn is not None:
                tr_btn.configure(state="disabled", text="转写中…")
            dlg_state.configure(text=f"正在转写 {len(tr_ids)} 条缺失视频…", fg=MUTED)

            def work():
                res = engine.safe_call(
                    engine.transcribe_missing, tr_ids,
                    on_line=lambda ln: tr_q.put(("line", ln)),
                    cancel=tr_cancel,
                    project_dir=project)
                tr_q.put(("done", res))

            threading.Thread(target=work, daemon=True).start()
            tr_job["id"] = win.after(120, _poll_tr)

        col = 1
        CapsuleButton(row, text="复制 AI 指令", command=copy_ai, primary=True, width=116,
                      height=32, font=self.font_small).grid(row=0, column=col, padx=(0, 8))
        col += 1
        if has_tr:
            tr_btn = CapsuleButton(row, text="转写缺失视频", command=run_transcribe,
                                   width=116, height=32, font=self.font_small)
            tr_btn.grid(row=0, column=col, padx=(0, 8))
            col += 1
        CapsuleButton(row, text="复制清单", command=copy, width=92, height=32,
                      font=self.font_small).grid(row=0, column=col, padx=(0, 8))
        col += 1
        CapsuleButton(row, text="打开 work", command=open_work, width=96, height=32,
                      font=self.font_small).grid(row=0, column=col, padx=(0, 8))
        col += 1
        CapsuleButton(row, text="关闭", command=_close_win, width=72, height=32,
                      font=self.font_small).grid(row=0, column=col)

    def _open_gap(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return "break"
        text = (self._gap_full or {}).get(sel[0], "")
        return self.show_full(text)

    def handle_event(self, e):
        typ = e.get("type")
        if typ == "phase":
            self.set_phase(e.get("name", ""))
        elif typ == "plan":
            total = int(e.get("total") or 0)
            if total:
                self.prog.set_progress(0, total)
        elif typ == "item":
            it = e.get("item") or {}
            g = it.get("group") if it.get("group") in ("video", "album") else "video"
            self.stats[g]["total"] += 1
            self.stats[g]["ok" if it.get("ok") else "gap"] += 1
            if it.get("ai"):
                self.stats["ai"]["total"] += 1
                self.stats["ai"]["ok" if it.get("ok") else "gap"] += 1
            if self.prog._mode == "determinate":
                self.prog.set_progress(self.prog._value + 1, self.prog._maximum)
            self.dirty = True
        elif typ == "gap":
            self.gaps.append(e.get("gap") or {})
            self.dirty = True
        elif typ == "stage":
            name, state = e.get("name"), e.get("state")
            if name in self.badges:
                if state == "failed":
                    self.badges[name].set_mode("failed")
                elif state == "skip":
                    self.badges[name].set_mode("done")

    # ---------------------------------------------------------------- 环境
    def env_check(self, seq=0, preserve_state=False):
        self.q.put(("env", (engine.safe_call(engine.status), seq, preserve_state)))

    def refresh_env(self, preserve_state=False):
        self._env_seq += 1
        threading.Thread(
            target=self.env_check, args=(self._env_seq, preserve_state), daemon=True,
        ).start()

    def _on_root_return(self, event):
        if event.widget is self.btn:
            self.primary_action()
        elif event.widget is self.refresh_btn:
            self.refresh_data()
        elif event.widget is self.export_btn:
            self.start_export()
        return None

    def primary_action(self):
        if self.busy:
            self.stop()
            return
        if self.env_ready:
            self.start()
        else:
            self.open_setup_env()

    def _sync_primary(self):
        if self.busy:
            self.btn.configure(text="停止", command=self.stop, state="normal")
            self.refresh_btn.configure(state="disabled")
            self.export_btn.configure(state="disabled")
        elif self.env_ready:
            self.btn.configure(text="⚠️ 全仓同步", command=self.start, state="normal")
            self.refresh_btn.configure(state="disabled" if self._refreshing else "normal")
            self.export_btn.configure(state="normal" if (self.rows_ok and not self._refreshing) else "disabled")
            if not self.rows_ok:
                self.export_hint = "还没有整理结果：先点右上角「⚠️ 全仓同步」跑一次"
            else:
                stamp = self.rows_mtime
                self.export_hint = (f"按所选日期范围把本地整理结果写出成新文件夹（截至 {stamp}），不采集、不联网，秒级完成"
                                    if stamp else "按所选日期范围把本地整理结果写出成新文件夹，不采集、不联网")
        else:
            self.btn.configure(text="初始化本机环境", command=self.open_setup_env,
                               state="normal")
            self.refresh_btn.configure(state="disabled" if self._refreshing else "normal")
            self.export_btn.configure(state="disabled")

    def refresh_data(self):
        """只读重读本机项目与知识库最新数据，刷新计数与待加工清单，不采集、不建文件夹。"""
        if self.busy or self._refreshing:
            return
        ok, frm, to, err = self._range_values()
        if not ok:
            self.set_state(err, ERR)
            return
        self._refreshing = True
        self._restored_stale = False
        self._last_preflight = None
        self._sync_primary()
        self.set_state("正在读取本机最新数据…", MUTED)

        def work():
            st = engine.safe_call(engine.status)
            pre = engine.safe_call(engine.preflight, frm, to) if st.get("rows_ok") else None
            self.q.put(("data_refreshed", (st, pre, frm, to)))

        threading.Thread(target=work, daemon=True).start()

    def _apply_data_refresh(self, payload):
        st, pre, frm, to = payload
        self._refreshing = False
        self.apply_env(st, preserve_state=True)
        if pre and pre.get("ok"):
            self._on_preflight(pre, (frm, to))
            self.stats = pre.get("stats") or _blank_stats()
            self.gaps = pre.get("gaps") or []
            if not self.panel_visible:
                for k, badge in self.badges.items():
                    badge.set_mode("done" if k == "check" else "pending")
                self.show_panel()
            else:
                self.refresh_table()
            self.dirty = True
            total = int(pre.get("in_range") or 0)
            gaps_n = len(self.gaps)
            self.set_state(f"已刷新本地数据 · {total:,} 条 · 待加工 {gaps_n:,}", CYAN)
            self._show_hint(
                f"待加工 {gaps_n:,} 条：点右侧「补加工」复制清单或 AI 指令，"
                "补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次。"
                if gaps_n else ""
            )
        elif not st.get("rows_ok"):
            self.set_state("已刷新：还没有整理结果，请先点「⚠️ 全仓同步」", WARN)
            self._schedule_range_check()
        elif pre:
            self.set_state(pre.get("error") or "刷新失败", ERR)
        self._sync_primary()
        self.resize()

    def apply_env(self, payload, preserve_state=False):
        self.env_ready = bool(payload.get("ready"))
        self.rows_ok = bool(payload.get("rows_ok"))
        self.rows_mtime = payload.get("rows_mtime") or ""
        self.rows_mtime_ts = float(payload.get("rows_mtime_ts") or 0.0)
        missing = payload.get("missing") or []
        acct = (payload.get("account") or {}).get("nickname") or ""
        stats = payload.get("kb_stats") or {}
        if stats:
            self.summary.configure(
                text=f"知识库：{stats.get('total', 0):,} 收藏 · "
                     f"{stats.get('ai', 0):,} AI 笔记 · {stats.get('concepts', 0):,} 概念 · "
                     f"{stats.get('pairs', 0):,} 共现")
        else:
            self.summary.configure(text="尚未建立知识库；首次使用先做一次「全仓同步」")
        if self.env_ready:
            self.show_env("")
            if not self.busy and not preserve_state:
                self.set_state(f"已就绪 · {acct}" if acct else "已就绪", CYAN)
        else:
            self.show_env(payload.get("message") or "环境未就绪")
            if not self.busy:
                self.set_state(("缺少 " + "、".join(missing)) if missing
                               else (payload.get("message") or "环境未就绪"), ERR)
        if self.env_ready and not self.rows_ok:
            self.first_hint.grid()
        else:
            self.first_hint.grid_remove()
        self.resize()
        if not self.busy:
            self._sync_primary()

    def open_setup_env(self):
        setup_env.open(self.root, on_done=self.refresh_env)

    def open_settings(self):
        settings_ui.open(self.root, on_done=self.refresh_env)

    def pick(self):
        d = filedialog.askdirectory(title="选择导出目录")
        if d:
            self.dest.delete(0, "end")
            self.dest.insert(0, os.path.normpath(d))
            self.dest.reveal_end()

    def set_state(self, text, color=MUTED):
        self.full_state = text
        self.state.configure(text=text if len(text) <= 56 else text[:53] + "…", fg=color)

    def show_env(self, message):
        self.env_message = message
        if message:
            self.info.grid()
        else:
            self.info.grid_remove()

    def show_full(self, text):
        text = (text or "").strip()
        if not text:
            return "break"
        try:
            messagebox.showinfo("详情", text, parent=self.root)
        except tk.TclError:
            pass
        return "break"

    def open_result(self):
        if self.last_batch and os.path.isdir(self.last_batch):
            try:
                os.startfile(self.last_batch)
            except OSError as e:
                self.set_state(f"无法打开目录：{e}", ERR)

    def open_report(self):
        if not self.report and self.last_batch:
            import kbreport
            self.report = kbreport.load(self.last_batch)
        if not self.report:
            return
        import report_ui
        report_ui.open(self.root, self.report, config.load().get("kb_dir", ""))

    def close(self):
        self._range_call.destroy()
        try:
            if getattr(self, "_reclip_job", None):
                self.root.after_cancel(self._reclip_job)
                self._reclip_job = None
        except (tk.TclError, ValueError):
            pass
        if self.busy:
            if not messagebox.askyesno(APP_NAME, "整理还在进行，关闭会中止本轮且不生成交付。确定停止并退出？",
                                       parent=self.root):
                return
            self.cancel.set()
            self.busy = False
            self.set_state("正在停止…", WARN)
            self.root.after(400, self.root.destroy)
            return
        try:
            for aid in self.root.tk.call("after", "info"):
                self.root.after_cancel(aid)
        except (tk.TclError, TypeError):
            pass
        self.root.destroy()

    # ---------------------------------------------------------------- 范围
    def _range_values(self):
        frm, to = self.frm.get().strip(), self.to.get().strip()
        ok, frm, to, err = engine.parse_range(frm, to)
        return ok, frm, to, err

    def _schedule_range_check(self):
        try:
            if getattr(self, "_range_job", None):
                self.root.after_cancel(self._range_job)
        except (tk.TclError, ValueError):
            pass
        try:
            self._range_job = self.root.after(350, self._update_range_hint)
        except tk.TclError:
            pass

    def _update_range_hint(self):
        ok, frm, to, _err = self._range_values()
        if not ok:
            self.range_hint.configure(text="日期格式 YYYY-MM-DD；留空表示全部", fg=WARN)
            return
        # 只发请求，不在这里等结果；过期结果由 DeferredCall 丢弃。
        self._range_call.run(frm, to)

    def _on_preflight(self, pre, args=()):
        """后台预检结果的唯一落地点：仍在主线程更新文字。"""
        if not isinstance(pre, dict):
            return
        if pre.get("ok"):
            self._last_preflight = {"key": tuple(args[:2]), "at": time.time(),
                                    "data": pre}
        if not pre.get("ok"):
            self.range_hint.configure(
                text="留空表示全部；只影响导出的笔记，不影响采集", fg=MUTED)
            return
        n = int(pre.get("in_range") or 0)
        if n:
            by_type = pre.get("by_type") or {}
            self.range_hint.configure(
                text=f"范围内 {n:,} 条（视频 {by_type.get('视频', 0):,} · "
                     f"图集 {by_type.get('图集', 0):,}）；采集仍为全量", fg=CYAN)
        else:
            self.range_hint.configure(
                text="范围内 0 条：换一个日期，或留空导出全部", fg=WARN)
        if getattr(self, "_restored_stale", False) and not self.busy:
            self._restored_stale = False
            self._panel_source = "live"
            self.stats = pre.get("stats") or _blank_stats()
            self.gaps = pre.get("gaps") or []
            for k, badge in self.badges.items():
                badge.set_mode("done" if k == "check" else "pending")
            self.refresh_table()
            gaps_n = len(self.gaps)
            self.set_state(
                f"当前知识库 · {n:,} 条 · 待加工 {gaps_n:,}（上次导出已旧）",
                CYAN,
            )
            self._show_hint(
                f"待加工 {gaps_n:,} 条：点右侧「补加工」复制清单或 AI 指令，"
                "补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次。"
                if gaps_n else ""
            )

    def _preflight_cached(self, frm, to):
        """点动作按钮时复用刚算过的范围预检，避免再全量解析一次（F-3）。"""
        c = getattr(self, "_last_preflight", None)
        if c and c.get("key") == (frm, to) and time.time() - c.get("at", 0) < 30:
            return c["data"]
        return engine.safe_call(engine.preflight, frm, to)

    def _confirm_empty_range(self, n):
        return messagebox.askyesno(
            "范围内没有条目",
            f"所选作品发布日期范围内 0 条。\n\n"
            f"「⚠️ 全仓同步」仍会先扫描全部收藏（每条约 1 秒）、重建知识库，"
            f"最后写出一份没有明细的《导出报告》。\n"
            f"仍要继续吗？",
            parent=self.root)

    # ---------------------------------------------------------------- 执行
    def start(self):
        if self.busy:
            return
        if not self.env_ready:
            self.open_setup_env()
            return
        dest = self.dest.get().strip()
        ok, frm, to, err = self._range_values()
        if not dest:
            self.set_state("请先选导出目录", ERR)
            return
        if not ok:
            self.set_state(err, ERR)
            return
        pre = self._preflight_cached(frm, to)
        if pre.get("ok") and int(pre.get("in_range") or 0) == 0:
            if not self._confirm_empty_range(0):
                return

        self.busy = True
        self.cancel.clear()
        self._restored_stale = False
        self.last_batch = ""
        self._last_preflight = None
        self.last_state = {}
        self.report = {}
        self.stats = _blank_stats()
        self.gaps = []
        self.dirty = True
        self.set_phase("check")
        self.report_btn.grid_remove()
        self.open_btn.grid_remove()
        self._show_hint("")
        self.show_panel()
        self.prog.grid()
        self.prog.start()
        self._sync_primary()
        self.set_state("校验账号与项目…")
        _save_prefs(dest=dest, frm=frm, to=to)

        def work():
            r = engine.safe_call(
                engine.sync, dest, frm, to,
                on_event=lambda e: self.q.put(("event", e)),
                on_progress=lambda m: self.q.put(("progress", m)),
                cancel=self.cancel)
            self.q.put(("done", r))

        threading.Thread(target=work, daemon=True).start()

    def start_export(self):
        if self.busy:
            return
        if not self.env_ready:
            self.open_setup_env()
            return
        dest = self.dest.get().strip()
        ok, frm, to, err = self._range_values()
        if not dest:
            self.set_state("请先选导出目录", ERR)
            return
        if not ok:
            self.set_state(err, ERR)
            return
        pre = self._preflight_cached(frm, to)
        if pre.get("ok") and int(pre.get("in_range") or 0) == 0:
            messagebox.showinfo(
                "范围内没有条目",
                "所选作品发布日期范围内 0 条，未生成批次。\n换一个日期，或留空导出全部。",
                parent=self.root)
            return

        self.busy = True
        self.cancel.clear()
        self._restored_stale = False
        self.last_batch = ""
        self._last_preflight = None
        self.last_state = {}
        self.report = {}
        self.stats = _blank_stats()
        self.gaps = []
        self.dirty = True
        self.set_phase("export", skip_before=True)
        self.report_btn.grid_remove()
        self.open_btn.grid_remove()
        self._show_hint("")
        self.show_panel()
        self.prog.grid()
        self.prog.start()
        self._sync_primary()
        self.set_state("用现有数据写批次…")
        _save_prefs(dest=dest, frm=frm, to=to)

        def work():
            r = engine.safe_call(
                engine.export_only, dest, frm, to,
                on_event=lambda e: self.q.put(("event", e)),
                on_progress=lambda m: self.q.put(("progress", m)))
            self.q.put(("export_done", r))

        threading.Thread(target=work, daemon=True).start()

    def stop(self):
        if not self.busy:
            return
        if not messagebox.askyesno(APP_NAME, "停止本轮？已采集的原始数据会保留，但不会生成交付。",
                                   parent=self.root):
            return
        self.cancel.set()
        self.set_state("正在停止…", WARN)
        self.btn.configure(state="disabled", text="停止中…")
        self.export_btn.configure(state="disabled")

    def start_retry(self):
        if self.busy or not self.last_batch:
            return
        self.busy = True
        self.cancel.clear()
        self.stats = _blank_stats()
        self.gaps = []
        self.dirty = True
        self.retry_btn.configure(state="disabled", text="续跑中…")
        self.prog.grid()
        self.prog.start()
        self.show_panel()
        self.set_phase("rebuild")
        self.set_state("重跑重建与导出（不重新采集）…")
        self._sync_primary()
        batch = self.last_batch

        def work():
            r = engine.safe_call(
                engine.retry, batch,
                on_event=lambda e: self.q.put(("event", e)),
                on_progress=lambda m: self.q.put(("progress", m)),
                cancel=self.cancel)
            self.q.put(("retry_done", r))

        threading.Thread(target=work, daemon=True).start()

    def _finish(self, payload, mode="sync"):
        self.busy = False
        self.prog.stop()
        self.prog.grid_remove()
        self._sync_primary()
        self.retry_btn.configure(state="normal", text="续跑")
        if payload.get("ok") and payload.get("unchanged"):
            if self.last_batch and os.path.isdir(self.last_batch):
                self.open_btn.grid()
            if payload.get("stats"):
                self.stats = payload["stats"]
            if payload.get("gaps") is not None:
                self.gaps = payload["gaps"]
            self.set_phase("done")
            self.dirty = True
            self.show_env("")
            collect_total = int(payload.get("collect_total") or 0)
            gaps_n = int(payload.get("gap_count") or 0)
            self.set_state(
                f"无变动 · 收藏 {collect_total:,} 条（0 新增 / 0 取消），未生成重复批次",
                CYAN,
            )
            self._show_hint(
                f"待加工 {gaps_n:,} 条：点右侧「补加工」复制清单或 AI 指令，"
                "补齐后点「刷新数据」核对状态。" if gaps_n else ""
            )
        elif payload.get("ok"):
            self.last_batch = payload.get("batch_path") or self.last_batch
            self.last_state = payload.get("state") or {}
            _save_prefs(last_batch=self.last_batch)
            if self.last_batch:
                self.open_btn.grid()
            if payload.get("stats"):
                self.stats = payload["stats"]
            if payload.get("gaps") is not None:
                self.gaps = payload["gaps"]
            if mode == "sync":
                self.set_phase("done")
            else:
                self.badges["export"].set_mode("done")
                self.badges["done"].set_mode("done")
            self.dirty = True
            self.show_env("")
            self.report = payload.get("report") or {}
            if (self.report.get("rows") or []):
                self.report_btn.grid()
            total = int(payload.get("total") or 0)
            gaps = int(payload.get("gap_count") or 0)
            if mode == "export":
                self.set_state(f"导出完成 · {total:,} 条 · 待加工 {gaps:,}", CYAN)
            elif mode == "retry":
                self.set_state(f"续跑完成 · {total:,} 条 · 待加工 {gaps:,}", CYAN)
            else:
                new = int(payload.get("new_count") or 0)
                self.set_state(f"完成 · {total:,} 条 · 新增 {new:,} · 待加工 {gaps:,}", CYAN)
            self._show_hint(f"待加工 {gaps:,} 条：明细见批次《导出报告》的待加工一节；"
                            "补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次。" if gaps else "")
        else:
            err = payload.get("error") or "操作失败"
            self.set_state(err, ERR)
            batch = payload.get("batch_path")
            st = payload.get("state") or {}
            if batch:
                self.last_batch = batch
                self.last_state = st
                _save_prefs(last_batch=batch)
                self.open_btn.grid()
            if batch and (st.get("collect") or {}).get("gates_ok") and st.get("stage") != "done":
                self._show_hint("这一批在重建阶段中止，已采集的数据可用「续跑」重试，不必重新采集。")
                self.retry_btn.grid()
            else:
                self._show_hint("")
                self.retry_btn.grid_remove()
        self._schedule_range_check()
        self.refresh_env(preserve_state=True)
        self.resize()

    def _show_hint(self, text):
        self.hint_visible = bool(text)
        if text:
            self.hint_label.configure(text=text)
            self.hint.grid()
        else:
            self.hint.grid_remove()
        self.resize()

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
        if getattr(self, "rows_mtime_ts", 0.0):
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
        self.last_state = st
        self.open_btn.grid()
        try:
            import kbreport
            rep = st.get("report") or kbreport.load(batch)
            if rep.get("rows"):
                self.report = rep
                self.report_btn.grid()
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
            self._panel_source = "batch"
            rows_ts = self._rows_mtime_ts()
            batch_ts = self._batch_time_ts(batch, st)
            rng = st.get("range") or {}
            cur_rng = (self.frm.get().strip(), self.to.get().strip())
            same_rng = (str(rng.get("from") or ""), str(rng.get("to") or "")) == cur_rng
            stale = (rows_ts > batch_ts + 1.0) or (rows_ts > 0 and not same_rng)
            self._restored_stale = bool(stale)
            self.dirty = True
            if stale:
                for k, badge in self.badges.items():
                    badge.set_mode("done" if k == "check" else "pending")
                self.show_panel()
                self.set_state("上次导出批次已完成；知识库有更新，正在同步最新计数…", TEXT)
                self.refresh_table()
                self._update_range_hint()
            else:
                self.set_phase("done")
                self.show_panel()
                self.set_state("上次导出批次已完成；点「打开文件夹」查看批次", TEXT)
                self.refresh_table()
                if self.gaps:
                    self._show_hint(
                        f"待加工 {len(self.gaps):,} 条：明细见批次《导出报告》的待加工一节；"
                        "补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次。")
        elif (st.get("collect") or {}).get("gates_ok"):
            self._restored_stale = False
            self.show_panel()
            self.set_state(st.get("error") or "上次未完成", WARN)
            self._show_hint("上次在重建阶段中止，可用「续跑」重试，不必重新采集。")
            self.retry_btn.grid()
        self.resize()

    def poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "progress":
                    if payload:
                        self.set_state(payload)
                elif kind == "event":
                    self.handle_event(payload)
                elif kind == "env":
                    if isinstance(payload, tuple):
                        if len(payload) >= 3:
                            data, seq, preserve_state = payload[0], payload[1], bool(payload[2])
                        else:
                            data, seq = payload[0], payload[1]
                            preserve_state = False
                    else:
                        data, seq, preserve_state = payload, None, False
                    if seq is not None and seq != self._env_seq:
                        continue        # 丢弃过期的环境检查结果
                    self.apply_env(data, preserve_state=preserve_state)
                elif kind == "data_refreshed":
                    self._apply_data_refresh(payload)
                elif kind == "retry_done":
                    self._finish(payload, mode="retry")
                elif kind == "export_done":
                    self._finish(payload, mode="export")
                else:
                    self._finish(payload, mode="sync")
        except queue.Empty:
            pass
        if self.dirty:
            self.refresh_table()
        try:
            if not self.root.winfo_exists():
                return
            self._after_id = self.root.after(60 if self.busy else 140, self.poll)
        except tk.TclError:
            return


def run_tk():
    try:
        root = tk.Tk()
        apply_theme(root)
        fm, fs, family = fonts(root)
        App(root, fm, fs, family)
        root.mainloop()
        return 0
    except Exception as e:
        try:
            from common import data_dir
            log = os.path.join(data_dir(), "startup-error.log")
            os.makedirs(os.path.dirname(log), exist_ok=True)
            with open(log, "w", encoding="utf-8") as f:
                f.write(traceback.format_exc())
            messagebox.showerror(APP_NAME, f"启动失败：{type(e).__name__}: {e}\n详情已写入：{log}")
        except Exception:
            pass
        raise


def run():
    if os.environ.get("USE_TK_UI") != "1":
        try:
            import web_ui
            if web_ui.run():
                return 0
        except Exception:
            pass
    return run_tk()

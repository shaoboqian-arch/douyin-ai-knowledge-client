# -*- coding: utf-8 -*-
"""初始化本机环境：项目目录 → 抖音账号 → 知识库目录，三项就绪后主按钮才变成「⚠️ 全仓同步」。

对应 wx V0.4.3 的三步初始化（账号目录 / 数据库密钥 / 图片密钥）；
本项目把「密钥」换成「账号确认」——抖音这边登录态在项目自己的 Volume/settings.json 里，
客户端只需要读它是否存在，不复制、不保存 Cookie。
"""
import json
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog

import config
import detect
import pipeline
from common import APP_NAME, data_dir
from ui_kit import (
    BG, BORDER, CARD, CARD_LINE, CYAN, ERR, MUTED, PANEL, SURFACE, TEXT, WARN,
    CapsuleButton, CheckBox, RoundedEntry, apply_icon, apply_theme, center, fonts,
)


class Setup:
    def __init__(self, root, font_main, font_small, family, on_done=None):
        self.root = root
        self.on_done = on_done
        self.font_main, self.font_small = font_main, font_small
        self.cfg = config.load()
        self.probed = {"nickname": "", "sec_uid": ""}
        self.busy = False
        self._scanning = False
        self._scan_q = queue.Queue()

        root.title(f"初始化 {APP_NAME}")
        root.resizable(False, False)
        root.configure(bg=BG)
        apply_icon(root)
        apply_theme(root)
        center(root, 760, 444)

        f = tk.Frame(root, bg=BG, padx=22, pady=18)
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)

        outer = tk.Frame(f, bg=CARD, highlightbackground=CARD_LINE, highlightthickness=1)
        outer.grid(row=0, column=0, sticky="ew")
        outer.columnconfigure(0, weight=1)
        card = tk.Frame(outer, bg=CARD, padx=20, pady=16)
        card.grid(row=0, column=0, sticky="ew")
        card.columnconfigure(1, weight=1)

        tk.Label(card, text="项目目录", font=font_main, bg=CARD, fg=MUTED).grid(
            row=0, column=0, sticky="w", pady=(0, 10))
        self.project = RoundedEntry(card, font=font_main, path=True, path_font=font_small,
                                    panel_bg=CARD)
        self.project.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(12, 8), pady=(0, 10))
        self.project.insert(0, self.cfg.get("project_dir", ""))
        self.scan_btn = CapsuleButton(card, text="自动发现", command=self.autodetect,
                                      width=82, height=36, font=font_small, bg=CARD)
        self.scan_btn.grid(row=0, column=3, padx=(0, 6), pady=(0, 10))
        CapsuleButton(card, text="浏览…", command=self.pick_project, width=68, height=36,
                      font=font_small, bg=CARD).grid(row=0, column=4, pady=(0, 10))

        tk.Label(card, text="抖音账号", font=font_main, bg=CARD, fg=MUTED).grid(
            row=1, column=0, sticky="w", pady=(0, 4))
        self.account = RoundedEntry(card, font=font_main, panel_bg=CARD)
        self.account.grid(row=1, column=1, sticky="ew", padx=(12, 8), pady=(0, 4))
        self.account.insert(0, self.cfg.get("expect_nickname", ""))
        self.account.set_readonly(True)
        self.relogin_btn = CapsuleButton(card, text="扫码续登", command=self.refresh_cookie,
                                         width=82, height=36, font=font_small, bg=CARD)
        self.relogin_btn.grid(row=1, column=2, padx=(0, 6), pady=(0, 4))
        self.verify_btn = CapsuleButton(card, text="校验账号", command=self.probe, width=82,
                                        height=36, font=font_small, bg=CARD)
        self.verify_btn.grid(row=1, column=3, padx=(0, 6), pady=(0, 4))
        CapsuleButton(card, text="采用", command=self.adopt, width=68, height=36,
                      font=font_small, bg=CARD).grid(row=1, column=4, pady=(0, 4))
        tk.Label(card, text="请先校验账号，再点采用（Cookie 过期可点「扫码续登」）",
                 font=font_small, bg=CARD, fg=MUTED, anchor="w").grid(
            row=2, column=1, columnspan=4, sticky="w", padx=(12, 0), pady=(0, 10))

        tk.Label(card, text="知识库", font=font_main, bg=CARD, fg=MUTED).grid(
            row=3, column=0, sticky="w", pady=(0, 12))
        self.kb = RoundedEntry(card, font=font_main, path=True, path_font=font_small,
                               panel_bg=CARD)
        self.kb.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(12, 8), pady=(0, 12))
        self.kb.insert(0, self.cfg.get("kb_dir", ""))
        CapsuleButton(card, text="浏览…", command=self.pick_kb, width=68, height=36,
                      font=font_small, bg=CARD).grid(row=3, column=4, sticky="e", pady=(0, 12))

        obs = detect.obsidian_info(self.cfg.get("obsidian_exe", ""))
        self.obsidian = obs
        kb_row = tk.Frame(card, bg=CARD)
        kb_row.grid(row=4, column=0, columnspan=5, sticky="ew")
        self.kb_switch = CheckBox(kb_row,
                                  value=bool(self.cfg.get("kb_enabled", True)) and obs["installed"],
                                  bg=CARD)
        self.kb_switch.set_enabled(obs["installed"])
        self.kb_switch.grid(row=0, column=0, sticky="w")
        kb_label = tk.Label(kb_row, text="同时重建 Obsidian 知识库", font=font_main,
                            bg=CARD, fg=TEXT, cursor="hand2")
        kb_label.grid(row=0, column=1, sticky="w", padx=(8, 12))
        kb_label.bind("<Button-1>", lambda _e: self.kb_switch._toggle())
        self.obs_state = tk.Label(kb_row, text="", font=font_small, bg=CARD,
                                  fg=MUTED, anchor="w")
        self.obs_state.grid(row=0, column=2, sticky="ew")
        kb_row.columnconfigure(2, weight=1)
        self.refresh_obsidian()

        self.state = tk.Label(f, text="", font=font_small, bg=BG, fg=MUTED,
                              anchor="w", wraplength=640, justify="left")
        self.state.grid(row=1, column=0, sticky="ew", pady=(14, 0))
        self.done_btn = CapsuleButton(f, text="完成", command=self.commit, primary=True,
                                      height=40, font=(family, 10, "bold"))
        self.done_btn.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        root.bind("<Return>", lambda _e: self.commit())

        if self.cfg.get("project_dir"):
            self.after_project(quiet=True)
        self.refresh()
        if not self.state.cget("text"):
            self.set_state("第 1 步：点「自动发现」或「浏览…」选项目目录")
        self.root.after_idle(self.project.reveal_end)
        self.root.after_idle(self.kb.reveal_end)
        self.root.bind("<Destroy>", self._cancel_poll)
        self._poll_job = self.root.after(120, self._poll_scan)

    # ---------------------------------------------------------------- 动作
    def set_state(self, text, color=MUTED):
        self.state.configure(text=text, fg=color)

    def _apply_project(self, path):
        self.project.delete(0, "end")
        self.project.insert(0, os.path.normpath(path))
        self.project.reveal_end()
        self.after_project()

    def autodetect(self):
        """先查常见位置；没命中再做一次有界浅层扫描（不写死任何本机路径）。"""
        if getattr(self, "_scanning", False):
            return
        cands = detect.candidate_project_dirs(self.project.get().strip())
        if cands:
            self._apply_project(cands[0])
            return

        self._scanning = True
        self.scan_btn.configure(state="disabled", text="查找中…")
        self.set_state("正在常见位置查找 TikTokDownloader（最多几秒）…")
        extra = self.project.get().strip()

        def work():
            # 子线程只放结果，界面由主线程的轮询取走（tkinter 不保证跨线程 after 安全）
            self._scan_q.put(("scan", detect.candidate_project_dirs(extra, deep=True)))

        threading.Thread(target=work, daemon=True).start()

    def _cancel_poll(self, _e=None):
        if _e is not None and getattr(_e, "widget", None) is not self.root:
            return
        try:
            if getattr(self, "_poll_job", None):
                self.root.after_cancel(self._poll_job)
        except (tk.TclError, ValueError):
            pass
        self._poll_job = None

    def _poll_scan(self):
        try:
            while True:
                kind, payload = self._scan_q.get_nowait()
                if kind == "scan":
                    self._scan_done(payload)
                elif kind == "probe":
                    self._probe_done(*payload)
                elif kind == "relogin":
                    self._relogin_done(payload)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self._poll_job = self.root.after(120, self._poll_scan)
        except tk.TclError:
            pass

    def _scan_done(self, hits):
        self._scanning = False
        self.scan_btn.configure(state="normal", text="自动发现")
        if hits:
            self._apply_project(hits[0])
            return
        self.set_state("没找到 TikTokDownloader；点「浏览…」选含 extract_favorites.py 的目录", WARN)

    def pick_project(self):
        d = filedialog.askdirectory(title="选择采集项目目录（需含 extract_favorites.py）")
        if d:
            d = os.path.normpath(d)
            self._apply_project(d)
            if detect.is_project_dir(d):
                config.update(project_dir=d)   # 记住这次选择，下次打开不用再找

    def pick_kb(self):
        d = filedialog.askdirectory(title="选择 Obsidian 知识库目录")
        if d:
            self.kb.delete(0, "end")
            self.kb.insert(0, os.path.normpath(d))
            self.kb.reveal_end()
            self.refresh()

    def after_project(self, quiet=False):
        project = self.project.get().strip()
        if not detect.is_project_dir(project):
            if not quiet:
                self.set_state("这个目录里没有 extract_favorites.py", ERR)
            return
        self.cfg["project_dir"] = project
        py = detect.resolve_python(project, self.cfg.get("python", ""))
        kb = detect.detect_kb_dir(project)
        if kb:
            self.kb.delete(0, "end")
            self.kb.insert(0, kb)
            self.kb.reveal_end()
        cookie = detect.read_project_settings(project)
        msg = f"已找到项目 · 解释器 {'就绪' if py else '缺失'}"
        msg += " · Cookie 已存在" if cookie.get("has_cookie") else " · Cookie 缺失，请先在项目里扫码登录"
        self.set_state(msg, CYAN if py and cookie.get("has_cookie") else WARN)
        self.refresh()

    def probe(self):
        if self.busy:
            return
        project = self.project.get().strip()
        py = detect.resolve_python(project, self.cfg.get("python", ""))
        if not detect.is_project_dir(project) or not py:
            self.set_state("先选对项目目录（需要 .venv 里的解释器）", ERR)
            return
        self.busy = True
        self.verify_btn.configure(state="disabled", text="校验中…")
        self.set_state("正在向抖音确认当前 Cookie 的账号身份…")

        def work():
            log = os.path.join(data_dir(), "_probe.log")
            r = pipeline.run_script(py, os.path.join(project, "probe_account.py"),
                                    [], project, log)
            info = pipeline.scan_stdout(r.get("lines") or [])
            self._scan_q.put(("probe", (r, info)))

        threading.Thread(target=work, daemon=True).start()

    def _probe_done(self, r, info):
        self.busy = False
        self.verify_btn.configure(state="normal", text="校验账号")
        acct = info.get("account") or {}
        if r["code"] == 0 and acct.get("sec_uid"):
            self.probed = acct
            self.account.set(acct.get("nickname") or detect.mask_sec_uid(acct["sec_uid"]))
            self.set_state(f"校验通过：{acct.get('nickname')} · {acct['sec_uid'][:10]}…"
                           "（点「采用」写入设置）", CYAN)
            return
        tail = " / ".join((r.get("lines") or [])[-2:])
        self.set_state(f"校验失败：{tail or 'Cookie 可能已失效'}", ERR)

    def refresh_cookie(self):
        if self.busy:
            return
        project = self.project.get().strip()
        py = detect.resolve_python(project, self.cfg.get("python", ""))
        if not detect.is_project_dir(project) or not py:
            self.set_state("先选对项目目录（需要 .venv 里的解释器）", ERR)
            return
        script = detect.find_cookie_refresh_script(project)
        if not script:
            self.set_state("当前项目未提供扫码续登脚本（cdp_cookie_tieniu.py），请在项目里手动更新 Cookie", WARN)
            return
        self.busy = True
        self.relogin_btn.configure(state="disabled", text="续登中…")
        self.verify_btn.configure(state="disabled")
        self.set_state("正在启动独立浏览器窗口，请在弹出窗口中完成抖音扫码登录…")

        def work():
            log = os.path.join(data_dir(), "_cookie_refresh.log")
            r = pipeline.run_script(py, script, [], project, log, timeout=930)
            self._scan_q.put(("relogin", r))

        threading.Thread(target=work, daemon=True).start()

    def _relogin_done(self, r):
        self.busy = False
        self.relogin_btn.configure(state="normal", text="扫码续登")
        self.verify_btn.configure(state="normal", text="校验账号")
        if r.get("code") == 0:
            self.set_state("扫码续登完成，正在自动校验账号…", CYAN)
            self.refresh()
            self.probe()
            return
        tail = " / ".join((r.get("lines") or [])[-2:])
        self.set_state(f"扫码续登未完成：{tail or r.get('error') or '请重试'}", ERR)

    def adopt(self):
        if not self.probed.get("sec_uid"):
            self.set_state("先点「校验账号」拿到当前账号，再点「采用」", WARN)
            return
        self.cfg["expect_sec_uid"] = self.probed["sec_uid"]
        self.cfg["expect_nickname"] = self.probed.get("nickname", "")
        self.account.set(self.probed.get("nickname") or
                         detect.mask_sec_uid(self.probed["sec_uid"]))
        self.set_state("已记录这个账号；以后采集到别的账号会自动中止，不重建交付物。", CYAN)
        self.refresh()

    def refresh_obsidian(self):
        ok = bool(self.obsidian.get("installed"))
        if not ok:
            self.kb_switch.set(False)
        self.kb_switch.set_enabled(ok)
        self.obs_state.configure(
            text=("已检测到 Obsidian" if ok else "未检测到 Obsidian；可先只用表格与批次交付"),
            fg=CYAN if ok else WARN)

    def refresh(self):
        project = self.project.get().strip()
        kb = self.kb.get().strip()
        cookie = detect.read_project_settings(project) if detect.is_project_dir(project) else {}
        kb_ok, kb_err = detect.kb_ready(kb)
        has_acct = bool(self.cfg.get("expect_sec_uid"))
        want_kb = self.kb_switch.get()
        ok = (detect.is_project_dir(project) and cookie.get("has_cookie") and has_acct
              and (kb_ok or not want_kb))
        self.done_btn.configure(state="normal" if ok else "disabled")
        if not kb_ok and kb:
            self.set_state(f"知识库：{kb_err}", WARN)

    def commit(self):
        project = self.project.get().strip()
        py = detect.resolve_python(project, self.cfg.get("python", ""))
        kb = self.kb.get().strip()
        cookie = detect.read_project_settings(project) if detect.is_project_dir(project) else {}
        want_kb = self.kb_switch.get()
        kb_ok, kb_err = detect.kb_ready(kb)
        problems = []
        if not detect.is_project_dir(project):
            problems.append("项目目录")
        if not py:
            problems.append("项目解释器")
        if not cookie.get("has_cookie"):
            problems.append("抖音 Cookie")
        if not self.cfg.get("expect_sec_uid"):
            problems.append("账号确认")
        if want_kb and not self.obsidian.get("installed"):
            problems.append("Obsidian（未检测到，无法启用知识库重建）")
        if want_kb and not kb_ok:
            problems.append("知识库（" + (kb_err or "未选择") + "）")
        if problems:
            self.set_state("还缺：" + "、".join(problems), ERR)
            return
        self.cfg.update(project_dir=project, python=py, kb_dir=kb,
                        kb_enabled=bool(want_kb),
                        obsidian_exe=self.obsidian.get("exe", "") or self.cfg.get("obsidian_exe", ""))
        config.save(self.cfg)
        if self.on_done:
            try:
                self.on_done()
            except Exception:
                pass
        self.root.destroy()


def open(parent=None, on_done=None):
    root = tk.Toplevel(parent) if parent is not None else tk.Tk()
    fm, fs, family = fonts(root)
    Setup(root, fm, fs, family, on_done=on_done)
    if parent is None:
        root.mainloop()
    return root

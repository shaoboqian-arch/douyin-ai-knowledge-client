# -*- coding: utf-8 -*-
"""抖音 Web 桥接服务与 MCP stdio 服务的纯离线单测。

不启动窗口、不启动采集/转写、不读写本机真实配置：
配置/预取/主页状态全部改写到临时目录，HTTP 仅发往 127.0.0.1 临时端口。
"""
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import mcp_server  # noqa: E402
import web_ui  # noqa: E402


def bare_controller():
    """绕过 __init__ 构造控制器：不读本机设置、不探测真实项目、不起后台线程。"""
    c = object.__new__(web_ui.DouyinWebController)
    c.lock = threading.Lock()
    c.cancel = threading.Event()
    c.tr_cancel = threading.Event()
    c.dest = ""
    c.frm = ""
    c.to = ""
    c.categories = []
    c.keyword = ""
    c.busy = False
    c.refreshing = False
    c.tr_busy = False
    c.tr_status = ""
    c.env_ready = False
    c.rows_ok = False
    c.rows_mtime = ""
    c.rows_mtime_ts = 0.0
    c.env_message = ""
    c.summary_text = ""
    c.range_hint = ""
    c.range_level = "muted"
    c.last_batch = ""
    c.report = {}
    c.panel_visible = False
    c.hint_text = ""
    c.retry_visible = False
    c.phase = ""
    c.phase_modes = {k: "pending" for k, _ in web_ui.PHASES}
    c.progress = {"value": 0, "max": 1, "indeterminate": False}
    c.stats = web_ui._blank_stats()
    c.category_tree = None
    c.gaps = []
    c._prev_snapshot = None
    c.transient_notice = None
    c.state_text = ""
    c.state_level = "muted"
    c.full_state = ""
    c.restored_stale = False
    c.last_preflight = None
    c.relogin_busy = False
    c.relogin_msg = ""
    c.hp_cancel = threading.Event()
    c.hp_busy = False
    c.hp_current_target_id = ""
    c.hp_progress_text = ""
    c.hp_relogin_busy = False
    c.hp_relogin_msg = ""
    c.hp_snapshot = {}
    return c


class FakeThread:
    started = []

    def __init__(self, target=None, daemon=None, **kw):
        self.target = target
        FakeThread.started.append(target)

    def start(self):
        return None


class ControllerTests(unittest.TestCase):
    def test_set_phase_and_on_event(self):
        c = bare_controller()
        c.set_phase("collect")
        self.assertEqual(c.phase, "collect")
        self.assertEqual(c.phase_modes, {"check": "done", "collect": "now",
                                         "diff": "pending", "rebuild": "pending",
                                         "export": "pending", "done": "pending"})
        c.set_phase("export", skip_before=True)
        self.assertEqual(c.phase_modes["check"], "pending")
        self.assertEqual(c.phase_modes["collect"], "pending")
        self.assertEqual(c.phase_modes["export"], "now")

        c._on_event({"type": "phase", "name": "check"})
        self.assertEqual(c.phase, "check")
        c._on_event({"type": "plan", "total": 5})
        self.assertEqual(c.progress, {"value": 0, "max": 5, "indeterminate": False})
        c._on_event({"type": "item", "item": {"group": "video", "ok": True, "ai": True}})
        self.assertEqual(c.stats["video"], {"total": 1, "ok": 1, "gap": 0})
        self.assertEqual(c.stats["ai"], {"total": 1, "ok": 1, "gap": 0})
        self.assertEqual(c.progress["value"], 1)
        c._on_event({"type": "item", "item": {"group": "album", "ok": False, "ai": False}})
        self.assertEqual(c.stats["album"], {"total": 1, "ok": 0, "gap": 1})
        self.assertEqual(c.progress["value"], 2)
        c._on_event({"type": "gap", "gap": {"序号": "001", "原因": "语音转写"}})
        self.assertEqual(len(c.gaps), 1)
        c._on_event({"type": "stage", "name": "rebuild", "state": "failed"})
        self.assertEqual(c.phase_modes["rebuild"], "failed")
        c._on_event({"type": "stage", "name": "rebuild", "state": "skip"})
        self.assertEqual(c.phase_modes["rebuild"], "done")

    def test_snapshot_shape_with_gaps(self):
        c = bare_controller()
        c.gaps = [{"序号": "001", "作品ID": "2001", "标题": "标题甲",
                   "原因": "语音转写、百字介绍", "作品链接": "https://example.com/2001"}]
        c.phase_modes["check"] = "done"
        with mock.patch.object(web_ui.config, "load", return_value={"project_dir": ""}):
            snap = c.snapshot()
        self.assertEqual(snap["app"], web_ui.APP_NAME)
        self.assertEqual(snap["version"], web_ui.VERSION)
        self.assertEqual(snap["gap_count"], 1)
        self.assertIn("1", snap["gap_heading"])
        self.assertEqual(snap["gaps"][0]["title"], "标题甲")
        self.assertTrue(snap["gaps"][0]["reason"].startswith("语音转写"))
        self.assertEqual(snap["tr_count"], 1)
        self.assertFalse(snap["has_tr"])
        self.assertIn("busy", snap["homepage"])
        self.assertFalse(snap["has_folder"])
        self.assertFalse(snap["has_report"])
        self.assertEqual(snap["stats"]["video"], {"total": 0, "ok": 0, "gap": 0})
        with mock.patch.object(web_ui.config, "load", return_value={"project_dir": ""}):
            c.report = {"rows": [{"环节": "x"}]}
            self.assertTrue(c.snapshot()["has_report"])

    def test_check_range_paths(self):
        c = bare_controller()
        r = c.check_range("2026/01/01", "2026-01-02")
        self.assertEqual(r, {"ok": False, "error": "日期格式：YYYY-MM-DD"})
        self.assertEqual(c.range_level, "warn")
        self.assertIn("YYYY-MM-DD", c.range_hint)

        r_rev = c.check_range("2026-02-01", "2026-01-01")
        self.assertFalse(r_rev["ok"])
        self.assertIn("结束日期早于起始日期", r_rev["error"])
        self.assertIn("结束日期早于起始日期", c.range_hint)

        pre = {"ok": True, "in_range": 12,
               "by_type": {"视频": 8, "图集": 4},
               "stats": {"video": {"total": 12, "ok": 9, "gap": 3}},
               "gaps": [{"标题": "t"}]}
        with mock.patch.object(web_ui.engine, "preflight", return_value=pre) as pf:
            out = c.check_range("2026-01-01", "2026-01-31")
        self.assertIs(out, pre)
        pf.assert_called_once_with("2026-01-01", "2026-01-31", categories=[], keyword="")
        self.assertEqual(c.frm, "2026-01-01")
        self.assertEqual(c.to, "2026-01-31")
        self.assertEqual((c.range_level, c.range_hint),
                         ("ok", "范围内 12 条（视频 8 · 图集 4）；采集仍为全量"))
        self.assertIsNotNone(c.last_preflight)
        # 命中缓存：30 秒内同范围不再调用引擎
        with mock.patch.object(web_ui.engine, "preflight",
                               side_effect=AssertionError("should be cached")):
            cached = c._preflight_cached("2026-01-01", "2026-01-31", categories=[], keyword="")
        self.assertIs(cached, pre)

        # 单侧日期 + 类别/关键词联合筛选
        single_pre = {"ok": True, "in_range": 3, "by_type": {"视频": 3, "图集": 0}, "stats": {}, "gaps": []}
        with mock.patch.object(web_ui.engine, "preflight", return_value=single_pre) as pf2:
            out_s = c.check_range("2026-01-01", "", categories=["ai:AI效率办公"], keyword="宇宙")
        self.assertIs(out_s, single_pre)
        pf2.assert_called_once_with("2026-01-01", "", categories=["ai:AI效率办公"], keyword="宇宙")
        self.assertEqual((c.frm, c.to, c.categories, c.keyword),
                         ("2026-01-01", "", ["ai:AI效率办公"], "宇宙"))
        self.assertIn("符合条件 3 条", c.range_hint)

        empty = {"ok": True, "in_range": 0, "by_type": {}, "stats": {}, "gaps": []}
        with mock.patch.object(web_ui.engine, "preflight", return_value=empty):
            c.check_range("", "", categories=[], keyword="")
        self.assertEqual(c.range_level, "warn")
        self.assertIn("0 条", c.range_hint)

        bad = {"ok": False, "error": "未找到抖音项目目录"}
        with mock.patch.object(web_ui.engine, "preflight", return_value=bad):
            out = c.check_range("", "", categories=[], keyword="")
        self.assertEqual(out, bad)
        self.assertEqual(c.range_level, "muted")
        self.assertIn("留空表示全部", c.range_hint)

    def test_start_sync_and_export_validation(self):
        c = bare_controller()
        c.busy = True
        self.assertEqual(c.start_sync("D:/d", "", ""), {"ok": False, "error": "任务进行中"})
        c.busy = False
        self.assertEqual(c.start_sync("D:/d", "", ""),
                         {"ok": False, "error": "环境未就绪，请先初始化本机环境"})
        c.env_ready = True
        self.assertEqual(c.start_sync("", "", ""), {"ok": False, "error": "请先选导出目录"})
        r = c.start_sync("D:/d", "bad", "2026-01-01")
        self.assertFalse(r["ok"])
        self.assertIn("YYYY-MM-DD", r["error"])
        with mock.patch.object(web_ui.engine, "preflight", return_value={"ok": True, "in_range": 0}):
            r = c.start_sync("D:/d", "2026-01-01", "2026-01-02")
            self.assertFalse(r["ok"])
            self.assertTrue(r["needs_confirm"])
            self.assertIn("全量扫描", r["error"])
            r2 = c.start_sync("D:/d", "2026-01-01", "2026-01-02", incremental=True)
            self.assertIn("快速增量", r2["error"])

        c.busy = True
        self.assertEqual(c.start_export("D:/d", "", ""), {"ok": False, "error": "任务进行中"})
        c.busy = False
        c.env_ready = False
        self.assertEqual(c.start_export("D:/d", "", ""), {"ok": False, "error": "环境未就绪"})
        c.env_ready = True
        self.assertEqual(c.start_export("", "", ""), {"ok": False, "error": "请先选导出目录"})
        r = c.start_export("D:/d", "2026-01-01", "2026/01/02")
        self.assertFalse(r["ok"])
        with mock.patch.object(web_ui.engine, "preflight", return_value={"ok": True, "in_range": 0}):
            r = c.start_export("D:/d", "2026-01-01", "2026-01-02")
        self.assertFalse(r["ok"])
        self.assertIn("0 条", r["error"])

        self.assertEqual(c.start_retry(), {"ok": False, "error": "没有可续跑的批次"})
        c.last_batch = "D:/batch"
        c.busy = True
        self.assertEqual(c.start_retry(), {"ok": False, "error": "没有可续跑的批次"})

    def test_start_export_success_and_finish_paths(self):
        c = bare_controller()
        c.env_ready = True
        FakeThread.started = []
        with mock.patch.object(web_ui.engine, "preflight",
                               return_value={"ok": True, "in_range": 3}), \
                mock.patch.object(web_ui, "_save_prefs"), \
                mock.patch.object(web_ui.threading, "Thread", FakeThread):
            r = c.start_export("D:/out", "2026-01-01", "2026-01-02")
        self.assertEqual(r, {"ok": True})
        self.assertTrue(c.busy)
        self.assertEqual(c.phase, "export")
        self.assertEqual(c.phase_modes["check"], "pending")
        self.assertEqual(c.phase_modes["export"], "now")
        self.assertEqual(len(FakeThread.started), 1)

        FakeThread.started = []
        with mock.patch.object(web_ui, "_save_prefs"), \
                mock.patch.object(web_ui.threading, "Thread", FakeThread):
            c._finish({"ok": True, "unchanged": True, "stats": c.stats,
                       "gaps": [], "collect_total": 7, "gap_count": 0})
            self.assertFalse(c.busy)
            self.assertEqual(c.state_level, "ok")
            self.assertIn("无变动", c.state_text)
            self.assertEqual(c.phase, "done")
            self.assertEqual(c.hint_text, "")

            c._finish({"ok": True, "stats": {"video": {"total": 2, "ok": 2, "gap": 0}},
                       "gaps": [{"标题": "t"}], "batch_path": "D:/b1",
                       "total": 2, "gap_count": 1, "new_count": 2,
                       "report": {"rows": [{"环节": "x"}]}}, mode="sync")
            self.assertEqual(c.last_batch, "D:/b1")
            self.assertEqual(c.state_text, "完成 · 2 条 · 新增 2 · 待加工 1")
            self.assertEqual(c.hint_text, "")
            self.assertEqual(c.report, {"rows": [{"环节": "x"}]})

            c._finish({"ok": True, "total": 4, "gap_count": 0, "batch_path": "D:/b2"},
                      mode="export")
            self.assertEqual(c.state_text, "导出完成 · 4 条 · 全部就绪")
            self.assertEqual(c.phase_modes["export"], "done")

            c._finish({"ok": True, "total": 5, "gap_count": 0, "batch_path": "D:/b3"},
                      mode="retry")
            self.assertEqual(c.state_text, "续跑完成 · 5 条 · 全部就绪")

            c._finish({"ok": False, "error": "采集失败",
                       "batch_path": "D:/b4",
                       "state": {"collect": {"gates_ok": True}, "stage": "rebuild"}})
            self.assertEqual(c.state_level, "err")
            self.assertEqual(c.state_text, "采集失败")
            self.assertEqual(c.last_batch, "D:/b4")
            self.assertTrue(c.retry_visible)
            self.assertIn("续跑", c.hint_text)

            c._finish({"ok": False, "error": "失败"})
            self.assertFalse(c.retry_visible)
            self.assertEqual(c.hint_text, "")

    def test_stop_and_transcribe_guard(self):
        c = bare_controller()
        c.busy = True
        r = c.stop()
        self.assertEqual(r, {"ok": True})
        self.assertTrue(c.cancel.is_set())
        self.assertEqual(c.state_text, "正在停止…")
        self.assertEqual(c.state_level, "warn")

        c = bare_controller()
        c.busy = True
        self.assertEqual(c.start_transcribe(),
                         {"ok": False, "error": "主界面正在执行同步，请稍后再转写"})
        c.busy = False
        c.tr_busy = True
        self.assertEqual(c.start_transcribe(), {"ok": False, "error": "转写进行中"})
        c.tr_busy = False
        with mock.patch.object(web_ui.config, "load", return_value={"project_dir": ""}):
            self.assertEqual(c.start_transcribe(),
                             {"ok": False, "error": "没有可转写的缺失视频"})

    def test_finish_preserves_report_and_stop_notice_expires(self):
        c = bare_controller()
        old_rep = {"rows": [{"环节": "身份校验", "结果": "通过", "状态": "ok"}]}
        c.last_batch = "D:/old-batch"
        c.report = old_rep
        c.stats = {"video": {"total": 10, "ok": 10, "gap": 0},
                   "album": {"total": 2, "ok": 2, "gap": 0},
                   "ai": {"total": 4, "ok": 4, "gap": 0}}
        c._prev_snapshot = {
            "last_batch": c.last_batch, "report": old_rep,
            "stats": c.stats, "gaps": [], "category_tree": None,
            "state_text": "当前知识库 · 12 条 · 全部就绪", "state_level": "ok",
            "full_state": "当前知识库 · 12 条 · 全部就绪", "hint_text": "",
        }
        with mock.patch.object(web_ui, "Thread", FakeThread) if hasattr(web_ui, "Thread") else mock.patch.object(web_ui.threading, "Thread", FakeThread), \
             mock.patch.object(web_ui, "_save_prefs"):
            c._finish({"ok": True, "unchanged": True, "collect_total": 12, "gap_count": 0}, mode="sync")
            self.assertEqual(c.last_batch, "D:/old-batch")
            self.assertIs(c.report, old_rep)

            c._prev_snapshot = {"last_batch": "D:/old-batch", "report": old_rep, "stats": c.stats,
                                "gaps": [], "category_tree": None, "state_text": "已就绪", "state_level": "ok",
                                "full_state": "已就绪", "hint_text": ""}
            c._finish({"ok": True, "total": 12, "gap_count": 0, "batch_path": "D:/exp-batch"}, mode="export")
            self.assertEqual(c.last_batch, "D:/exp-batch")
            self.assertIs(c.report, old_rep)

            c._prev_snapshot = {"last_batch": "D:/old-batch", "report": old_rep, "stats": c.stats,
                                "gaps": [], "category_tree": None, "state_text": "已就绪", "state_level": "ok",
                                "full_state": "已就绪", "hint_text": ""}
            c._finish({"ok": False, "cancelled": True, "error": "已停止本轮整理"}, mode="sync")
            self.assertEqual(c.last_batch, "D:/old-batch")
            self.assertIs(c.report, old_rep)
            self.assertIsNotNone(c.transient_notice)
            with mock.patch.object(web_ui.config, "load", return_value={"project_dir": ""}):
                snap = c.snapshot()
                self.assertIsNotNone(snap["transient_notice"])
                self.assertEqual(snap["transient_notice"]["duration_ms"], 5000)
                c.transient_notice["expires_at"] = 0
                snap2 = c.snapshot()
                self.assertIsNone(snap2["transient_notice"])

    def test_report_payload_live_reconciliation(self):
        c = bare_controller()
        c.stats = {
            "video": {"total": 10, "ok": 10, "gap": 0},
            "album": {"total": 2, "ok": 2, "gap": 0},
            "ai": {"total": 4, "ok": 4, "gap": 0},
        }
        c.gaps = []
        c.report = {
            "rows": [
                {"环节": "新增收藏", "结果": "2 条，其中 2 条待判定", "状态": "warn"},
            ],
            "metrics": {"total": 12, "ai": 3, "new": 2, "new_pending": 2, "pending": 2},
        }
        out = c.report_payload()
        self.assertTrue(out["ok"])
        self.assertEqual(out["live"]["gap_count"], 0)
        self.assertEqual(out["live"]["total"], 12)
        self.assertEqual(out["live"]["ai"], 4)
        self.assertTrue(out["live"]["stale_vs_report"])

    def test_preflight_category_tree(self):
        rows = [
            {"作品ID": "1", "类型": "视频", "AI相关": "是", "AI类别": "AI效率办公", "标题/文案": "提示词技巧", "发布时间": "2026-12-01"},
            {"作品ID": "2", "类型": "图集", "AI相关": "是", "AI类别": "AI效率办公", "标题/文案": "自动化工作流", "发布时间": "2026-12-02"},
            {"作品ID": "3", "类型": "视频", "AI相关": "否", "AI类别": "", "标题/文案": "做饭常识", "发布时间": "2026-12-03"},
            {"作品ID": "4", "类型": "视频", "AI相关": "待定", "AI类别": "", "标题/文案": "未知", "发布时间": "2026-12-04"},
        ]
        with mock.patch.object(web_ui.engine, "status", return_value={"project_ok": True, "project_dir": "D:/fake", "kb_dir": ""}), \
             mock.patch.object(web_ui.engine, "load_rows", return_value=rows), \
             mock.patch.object(web_ui.engine, "load_concepts", return_value={}):
            pre = web_ui.engine.preflight("", "")
        self.assertTrue(pre["ok"])
        tree = pre["category_tree"]
        self.assertEqual(tree["ai"]["total"], 2)
        self.assertEqual(tree["ai"]["groups"][0]["name"], "AI效率办公")
        self.assertEqual(tree["ai"]["groups"][0]["count"], 2)
        self.assertTrue(len(tree["ai"]["groups"][0]["subs"]) >= 1)
        self.assertEqual(tree["other"]["total"], 1)
        self.assertTrue(len(tree["other"]["subs"]) == 1)
        self.assertEqual(tree["other"]["groups"][0]["name"], "生活与出行")
        self.assertEqual(tree["other"]["groups"][0]["count"], 1)
        self.assertEqual(tree["pending"], 1)
        self.assertIn("authors", tree)
        self.assertEqual(tree["authors"]["total_works"], 4)

    def test_preflight_other_detail_rules_and_top20_authors(self):
        rows = [
            {"作品ID": "10", "类型": "视频", "AI相关": "否", "作者": "作者甲\u200b", "标题/文案": "可爱猫咪日常", "发布时间": "2026-12-01"},
            {"作品ID": "11", "类型": "图集", "AI相关": "否", "作者": "作者甲", "标题/文案": "随便拍拍", "发布时间": "2026-12-02"},
            {"作品ID": "12", "类型": "视频", "AI相关": "是", "AI类别": "AI效率办公", "作者": "作者甲", "标题/文案": "提示词技巧", "发布时间": "2026-12-03"},
        ]
        # 构造 22 位额外作者以验证 TOP 20 截断与排序
        for i in range(22):
            rows.append({
                "作品ID": str(100 + i), "类型": "视频", "AI相关": "否",
                "作者": f"作者{i:02d}", "标题/文案": "星座性格解析", "发布时间": "2026-12-04",
            })
        with mock.patch.object(web_ui.engine, "status", return_value={"project_ok": True, "project_dir": "D:/fake", "kb_dir": ""}), \
             mock.patch.object(web_ui.engine, "load_rows", return_value=rows), \
             mock.patch.object(web_ui.engine, "load_concepts", return_value={}):
            pre = web_ui.engine.preflight("", "")
        self.assertTrue(pre["ok"])
        other_groups = {g["name"]: g for g in pre["category_tree"]["other"]["groups"]}
        self.assertIn("生活与出行", other_groups)
        self.assertIn("知识与职场", other_groups)
        self.assertIn("综合与未归类", other_groups)
        self.assertEqual(pre["category_tree"]["other"]["groups"][-1]["name"], "综合与未归类")
        # 零宽字符已清洗合并，作者甲共 3 条（AI 1 / 其他 2）排第 1
        authors = pre["category_tree"]["authors"]
        self.assertEqual(authors["total_authors"], 23)
        self.assertEqual(len(authors["top"]), 20)
        self.assertEqual(authors["top"][0]["name"], "作者甲")
        self.assertEqual(authors["top"][0]["count"], 3)
        self.assertEqual(authors["top"][0]["ai"], 1)
        self.assertEqual(authors["top"][0]["other"], 2)

    def test_gaps_payload(self):
        c = bare_controller()
        c.gaps = [
            {"序号": "001", "作品ID": "2001", "标题": "标题甲",
             "原因": "语音转写、百字介绍", "作品链接": "https://example.com/2001"},
            {"序号": "002", "标题": "", "原因": "概念标引"},
        ]
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "transcribe_videos.py"), "w", encoding="utf-8") as f:
                f.write("#")
            with mock.patch.object(web_ui.config, "load", return_value={"project_dir": td}):
                out = c.gaps_payload()
            self.assertTrue(out["ok"])
            self.assertEqual(out["count"], 2)
            self.assertIn("[001] 标题甲", out["text"])
            self.assertIn("缺：语音转写、百字介绍", out["text"])
            self.assertIn("（无标题）", out["text"])
            self.assertTrue(out["has_tr"])
            self.assertEqual(out["tr_count"], 1)
            self.assertTrue(out["ai_prompt"])
            self.assertFalse(out["tr_busy"])
        with mock.patch.object(web_ui.config, "load", return_value={"project_dir": ""}):
            out2 = bare_controller().gaps_payload()
        self.assertEqual((out2["count"], out2["text"], out2["ai_prompt"], out2["has_tr"]),
                         (0, "", "", False))

    def test_settings_load_save_with_isolated_paths(self):
        with tempfile.TemporaryDirectory() as td:
            env = {
                "DYSYNC_SETTINGS": os.path.join(td, "settings.json"),
                "DYSYNC_PREFS": os.path.join(td, "prefs.json"),
                "DYSYNC_HOMEPAGE_STATE": os.path.join(td, "hp_state.json"),
            }
            with mock.patch.dict(os.environ, env):
                c = bare_controller()
                with mock.patch.object(web_ui.detect, "find_obsidian", return_value=""), \
                        mock.patch.object(web_ui.engine, "status",
                                          return_value={"kb_stats": {"total": 3}}):
                    info = c.settings_load()
                self.assertTrue(info["ok"])
                self.assertEqual(info["project_dir"], "")
                self.assertEqual(info["kb_stats"], {"total": 3})
                self.assertFalse(info["obsidian_installed"])

                FakeThread.started = []
                with mock.patch.object(web_ui.threading, "Thread", FakeThread):
                    r = c.settings_save({
                        "project_dir": "", "kb_dir": "", "kb_enabled": False,
                        "auto_refresh_on_start": False,
                        "hp_enabled": True, "hp_auto_sync": False,
                        "hp_cookie_file": "  c.txt ", "hp_relogin_script": "r.py",
                    })
                self.assertEqual(r, {"ok": True})
                with open(env["DYSYNC_SETTINGS"], encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertFalse(saved["kb_enabled"])
                self.assertFalse(saved["auto_refresh_on_start"])
                hp = saved["homepage_monitor"]
                self.assertTrue(hp["enabled"])
                self.assertFalse(hp["auto_sync_on_start"])
                self.assertEqual(hp["cookie_file"], "c.txt")
                self.assertEqual(len(FakeThread.started), 1)

    def test_homepage_target_crud_and_validation(self):
        with tempfile.TemporaryDirectory() as td:
            env = {
                "DYSYNC_SETTINGS": os.path.join(td, "settings.json"),
                "DYSYNC_PREFS": os.path.join(td, "prefs.json"),
                "DYSYNC_HOMEPAGE_STATE": os.path.join(td, "hp_state.json"),
            }
            with mock.patch.dict(os.environ, env):
                c = bare_controller()
                self.assertEqual(c.homepage_save_target({}),
                                 {"ok": False, "error": "请填写目标名称和主页链接"})
                self.assertEqual(
                    c.homepage_save_target({"id": "blogger-a", "name": "博主甲"}),
                    {"ok": False, "error": "请填写抖音主页链接"})
                self.assertEqual(
                    c.homepage_save_target({"id": "blogger-a", "name": "博主甲",
                                            "url": "https://v.douyin.com/a/"}),
                    {"ok": False, "error": "请选择输出目录"})

                r = c.homepage_save_target({
                    "id": "blogger-a", "name": "博主甲",
                    "url": "看 https://v.douyin.com/a/ 复制",
                    "dest": "D:/d", "schedule": "daily",
                })
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["target"]["id"], "blogger-a")
                self.assertEqual(r["homepage"]["target_count"], 1)

                # 同 id 更新（缺 script 时沿用旧脚本）
                r2 = c.homepage_save_target({
                    "id": "blogger-a", "name": "博主甲改",
                    "url": "https://v.douyin.com/a/", "dest": "D:/d1",
                    "script": "old.py", "schedule": "weekly",
                })
                self.assertTrue(r2["ok"])
                r3 = c.homepage_save_target({
                    "id": "blogger-a", "name": "博主甲改",
                    "url": "https://v.douyin.com/a/", "dest": "D:/d1",
                })
                self.assertEqual(r3["target"]["script"], "old.py")
                self.assertEqual(r3["homepage"]["target_count"], 1)

                t = c.homepage_toggle_target("blogger-a", False)
                self.assertTrue(t["ok"])
                self.assertFalse(t["homepage"]["targets"][0]["enabled"])
                self.assertEqual(c.homepage_toggle_target("missing", True),
                                 {"ok": False, "error": "找不到目标"})

                d = c.homepage_delete_target("missing")
                self.assertEqual(d, {"ok": False, "error": "找不到目标"})
                d2 = c.homepage_delete_target("blogger-a")
                self.assertTrue(d2["ok"])
                self.assertEqual(d2["homepage"]["target_count"], 0)

    def test_start_homepage_sync_guard_paths(self):
        c = bare_controller()
        c.hp_busy = True
        self.assertEqual(c.start_homepage_sync(auto=True),
                         {"ok": False, "error": "主页日更正在巡检中"})
        c.hp_busy = False
        c.busy = True
        self.assertEqual(c.start_homepage_sync(),
                         {"ok": False, "error": "收藏同步正在运行，请稍后再试"})
        c.busy = False
        cfg = {"homepage_monitor": {"enabled": False, "targets": []}}
        with mock.patch.object(web_ui.config, "load", return_value=cfg):
            self.assertEqual(c.start_homepage_sync(auto=True),
                             {"ok": False, "error": "主页日更未启用"})
            self.assertEqual(c.start_homepage_sync(),
                             {"ok": False, "error": "暂无启用的追踪目标"})
            self.assertEqual(c.start_homepage_sync(target_id="nope"),
                             {"ok": False, "error": "找不到目标"})

        cfg2 = {"homepage_monitor": {"enabled": True, "targets": [
            {"id": "t1", "name": "目标一", "enabled": True, "schedule": "daily"}]}}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
                os.environ, {"DYSYNC_HOMEPAGE_STATE": os.path.join(td, "hp.json")}), \
                mock.patch.object(web_ui.config, "load", return_value=cfg2):
            # 冷却期内：自动巡检直接跳过，不起线程
            import homepage_monitor as hm
            hm.save_state({"targets": {"t1": {"ok": True, "finished_at": hm._now_str()}}})
            r = c.start_homepage_sync(auto=True, only_due=True)
            self.assertEqual(r, {"ok": True, "skipped": True})
            self.assertIn("冷却期", c.hp_progress_text)
            self.assertFalse(c.hp_busy)
        self.assertEqual(c.homepage_state()["busy"], False)
        self.assertTrue(c.stop_homepage_sync()["ok"])


class WebHttpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ui_root = self._tmp.name
        for rel, text in (("index.html", "<html><head><title>t</title></head><body>hi</body></html>"),
                          ("style.css", "body{color:#fff}"),
                          ("app.js", "console.log(1);")):
            with open(os.path.join(self.ui_root, rel), "w", encoding="utf-8") as f:
                f.write(text)
        calls = []

        class Stub:
            last_batch = ""
            report = {}

            def snapshot(self):
                return {"ok": True, "app": "stub"}

            def gaps_payload(self):
                return {"ok": True, "count": 0}

            def settings_load(self):
                return {"ok": True, "settings": 1}

            def homepage_state(self):
                return {"enabled": False}

            def check_range(self, frm, to, categories=None, keyword=None):
                calls.append(("range", frm, to))
                return {"ok": False, "error": "日期格式：YYYY-MM-DD"}

            def start_sync(self, dest, frm, to, confirm_empty, incremental,
                           categories=None, keyword=""):
                calls.append(("sync", dest, frm, to, confirm_empty, incremental))
                return {"ok": False, "needs_confirm": True}

            def start_export(self, dest, frm, to, categories=None, keyword=""):
                calls.append(("export", dest, frm, to))
                return {"ok": True}

            def refresh_data(self, frm, to, categories=None, keyword=None):
                calls.append(("refresh", frm, to))
                return {"ok": True}

            def start_retry(self):
                return {"ok": False, "error": "没有可续跑的批次"}

            def stop(self):
                return {"ok": True, "stopped": True}

            def start_transcribe(self):
                return {"ok": False, "error": "没有可转写的缺失视频"}

            def settings_save(self, data):
                calls.append(("settings_save", data.get("project_dir")))
                return {"ok": True}

            def refresh_cookie(self, project):
                calls.append(("refresh_cookie", project))
                return {"ok": False, "error": "请先配置正确的项目目录与 .venv 解释器"}

            def homepage_refresh(self):
                return {"target_count": 0}

            def start_homepage_sync(self, target_id, auto, only_due):
                calls.append(("hp_run", target_id, auto, only_due))
                return {"ok": False, "error": "暂无启用的追踪目标"}

            def stop_homepage_sync(self):
                return {"ok": True}

            def homepage_save_target(self, data):
                return {"ok": False, "error": "请填写目标名称和主页链接"}

            def homepage_toggle_target(self, tid, enabled):
                calls.append(("hp_toggle", tid, enabled))
                return {"ok": True}

            def homepage_delete_target(self, tid):
                calls.append(("hp_delete", tid))
                return {"ok": True}

            def homepage_relogin(self):
                return {"ok": True}

            def report_payload(self):
                rep = self.report
                if not rep and self.last_batch:
                    rep = web_ui.kbreport.load(self.last_batch) or {}
                md = web_ui.kbreport.render_md(rep) if rep else ""
                return {"ok": bool(rep), "report": rep or {}, "markdown": md,
                        "live": {"gap_count": 0, "total": 0, "ai": 0, "stale_vs_report": False}}

        self.stub = Stub()
        self.calls = calls
        handler = type("BoundHandler", (web_ui._Handler,), {
            "controller": self.stub,
            "token": "dy-tok",
            "ui_root": self.ui_root,
        })
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(2)
        self._tmp.cleanup()

    def request(self, method, path, body=None, token=None):
        headers = {}
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        if token is not None:
            headers["X-Auth-Token"] = token
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def test_get_routes_and_auth(self):
        code, _, raw = self.request("GET", "/api/state")
        self.assertEqual(code, 403)
        self.assertEqual(json.loads(raw.decode("utf-8")),
                         {"ok": False, "error": "unauthorized"})
        code, _, raw = self.request("GET", "/api/state", token="dy-tok")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "app": "stub"})
        code, _, raw = self.request("GET", "/api/gaps", token="dy-tok")
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "count": 0})
        code, _, raw = self.request("GET", "/api/settings/status", token="dy-tok")
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "settings": 1})
        code, _, raw = self.request("GET", "/api/homepage/state", token="dy-tok")
        self.assertEqual(json.loads(raw.decode("utf-8")), {"enabled": False})
        code, _, raw = self.request("GET", "/api/report", token="dy-tok")
        self.assertEqual(json.loads(raw.decode("utf-8")),
                         {"ok": False, "report": {}, "markdown": "",
                          "live": {"gap_count": 0, "total": 0, "ai": 0, "stale_vs_report": False}})
        code, _, raw = self.request("GET", "/api/nope", token="dy-tok")
        self.assertEqual(code, 404)

    def test_post_routes(self):
        code, _, _ = self.request("POST", "/api/stop", body={})
        self.assertEqual(code, 403)
        code, _, raw = self.request("POST", "/api/range-check", token="dy-tok",
                                    body={"frm": "x", "to": "y"})
        self.assertEqual(json.loads(raw.decode("utf-8"))["ok"], False)
        self.assertEqual(self.calls[-1], ("range", "x", "y"))

        code, _, raw = self.request("POST", "/api/sync", token="dy-tok",
                                    body={"dest": "D:/o", "frm": "2026-01-01", "to": "",
                                          "confirm_empty": True, "incremental": True})
        self.assertTrue(json.loads(raw.decode("utf-8"))["needs_confirm"])
        self.assertEqual(self.calls[-1],
                         ("sync", "D:/o", "2026-01-01", "", True, True))

        code, _, raw = self.request("POST", "/api/export", token="dy-tok",
                                    body={"dest": "D:/o", "frm": "", "to": ""})
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True})
        self.assertEqual(self.calls[-1], ("export", "D:/o", "", ""))

        code, _, raw = self.request("POST", "/api/stop", token="dy-tok", body={})
        self.assertTrue(json.loads(raw.decode("utf-8"))["stopped"])
        code, _, raw = self.request("POST", "/api/transcribe", token="dy-tok", body={})
        self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])
        code, _, raw = self.request("POST", "/api/settings/save", token="dy-tok",
                                    body={"project_dir": "D:/p"})
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        self.assertEqual(self.calls[-1], ("settings_save", "D:/p"))

        code, _, raw = self.request("POST", "/api/homepage/target/toggle", token="dy-tok",
                                    body={"id": "t1", "enabled": True})
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        self.assertEqual(self.calls[-1], ("hp_toggle", "t1", True))
        code, _, raw = self.request("POST", "/api/homepage/target/save", token="dy-tok",
                                    body={})
        self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])
        code, _, raw = self.request("POST", "/api/homepage/open-folder", token="dy-tok",
                                    body={"dest": os.path.join(self._tmp.name, "missing")})
        self.assertEqual(json.loads(raw.decode("utf-8")),
                         {"ok": False, "error": "目录不存在"})
        code, _, raw = self.request("POST", "/api/open-folder", token="dy-tok", body={})
        self.assertEqual(json.loads(raw.decode("utf-8")),
                         {"ok": False, "error": "目录不存在"})
        code, _, raw = self.request("POST", "/api/settings/refresh-cookie", token="dy-tok",
                                    body={"project_dir": ""})
        self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])
        code, _, raw = self.request("POST", "/api/nope", token="dy-tok", body={})
        self.assertEqual(code, 404)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "not found")
        # 非法 JSON 按空对象处理
        code, _, raw = self.request("POST", "/api/sync", token="dy-tok", body=b"{bad")
        self.assertEqual(code, 200)
        self.assertEqual(self.calls[-1][0], "sync")

    def test_static_and_report_routes(self):
        code, _, _ = self.request("POST", "/index.html", body={})
        self.assertEqual(code, 404)
        code, headers, raw = self.request("GET", "/index.html")
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        text = raw.decode("utf-8")
        self.assertIn("window.__APP_TOKEN__", text)
        self.assertIn('"dy-tok"', text)
        code, headers, _ = self.request("GET", "/style.css")
        self.assertEqual(code, 200)
        self.assertIn("text/css", headers.get("Content-Type", ""))
        code, headers, _ = self.request("GET", "/app.js")
        self.assertEqual(code, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        code, _, _ = self.request("GET", "/missing.css")
        self.assertEqual(code, 404)
        code, _, _ = self.request("GET", "/../outside.txt")
        self.assertEqual(code, 403)

        self.stub.report = {"version": "9.9.9", "generated_at": "t",
                            "account": {"nickname": "n"}, "scope": {},
                            "rows": [{"环节": "身份校验", "结果": "通过", "状态": "ok"}]}
        code, _, raw = self.request("GET", "/api/report", token="dy-tok")
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertIn("# 入库报告", data["markdown"])


class FakeStdout:
    def __init__(self):
        self.buffer = io.BytesIO()


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self._old_stdout = mcp_server.sys.stdout
        self._old_mode = mcp_server._FRAME_MODE
        self._old_exit = mcp_server._EXIT
        mcp_server._EXIT = False
        mcp_server._FRAME_MODE = "line"
        self.fake = FakeStdout()
        mcp_server.sys.stdout = self.fake

    def tearDown(self):
        mcp_server.sys.stdout = self._old_stdout
        mcp_server._FRAME_MODE = self._old_mode
        mcp_server._EXIT = self._old_exit

    def output(self):
        raw = self.fake.buffer.getvalue()
        self.fake.buffer = io.BytesIO()
        return raw

    def parse_lines(self, raw):
        return [json.loads(line) for line in raw.decode("ascii").splitlines() if line]

    def test_send_frames_are_ascii(self):
        mcp_server._send({"jsonrpc": "2.0", "id": 1, "result": {"中文": "值"}})
        raw = self.output()
        self.assertTrue(raw.endswith(b"\n"))
        raw.decode("ascii")
        self.assertIn(b"\\u4e2d\\u6587", raw)
        mcp_server._FRAME_MODE = "lsp"
        mcp_server._send({"jsonrpc": "2.0", "id": 2, "result": {}})
        raw = self.output()
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"Content-Length: "))
        self.assertEqual(int(head.split(b":", 1)[1]), len(body))

    def test_initialize_tools_list_and_handshake(self):
        mcp_server._handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26"}})
        res = self.parse_lines(self.output())[0]["result"]
        self.assertEqual(res["protocolVersion"], "2025-03-26")
        self.assertEqual(res["serverInfo"]["name"], mcp_server.MCP_SERVER_NAME)
        self.assertEqual(res["serverInfo"]["version"], mcp_server.VERSION)
        self.assertTrue(res["instructions"])

        mcp_server._handle({"jsonrpc": "2.0", "id": 2, "method": "initialize"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"]["protocolVersion"],
                         mcp_server.PROTOCOL_FALLBACK)

        mcp_server._handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = self.parse_lines(self.output())[0]["result"]["tools"]
        names = sorted(t["name"] for t in tools)
        self.assertEqual(names, ["dy_export", "dy_preflight", "dy_report",
                                 "dy_retry", "dy_status", "dy_sync"])
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertIn("description", t)

        mcp_server._handle({"jsonrpc": "2.0", "id": 4, "method": "ping"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {})
        mcp_server._handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(self.output(), b"")
        mcp_server._handle({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {"prompts": []})
        mcp_server._handle({"jsonrpc": "2.0", "id": 6, "method": "resources/read"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {"contents": []})
        mcp_server._handle({"jsonrpc": "2.0", "id": 7, "method": "no/such"})
        self.assertEqual(self.parse_lines(self.output())[0]["error"]["code"], -32601)
        mcp_server._handle({"jsonrpc": "2.0", "id": 8, "method": "shutdown"})
        self.assertTrue(mcp_server._EXIT)
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {})

    def test_dispatch_errors_and_batches(self):
        mcp_server._dispatch("{bad")
        self.assertEqual(self.parse_lines(self.output())[0]["error"]["code"], -32700)
        mcp_server._dispatch("123")
        self.assertEqual(self.parse_lines(self.output())[0]["error"]["code"], -32600)
        mcp_server._dispatch(json.dumps([
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]))
        self.assertEqual([x["id"] for x in self.parse_lines(self.output())], [1, 2])

    def test_call_tool_guards_and_validation(self):
        res = mcp_server._call_tool("dy_status", ["not", "dict"])
        self.assertTrue(res["isError"])
        self.assertIn("arguments 必须是对象",
                      json.loads(res["content"][0]["text"])["error"])

        res = mcp_server._call_tool("nope", {})
        self.assertTrue(res["isError"])
        self.assertIn("未知工具", json.loads(res["content"][0]["text"])["error"])

        for name in ("dy_export", "dy_sync"):
            res = mcp_server._call_tool(name, {})
            self.assertTrue(res["isError"], name)
            self.assertIn("缺少 dest", json.loads(res["content"][0]["text"])["error"])

        res = mcp_server._call_tool("dy_preflight", {"from": "2026/01/01", "to": "2026-01-02"})
        self.assertTrue(res["isError"])
        self.assertIn("YYYY-MM-DD", json.loads(res["content"][0]["text"])["error"])

        with tempfile.TemporaryDirectory() as td:
            res = mcp_server._call_tool("dy_retry", {"batch_path": td})
            self.assertTrue(res["isError"])
            self.assertIn("无法续跑", json.loads(res["content"][0]["text"])["error"])
            res = mcp_server._call_tool("dy_report", {"batch_path": td})
            self.assertTrue(res["isError"])
            self.assertEqual(json.loads(res["content"][0]["text"])["error"],
                             "批次里没有入库报告")

    def test_tools_call_dispatch_and_elapsed(self):
        with mock.patch.object(mcp_server.engine, "status",
                               lambda project_dir=None: {"ok": True, "ready": False}):
            mcp_server._handle({"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                                "params": {"name": "dy_status", "arguments": {}}})
        resp = self.parse_lines(self.output())[0]
        self.assertEqual(resp["id"], 11)
        self.assertFalse(resp["result"]["isError"])
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(body["ok"])
        self.assertIsInstance(body["elapsed_ms"], int)

        sync_mock = mock.MagicMock(return_value={"ok": True, "echo": "sync"})
        with mock.patch.object(mcp_server.engine, "sync", sync_mock):
            mcp_server._handle({"jsonrpc": "2.0", "id": 12, "method": "tools/call",
                                "params": {"name": "dy_sync",
                                           "arguments": {"dest": "D:/o",
                                                         "incremental": True}}})
        resp = self.parse_lines(self.output())[0]
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(body["ok"])
        self.assertEqual(body["echo"], "sync")
        # sync 参数透传：dest / from / to / on_event=on_progress=None / cancel=None / project_dir / True / incremental
        args = sync_mock.call_args.args
        self.assertEqual(args[0], "D:/o")
        self.assertEqual(args[6], None)
        self.assertEqual(args[7], True)
        self.assertEqual(args[8], True)

        with mock.patch.object(mcp_server, "_call_tool", side_effect=RuntimeError("炸了")), \
                mock.patch.object(mcp_server.sys, "stderr", io.StringIO()):
            mcp_server._handle({"jsonrpc": "2.0", "id": 13, "method": "tools/call",
                                "params": {"name": "dy_status", "arguments": {}}})
        resp = self.parse_lines(self.output())[0]
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("炸了", resp["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()

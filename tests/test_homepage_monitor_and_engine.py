# -*- coding: utf-8 -*-
"""主页日更监控、引擎纯逻辑、配置与探测的离线单测。

全部使用合成数据、临时目录与假状态文件；不联网、不启动下载、不碰真实项目目录。
"""
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import config  # noqa: E402
import detect  # noqa: E402
import engine  # noqa: E402
import homepage_monitor as hm  # noqa: E402


def write_bytes(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class HomepageScheduleTests(unittest.TestCase):
    def test_parse_dt_and_sec_uid(self):
        self.assertIsNone(hm._parse_dt(""))
        self.assertIsNone(hm._parse_dt("not-a-date"))
        self.assertEqual(hm._parse_dt("2026-11-09 10:20:30"),
                         dt.datetime(2026, 11, 9, 10, 20, 30))
        self.assertEqual(hm._parse_dt("2026-11-09"), dt.datetime(2026, 11, 9))
        self.assertEqual(hm._extract_sec_uid("/user/AbCdEfGhIjKlMnOpQrStUvWx/"),
                         "AbCdEfGhIjKlMnOpQrStUvWx")
        self.assertEqual(hm._extract_sec_uid("https://v.douyin.com/abc/"), "")
        self.assertEqual(hm._extract_sec_uid(None), "")

    def test_cooldown_hours_matrix(self):
        self.assertEqual(hm.cooldown_hours({"schedule": "manual"}, {}), (None, "仅手动"))
        self.assertEqual(hm.cooldown_hours({"schedule": "daily"}, {}), (18, "每天"))
        self.assertEqual(hm.cooldown_hours({"schedule": "3d"}, {}), (66, "每3天"))
        self.assertEqual(hm.cooldown_hours({"schedule": "weekly"}, {}), (162, "每周"))
        self.assertEqual(hm.cooldown_hours({"schedule": "weird"}, {}), (0, "首次补齐"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": False}), (0, "首次补齐"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": True, "no_new_streak": 0}),
                         (18, "自动·每天"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": True, "no_new_streak": 1}),
                         (18, "自动·每天"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": True, "no_new_streak": 2}),
                         (66, "自动·每3天"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": True, "no_new_streak": 3}),
                         (66, "自动·每3天"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": True, "no_new_streak": 4}),
                         (162, "自动·每周"))
        self.assertEqual(hm.cooldown_hours({}, {"ok": True, "no_new_streak": 9}),
                         (162, "自动·每周"))

    def test_due_info_boundaries(self):
        target = {"enabled": True, "schedule": "daily"}
        self.assertEqual(hm.compute_due_info({"enabled": False}, {}),
                         {"due": False, "interval_label": "已停用", "next_due_at": ""})
        self.assertEqual(hm.compute_due_info({"enabled": True, "schedule": "manual"}, {}),
                         {"due": False, "interval_label": "仅手动", "next_due_at": ""})
        first = hm.compute_due_info(target, {})
        self.assertTrue(first["due"])
        self.assertEqual(first["next_due_at"], "已到期")

        done = {"ok": True, "finished_at": "2026-11-09 06:00:00"}
        recent = hm.compute_due_info(target, done, now=dt.datetime(2026, 11, 9, 12, 0))
        self.assertFalse(recent["due"])
        self.assertEqual(recent["interval_label"], "每天")
        self.assertEqual(recent["next_due_at"], "11-10 00:00")

        exact = hm.compute_due_info(target, done, now=dt.datetime(2026, 11, 10, 0, 0))
        self.assertTrue(exact["due"])
        self.assertEqual(exact["next_due_at"], "已到期")

        bad_ts = hm.compute_due_info(target, {"ok": True, "finished_at": "bad"})
        self.assertTrue(bad_ts["due"])
        failed = hm.compute_due_info(target, {"ok": False, "finished_at": "2026-11-09 06:00:00"})
        self.assertTrue(failed["due"])

    def test_incremental_window_and_timestamp(self):
        self.assertEqual(hm._incremental_earliest({}), "")
        self.assertEqual(hm._incremental_earliest({"ok": False}), "")
        self.assertEqual(hm._incremental_earliest({"ok": True, "finished_at": "bad"}), "")
        self.assertEqual(hm._incremental_earliest(
            {"ok": True, "finished_at": "2026-11-09 10:00:00"}), "2026/11/06")
        self.assertEqual(hm._earliest_to_timestamp(""), 0)
        self.assertEqual(hm._earliest_to_timestamp("bad"), 0)
        want = int(dt.datetime(2026, 11, 6).timestamp())
        self.assertEqual(hm._earliest_to_timestamp("2026/11/06"), want)
        self.assertEqual(hm._earliest_to_timestamp("2026-11-06"), want)

    def test_marks_and_state_roundtrip(self):
        self.assertEqual(hm._safe_mark(" 你好 abc/def  "), "abc_def")
        self.assertEqual(hm._safe_mark(""), "target")
        self.assertEqual(hm._sanitize_mark("博主·名称"), "博主·名称")
        self.assertEqual(hm._sanitize_mark('a<b>:"c"/d\\e|f?g*h'), "a_b_c_d_e_f_g_h")
        self.assertEqual(hm._sanitize_mark(""), "")
        self.assertEqual(len(hm._sanitize_mark("长" * 60)), 48)

        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "state.json")
            with mock.patch.dict(os.environ, {"DYSYNC_HOMEPAGE_STATE": sp}):
                self.assertEqual(hm.state_path(), sp)
                self.assertEqual(hm.load_state(), {})
                hm.save_state({"targets": {"t1": {"ok": True}}, "last_run_id": "r1"})
                self.assertEqual(hm.load_state()["targets"]["t1"]["ok"], True)
                self.assertFalse(os.path.exists(sp + ".tmp"))
            with open(sp, "w", encoding="utf-8") as f:
                f.write("{broken")
            with mock.patch.dict(os.environ, {"DYSYNC_HOMEPAGE_STATE": sp}):
                self.assertEqual(hm.load_state(), {})
            with open(sp, "w", encoding="utf-8") as f:
                f.write("[1,2]")
            with mock.patch.dict(os.environ, {"DYSYNC_HOMEPAGE_STATE": sp}):
                self.assertEqual(hm.load_state(), {})


class HomepageFileTests(unittest.TestCase):
    def test_unique_dest_path_and_move_staged(self):
        with tempfile.TemporaryDirectory() as td:
            folder = os.path.join(td, "out")
            os.makedirs(folder)
            p1 = hm._unique_dest_path(folder, "a.mp4")
            self.assertEqual(p1, os.path.join(folder, "a.mp4"))
            write_bytes(p1)
            self.assertTrue(hm._unique_dest_path(folder, "a.mp4").endswith("a (2).mp4"))
            write_bytes(os.path.join(folder, "a (2).mp4"))
            self.assertTrue(hm._unique_dest_path(folder, "a.mp4").endswith("a (3).mp4"))

            stage = os.path.join(td, "stage")
            write_bytes(os.path.join(stage, "Data", "skip.dat"))
            write_bytes(os.path.join(stage, "sub", "v.mp4"), b"v")
            write_bytes(os.path.join(stage, "sub", "i.jpg"), b"i")
            write_bytes(os.path.join(stage, "other.txt"), b"t")
            dest = os.path.join(td, "dest")
            os.makedirs(os.path.join(dest, "视频作品"))
            moved = hm._move_staged_into_dest(stage, dest)
            self.assertEqual(sorted(moved),
                             ["other.txt", "sub/i.jpg".replace("sub/", "图文作品/"),
                              "sub/v.mp4".replace("sub/", "视频作品/")])
            self.assertTrue(os.path.isfile(os.path.join(dest, "视频作品", "v.mp4")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "图文作品", "i.jpg")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "other.txt")))
            self.assertFalse(os.path.exists(os.path.join(dest, "skip.dat")))

            # 目标无类型分目录时平铺归档
            dest2 = os.path.join(td, "dest2")
            stage2 = os.path.join(td, "stage2")
            write_bytes(os.path.join(stage2, "x.mp4"), b"x")
            moved2 = hm._move_staged_into_dest(stage2, dest2)
            self.assertEqual(moved2, ["x.mp4"])
            self.assertTrue(os.path.isfile(os.path.join(dest2, "x.mp4")))

            self.assertEqual(hm._move_staged_into_dest("", dest), [])
            self.assertEqual(hm._move_staged_into_dest(os.path.join(td, "missing"), dest), [])
            self.assertEqual(hm._move_staged_into_dest(stage, ""), [])

    def test_detect_target_subdir(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(hm._detect_target_subdir(os.path.join(td, "missing")), "")
            self.assertEqual(hm._detect_target_subdir(""), "")
            os.makedirs(os.path.join(td, "UID123456_发布作品"))
            os.makedirs(os.path.join(td, "UID999_其它_博主"))
            os.makedirs(os.path.join(td, "Data"))
            self.assertEqual(hm._detect_target_subdir(
                td, added_files=["UID123456_发布作品/1.mp4", "Data/2.mp4"]),
                "UID123456_发布作品")
            self.assertEqual(hm._detect_target_subdir(td, log_text="昵称 ID：123456，完成"),
                             "UID123456_发布作品")
            self.assertEqual(hm._detect_target_subdir(td, mark="博主",
                                                      name="其它"), "UID999_其它_博主")
            self.assertEqual(hm._detect_target_subdir(td), "")

    def test_seed_existing_aweme_ids(self):
        with tempfile.TemporaryDirectory() as td:
            project = os.path.join(td, "proj")
            dest = os.path.join(td, "dest")
            os.makedirs(os.path.join(project, "Volume"))
            write_bytes(os.path.join(dest, "sub", "7300000000000000001.mp4"))
            write_bytes(os.path.join(dest, "7300000000000000002.jpg"))
            db_path = os.path.join(project, "Volume", "DouK-Downloader.db")
            con = sqlite3.connect(db_path)
            try:
                con.execute("CREATE TABLE download_data (ID TEXT PRIMARY KEY)")
                con.execute("INSERT INTO download_data (ID) VALUES (?)",
                            ("7300000000000000002",))
                con.commit()
            finally:
                con.close()
            self.assertEqual(hm.seed_existing_aweme_ids(project, dest), 1)
            # 再跑一次幂等
            self.assertEqual(hm.seed_existing_aweme_ids(project, dest), 0)
            con = sqlite3.connect(db_path)
            try:
                ids = {r[0] for r in con.execute("SELECT ID FROM download_data").fetchall()}
            finally:
                con.close()
            self.assertEqual(ids, {"7300000000000000001", "7300000000000000002"})

            self.assertEqual(hm.seed_existing_aweme_ids("", dest), 0)
            self.assertEqual(hm.seed_existing_aweme_ids(project, os.path.join(td, "nope")), 0)
            empty_project = os.path.join(td, "proj2")
            os.makedirs(os.path.join(empty_project, "Volume"))
            self.assertEqual(hm.seed_existing_aweme_ids(empty_project, dest), 0)

    def test_cookie_paths_files_snapshot_and_atomic(self):
        with tempfile.TemporaryDirectory() as td:
            project = os.path.join(td, "proj")
            os.makedirs(project)
            self.assertEqual(hm.resolve_cookie_path(project, ""), "")
            self.assertEqual(hm.resolve_cookie_path("", "rel.txt"), "")
            self.assertEqual(hm.resolve_cookie_path(project, "Volume/c.txt"),
                             os.path.normpath(os.path.join(project, "Volume", "c.txt")))
            abs_cookie = os.path.join(td, "abs.txt")
            write_text(abs_cookie, "x")
            self.assertEqual(hm.resolve_cookie_path(project, abs_cookie),
                             os.path.normpath(abs_cookie))

            write_text(os.path.join(project, "refresh.py"), "print(1)")
            self.assertEqual(hm.resolve_relogin_script(project, "refresh.py"),
                             os.path.normpath(os.path.join(project, "refresh.py")))
            self.assertEqual(hm.resolve_relogin_script(project, "missing.py"), "")
            self.assertEqual(hm.resolve_relogin_script(project, abs_cookie),
                             os.path.normpath(abs_cookie))
            self.assertEqual(hm.resolve_relogin_script(project, ""), "")

            self.assertEqual(hm._read_cookie_nonempty(""), "")
            self.assertEqual(hm._read_cookie_nonempty(os.path.join(td, "none")), "")
            cookie_file = os.path.join(td, "cookie.txt")
            write_text(cookie_file, "  abc=1 \n")
            self.assertEqual(hm._read_cookie_nonempty(cookie_file), "abc=1")
            write_text(cookie_file, "   \n")
            self.assertEqual(hm._read_cookie_nonempty(cookie_file), "")

            dest = os.path.join(td, "dest")
            self.assertEqual(hm._snapshot_files(dest), set())
            self.assertEqual(hm._count_files(dest), 0)
            write_bytes(os.path.join(dest, "a", "1.mp4"))
            write_bytes(os.path.join(dest, "b.txt"))
            self.assertEqual(hm._snapshot_files(dest), {"a/1.mp4", "b.txt"})
            self.assertEqual(hm._count_files(dest), 2)

            target = os.path.join(td, "atomic.bin")
            hm._atomic_write_bytes(target, b"hello")
            hm._atomic_write_bytes(target, b"world")
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"world")
            self.assertFalse(os.path.exists(target + ".hp_tmp"))

            # 备份存在且配置也存在时不做任何自动覆盖
            hm._recover_backup_if_needed(target, os.path.join(td, "bak"))
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"world")

    def test_legacy_output_streak_and_hook_skip(self):
        self.assertEqual(hm._parse_legacy_output("DOWNLOAD_EXIT 0\nSETTINGS_RESTORED\n"),
                         (0, True))
        self.assertEqual(hm._parse_legacy_output("DOWNLOAD_EXIT 3\n"), (3, False))
        self.assertEqual(hm._parse_legacy_output("DOWNLOAD_EXIT bad\n"), (None, False))
        self.assertEqual(hm._parse_legacy_output(""), (None, False))
        self.assertEqual(hm._parse_legacy_output(None), (None, False))

        self.assertEqual(hm._update_streak({"ok": True, "new_count": 2},
                                           {"no_new_streak": 3})["no_new_streak"], 0)
        self.assertEqual(hm._update_streak({"ok": True, "new_count": 0},
                                           {"no_new_streak": 3})["no_new_streak"], 4)
        self.assertEqual(hm._update_streak({"ok": True, "new_count": 0}, {})["no_new_streak"], 1)
        self.assertEqual(hm._update_streak({"ok": False, "new_count": 0},
                                           {"no_new_streak": 3})["no_new_streak"], 3)

        self.assertEqual(hm._run_post_sync_hook({}),
                         {"ran": False, "ok": True, "skipped": True})
        self.assertEqual(hm._run_post_sync_hook({"post_sync_hook": "/nonexistent/x.py"}),
                         {"ran": False, "ok": True, "skipped": True})
        if os.name == "nt":
            kw = hm._hidden_popen_kwargs()
            self.assertIn("creationflags", kw)
            self.assertIn("startupinfo", kw)


class HomepagePreflightTests(unittest.TestCase):
    """主页日更预检（refresh_counts / run_all 的只读边界）。"""

    def _cfg(self, td, hp_targets):
        return {
            "project_dir": "",
            "python": "",
            "homepage_monitor": config.normalize_homepage_monitor({
                "enabled": True,
                "targets": hp_targets,
            }),
        }

    def test_refresh_counts_readonly_and_empty_targets(self):
        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "state.json")
            with mock.patch.dict(os.environ, {"DYSYNC_HOMEPAGE_STATE": sp}):
                out = hm.refresh_counts(self._cfg(td, []))
                self.assertEqual(out["target_count"], 0)
                self.assertEqual(out["targets"], [])
                self.assertEqual(out["total_files"], 0)
                self.assertFalse(out["any_error"])
                self.assertEqual(out["due_count"], 0)
                self.assertEqual(out["enabled_count"], 0)
                self.assertEqual(out["lock_holder"], "")

    def test_refresh_counts_aggregates_and_ignores_stale_new(self):
        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "state.json")
            dest1 = os.path.join(td, "dest1")
            dest2 = os.path.join(td, "dest2")
            write_bytes(os.path.join(dest1, "UID777_发布作品", "a.mp4"))
            write_bytes(os.path.join(dest1, "UID777_发布作品", "b.jpg"))
            write_bytes(os.path.join(dest1, "top.txt"))
            write_bytes(os.path.join(dest2, "x.mp4"))
            with mock.patch.dict(os.environ, {"DYSYNC_HOMEPAGE_STATE": sp}):
                hm.save_state({
                    "last_run_id": "run-A",
                    "last_run_at": "2026-11-09 10:00:00",
                    "targets": {
                        "t1": {"ok": True, "run_id": "run-A", "new_count": 2,
                               "finished_at": "2026-11-09 10:00:00",
                               "new_files": ["UID777_发布作品/a.mp4"]},
                        "t2": {"ok": True, "run_id": "run-OLD", "new_count": 9,
                               "finished_at": "2026-11-01 10:00:00"},
                        "t3": {"ok": False, "run_id": "run-A", "new_count": 0,
                               "finished_at": "2026-11-09 10:00:00"},
                    },
                })
                cfg = self._cfg(td, [
                    {"id": "t1", "name": "目标一", "url": "https://v.douyin.com/a/",
                     "dest": dest1, "schedule": "daily"},
                    {"id": "t2", "name": "目标二", "dest": dest2, "schedule": "manual"},
                    {"id": "t3", "name": "目标三", "dest": os.path.join(td, "missing"),
                     "schedule": "auto", "enabled": False},
                ])
                out = hm.refresh_counts(cfg)
            self.assertEqual(out["target_count"], 3)
            self.assertEqual(out["enabled_count"], 2)
            self.assertTrue(out["any_error"])
            self.assertEqual(out["total_files"], 4)   # 两个存在的 dest 去重计数
            self.assertEqual(out["total_new"], 2)    # 只有本轮 run-A 内成功目标的新增被计入
            t1, t2, t3 = out["targets"]
            self.assertEqual(t1["current_new_count"], 2)
            self.assertTrue(t1["due"])               # 按当前时间已过 18 小时
            self.assertEqual(t1["subdir"], "UID777_发布作品")
            self.assertEqual(t1["file_count"], 2)
            self.assertEqual(t2["current_new_count"], 0)
            self.assertFalse(t2["due"])
            self.assertEqual(t2["interval_label"], "仅手动")
            self.assertFalse(t3["due"])
            self.assertEqual(t3["interval_label"], "已停用")
            self.assertFalse(t3["dest_exists"])

    def test_run_all_fast_returns_without_spawning(self):
        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "state.json")
            with mock.patch.dict(os.environ, {"DYSYNC_HOMEPAGE_STATE": sp}):
                # 未配置项目目录
                r0 = hm.run_all({"project_dir": "", "homepage_monitor": {
                    "targets": []}}, )
                self.assertFalse(r0["ok"])
                self.assertEqual(r0["error_code"], "path")

                project = os.path.join(td, "proj")
                os.makedirs(project)
                # 无可用目标：直接跳过，不碰锁与子进程
                r1 = hm.run_all({"project_dir": project,
                                 "homepage_monitor": {"targets": []}})
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["skipped"])
                self.assertEqual(r1["results"], [])
                self.assertEqual(r1["new_total"], 0)

                # 指定不存在的目标
                r2 = hm.run_all({"project_dir": project,
                                 "homepage_monitor": {"targets": []}},
                                target_id="nope")
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["error_code"], "path")
                self.assertIn("找不到目标", r2["error"])

                # 只有到期才跑：最近刚成功的目标在冷却期内 → 跳过
                cfg = {"project_dir": project, "homepage_monitor": {
                    "targets": [{"id": "t1", "name": "目标一", "enabled": True,
                                 "schedule": "daily", "dest": os.path.join(td, "d")}]}}
                hm.save_state({"targets": {
                    "t1": {"ok": True, "finished_at": hm._now_str(), "new_count": 0}}})
                r3 = hm.run_all(cfg, only_due=True)
                self.assertTrue(r3["ok"])
                self.assertTrue(r3["skipped"])
                self.assertIn("冷却期", r3["summary"])
                self.assertEqual(r3["results"], [])


class EngineLogicTests(unittest.TestCase):
    def test_parse_range_and_labels(self):
        self.assertEqual(engine.parse_range("", ""), (True, "", "", ""))
        self.assertEqual(engine.parse_range(None, None), (True, "", "", ""))
        self.assertEqual(engine.parse_range("2026-11-01", "2026-11-30"),
                         (True, "2026-11-01", "2026-11-30", ""))
        self.assertEqual(engine.parse_range("2026-11-30", "2026-11-30")[0], True)
        # V0.3.0 起契约支持单边日期（README「支持单侧或双侧」，批次名 _latest / earliest_）
        self.assertEqual(engine.parse_range("2026-11-01", ""),
                         (True, "2026-11-01", "", ""))
        self.assertEqual(engine.parse_range("", "2026-11-01"),
                         (True, "", "2026-11-01", ""))
        self.assertEqual(engine.parse_range(" 2026-11-01 ", None),
                         (True, "2026-11-01", "", ""))
        ok, _f, _t, err = engine.parse_range("2026/11/01", "")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", err)
        ok, _f, _t, err = engine.parse_range("", "2026/11/01")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", err)
        ok, _f, _t, err = engine.parse_range("2026/11/01", "2026-11-30")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", err)
        ok, _f, _t, err = engine.parse_range("2026-11-30", "2026-11-01")
        self.assertFalse(ok)
        self.assertIn("早于", err)

        self.assertEqual(engine.batch_label("", ""), "all")
        self.assertEqual(engine.batch_label("2026-11-01", "2026-11-30"),
                         "2026-11-01_2026-11-30")
        self.assertEqual(engine.batch_label("2026-11-01", ""),
                         "2026-11-01_latest")
        self.assertEqual(engine.batch_label("", "2026-11-30"),
                         "earliest_2026-11-30")
        self.assertEqual(engine.batch_label("2026-11-01", "", has_filter=True),
                         "2026-11-01_latest-filtered")
        self.assertEqual(engine.batch_label("", "2026-11-30", has_filter=True),
                         "earliest_2026-11-30-filtered")

    def test_unique_batch(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = engine._unique_batch(td, "2026-11-01_2026-11-30")
            self.assertTrue(os.path.basename(p1).startswith("export-2026-11-01_2026-11-30-"))
            self.assertFalse(os.path.exists(p1))
            os.makedirs(p1)
            p2 = engine._unique_batch(td, "2026-11-01_2026-11-30")
            self.assertNotEqual(p1, p2)
            self.assertFalse(os.path.exists(p2))

    def test_state_and_project_data_readers(self):
        with tempfile.TemporaryDirectory() as td:
            engine._write_state(td, {"ok": True, "phase": "done", "n": 3})
            self.assertEqual(engine.read_state(td), {"ok": True, "phase": "done", "n": 3})
            self.assertFalse(os.path.exists(os.path.join(td, engine.STATE_NAME + ".tmp")))
            self.assertEqual(engine.read_state(os.path.join(td, "missing")), {})
            sp = os.path.join(td, engine.STATE_NAME)
            if os.name == "nt":
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(sp, 0x80)
            with open(sp, "w", encoding="utf-8") as f:
                f.write("{broken")
            self.assertEqual(engine.read_state(td), {})

            project = os.path.join(td, "proj")
            with self.assertRaises(FileNotFoundError):
                engine.load_rows(project)
            write_text(os.path.join(project, "work", "rows_merged.json"), '{"not": "list"}')
            with self.assertRaises(ValueError):
                engine.load_rows(project)
            write_text(os.path.join(project, "work", "rows_merged.json"),
                       '[{"作品ID": "1"}]')
            self.assertEqual(engine.load_rows(project), [{"作品ID": "1"}])

            self.assertEqual(engine.load_concepts(project), {})
            write_text(os.path.join(project, "work", "concepts_merged.json"), '["x"]')
            self.assertEqual(engine.load_concepts(project), {})
            write_text(os.path.join(project, "work", "concepts_merged.json"), "{broken")
            self.assertEqual(engine.load_concepts(project), {})
            write_text(os.path.join(project, "work", "concepts_merged.json"),
                       '{"1": ["甲"]}')
            self.assertEqual(engine.load_concepts(project), {"1": ["甲"]})

    def test_atomic_writes_and_bad_raw_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "a", "x.txt")
            engine._atomic_write_text(p, "hello\n")
            with open(p, encoding="utf-8") as f:
                self.assertEqual(f.read(), "hello\n")
            engine._atomic_dump_json(p, {"k": "值"})
            self.assertEqual(read_json(p), {"k": "值"})

            project = os.path.join(td, "proj")
            raw = os.path.join(project, "output", "favorites_raw.json")
            backup = os.path.join(td, "backup.json")
            write_text(raw, "{bad raw")
            write_text(backup, '[{"aweme_id": "1"}]')
            restored, quarantined = engine._rollback_bad_raw(project, backup)
            self.assertTrue(restored)
            self.assertTrue(os.path.isfile(quarantined))
            self.assertTrue(os.path.basename(quarantined).startswith("wrong_account_snapshot_"))
            with open(quarantined, encoding="utf-8") as f:
                self.assertEqual(f.read(), "{bad raw")
            self.assertEqual(read_json(raw), [{"aweme_id": "1"}])

            restored2, quarantined2 = engine._rollback_bad_raw(project, "")
            self.assertFalse(restored2)
            self.assertTrue(os.path.isfile(quarantined2))
            self.assertFalse(os.path.exists(raw))

    def test_cleanup_orphans(self):
        with tempfile.TemporaryDirectory() as td:
            project = os.path.join(td, "proj")
            work = os.path.join(project, "work")
            write_text(os.path.join(work, "merged_ai.jsonl"),
                       '{"id": "1001", "x": 1}\n{"id": "1002", "x": 2}\n')
            write_text(os.path.join(work, "intros_100.json"),
                       json.dumps({"1001": "a", "1002": "b"}, ensure_ascii=False))
            write_text(os.path.join(work, "intro_meta.json"),
                       json.dumps({"1001": {}, "1003": {}}))
            write_text(os.path.join(work, "intro_pending.json"),
                       json.dumps({"1001": [], "1002": []}))
            write_text(os.path.join(work, "concepts_merged.json"),
                       json.dumps({"1001": ["甲"], "2002": ["乙"]}))
            write_text(os.path.join(work, "transcripts", "1001.txt"), "valid")
            write_text(os.path.join(work, "transcripts", "2002.txt"), "orphan")
            write_text(os.path.join(work, "transcripts", "readme.md"), "keep")

            self.assertEqual(engine.cleanup_orphans(project, []),
                             {"merged_ai": 0, "intros_100": 0, "intro_meta": 0,
                              "intro_pending": 0, "concepts_merged": 0,
                              "transcripts": 0, "total_cleaned": 0})
            self.assertEqual(engine.cleanup_orphans("", ["1001"])["total_cleaned"], 0)

            removed = engine.cleanup_orphans(project, ["1001"])
            self.assertEqual(removed["merged_ai"], 1)
            self.assertEqual(removed["intros_100"], 1)
            self.assertEqual(removed["intro_meta"], 1)
            self.assertEqual(removed["intro_pending"], 1)
            self.assertEqual(removed["concepts_merged"], 1)
            self.assertEqual(removed["transcripts"], 1)
            self.assertEqual(removed["total_cleaned"], 6)

            with open(os.path.join(work, "merged_ai.jsonl"), encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), '{"id": "1001", "x": 1}')
            self.assertEqual(read_json(os.path.join(work, "intros_100.json")),
                             {"1001": "a"})
            self.assertEqual(read_json(os.path.join(work, "concepts_merged.json")),
                             {"1001": ["甲"]})
            self.assertTrue(os.path.isfile(os.path.join(work, "transcripts", "1001.txt")))
            self.assertFalse(os.path.isfile(os.path.join(work, "transcripts", "2002.txt")))
            self.assertTrue(os.path.isfile(os.path.join(work, "transcripts", "readme.md")))

    def test_mutex_name_and_safe_call(self):
        n1 = engine._project_mutex_name("D:/work/proj", "client")
        n2 = engine._project_mutex_name("D:/work/proj/", "client")
        n3 = engine._project_mutex_name("D:/work/other", "client")
        self.assertTrue(n1.startswith("Local\\douyin-fav-sync.client."))
        self.assertEqual(n1, n2)
        self.assertEqual(len(n1.rsplit(".", 1)[1]), 12)
        self.assertNotEqual(n1, n3)
        self.assertIn(".weekly.", engine._project_mutex_name("D:/work/proj", "weekly"))

        self.assertEqual(engine.safe_call(lambda x: x + 1, 1), 2)
        r = engine.safe_call(lambda: 1 / 0)
        self.assertFalse(r["ok"])
        self.assertIn("ZeroDivisionError", r["error"])
        self.assertIn("trace", r)


class ConfigAndDetectTests(unittest.TestCase):
    def test_config_helpers(self):
        self.assertTrue(config._to_bool(True))
        self.assertFalse(config._to_bool(False))
        self.assertTrue(config._to_bool(1))
        self.assertFalse(config._to_bool(0))
        self.assertTrue(config._to_bool(" Yes "))
        self.assertFalse(config._to_bool("off"))
        self.assertFalse(config._to_bool(""))
        self.assertEqual(config._to_bool(None, True), True)

        self.assertEqual(config._safe_id(" 目标 A/B "), "A-B")
        self.assertEqual(len(config._safe_id("x" * 60)), 40)
        self.assertTrue(config._safe_id("").startswith("t-"))

        self.assertEqual(config._extract_url("https://v.douyin.com/abc/"),
                         "https://v.douyin.com/abc/")
        self.assertEqual(config._extract_url("看看 https://example.com/a 复制"),
                         "https://example.com/a")
        self.assertEqual(config._extract_url("https://example.com/a，"), "https://example.com/a")
        self.assertEqual(config._extract_url("纯文案无链接"), "纯文案无链接")
        self.assertEqual(config._extract_url(""), "")

    def test_normalize_target_and_homepage(self):
        self.assertIsNone(config.normalize_target(None))
        self.assertIsNone(config.normalize_target({}))
        t = config.normalize_target({
            "name": "博主甲", "url": "来看 https://v.douyin.com/x/ 哈哈",
            "mark": "博主甲", "script": " s.py ", "dest": " D:/d ",
            "schedule": "WEEKLY", "enabled": "false", "in_place": "1",
        })
        self.assertTrue(t["id"].startswith("t-"))
        self.assertEqual(t["name"], "博主甲")
        self.assertEqual(t["url"], "https://v.douyin.com/x/")
        self.assertEqual(t["script"], "s.py")
        self.assertEqual(t["dest"], "D:/d")
        self.assertEqual(t["schedule"], "weekly")
        self.assertFalse(t["enabled"])
        self.assertTrue(t["in_place"])
        bad = config.normalize_target({"id": "blogger-a", "name": "x", "schedule": "nope"})
        self.assertEqual(bad["id"], "blogger-a")
        self.assertEqual(bad["schedule"], "auto")
        self.assertTrue(bad["enabled"])
        self.assertFalse(bad["in_place"])

        self.assertEqual(config.normalize_homepage_monitor("not-dict"),
                         config.HOMEPAGE_DEFAULTS)
        hp = config.normalize_homepage_monitor({
            "enabled": "true", "auto_sync_on_start": "0",
            "cookie_file": "  c.txt ", "relogin_script": "  r.py ",
            "post_sync_hook": "  h.py ", "ignored": 1,
            "targets": [
                {"id": "same", "name": "一"},
                {"id": "same", "name": "二"},
                {"name": "", "url": "", "script": ""},
            ],
        })
        self.assertTrue(hp["enabled"])
        self.assertFalse(hp["auto_sync_on_start"])
        self.assertEqual(hp["cookie_file"], "c.txt")
        self.assertEqual(hp["relogin_script"], "r.py")
        self.assertEqual(hp["post_sync_hook"], "h.py")
        self.assertNotIn("ignored", hp)
        self.assertEqual([t["id"] for t in hp["targets"]], ["same", "same-2"])

    def test_config_load_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "settings.json")
            self.assertEqual(config.load(path), config.DEFAULTS)
            write_text(path, "[]")
            self.assertEqual(config.load(path), config.DEFAULTS)
            write_text(path, "{broken")
            self.assertEqual(config.load(path), config.DEFAULTS)

            saved = config.save({
                "project_dir": "D:/proj", "unknown": 1, "kb_enabled": "no",
                "auto_refresh_on_start": "yes",
                "homepage_monitor": {"enabled": True, "targets": [
                    {"name": "目标一", "url": "https://v.douyin.com/x/"}]},
            }, path)
            self.assertEqual(saved, path)
            data = read_json(path)
            self.assertNotIn("unknown", data)
            self.assertEqual(data["kb_enabled"], False)
            self.assertEqual(data["auto_refresh_on_start"], True)
            self.assertTrue(data["homepage_monitor"]["enabled"])
            self.assertEqual(data["homepage_monitor"]["targets"][0]["name"], "目标一")
            loaded = config.load(path)
            self.assertEqual(loaded["project_dir"], "D:/proj")
            self.assertFalse(loaded["kb_enabled"])
            self.assertTrue(loaded["homepage_monitor"]["enabled"])
            self.assertFalse(os.path.exists(path + ".tmp"))

    def test_detect_project_and_kb(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(detect._norm(""), "")
            self.assertFalse(detect.is_project_dir(""))
            self.assertFalse(detect.is_project_dir(td))
            write_text(os.path.join(td, detect.MARKER), "# marker")
            self.assertTrue(detect.is_project_dir(td))

            self.assertEqual(detect.venv_python(td), "")
            write_bytes(os.path.join(td, ".venv", "Scripts", "python.exe"))
            venv = detect.venv_python(td)
            self.assertTrue(venv.endswith(os.path.join(".venv", "Scripts", "python.exe")))
            self.assertEqual(detect.resolve_python(td, ""), venv)
            self.assertEqual(detect.resolve_python(td, os.path.join(td, "missing-python")),
                             venv)
            self.assertEqual(detect.resolve_python(td, venv), venv)

            self.assertEqual(detect.find_cookie_refresh_script(""), "")
            self.assertEqual(detect.find_cookie_refresh_script(td), "")
            write_text(os.path.join(td, "cdp_cookie_tieniu.py"), "#")
            self.assertTrue(detect.find_cookie_refresh_script(td).endswith("cdp_cookie_tieniu.py"))
            self.assertEqual(detect.find_transcribe_script(td), "")
            write_text(os.path.join(td, "transcribe_videos.py"), "#")
            self.assertTrue(detect.find_transcribe_script(td).endswith("transcribe_videos.py"))

            self.assertEqual(detect.read_project_settings(td)["error"],
                             "找不到 Volume/settings.json")
            write_text(os.path.join(td, "Volume", "settings.json"), '{"cookie": "' + "c" * 30 + '", "download": false}')
            info = detect.read_project_settings(td)
            self.assertTrue(info["exists"])
            self.assertTrue(info["has_cookie"])
            self.assertEqual(info["cookie_len"], 30)
            self.assertFalse(info["download"])
            self.assertNotIn("c" * 30, json.dumps(info))
            write_text(os.path.join(td, "Volume", "settings.json"), "{broken")
            self.assertIn("读取失败", detect.read_project_settings(td)["error"])

            self.assertEqual(detect.detect_kb_dir(td), "")
            write_text(os.path.join(td, "gen_obsidian.py"),
                       'from pathlib import Path\nKB = Path(r"D:/kb/direct")\n')
            self.assertEqual(detect.detect_kb_dir(td), os.path.normpath("D:/kb/direct"))
            write_text(os.path.join(td, "gen_obsidian.py"),
                       'VAULT = Path(r"D:/vault")\nKB = VAULT / "子库"\n')
            self.assertEqual(detect.detect_kb_dir(td),
                             os.path.normpath(os.path.join("D:/vault", "子库")))

            self.assertEqual(detect.kb_ready(""), (False, "知识库目录不存在"))
            kb = os.path.join(td, "kb")
            os.makedirs(kb)
            self.assertEqual(detect.kb_ready(kb), (False, "知识库缺少 00_入口.md"))
            write_text(os.path.join(kb, "00_入口.md"), "# 入口")
            self.assertEqual(detect.kb_ready(kb), (True, ""))

            self.assertEqual(detect.mask_sec_uid(""), "")
            self.assertEqual(detect.mask_sec_uid("短账号"), "短账号")
            self.assertEqual(detect.mask_sec_uid("0123456789abcdefXYZ"), "0123456789…fXYZ")


class EngineRangeAndStateExtraTests(unittest.TestCase):
    """engine 拆分后日期、状态读写与回调边界的纯离线补盲。"""

    def test_parse_range_leap_and_single_side_invalid(self):
        self.assertEqual(engine.parse_range("2028-02-29", ""),
                         (True, "2028-02-29", "", ""))
        ok, f_val, t_val, err = engine.parse_range("2026-02-29", "")
        self.assertFalse(ok)
        self.assertEqual((f_val, t_val), ("2026-02-29", ""))
        self.assertIn("YYYY-MM-DD", err)
        ok, _f, _t, err = engine.parse_range("2026-11-01", "2026-13-01")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", err)

    def test_batch_label_eight_combinations_matrix(self):
        cases = [
            ("", "", False, "all"),
            ("", "", True, "all-filtered"),
            ("2026-01-01", "2026-01-31", False, "2026-01-01_2026-01-31"),
            ("2026-01-01", "2026-01-31", True, "2026-01-01_2026-01-31-filtered"),
            ("2026-01-01", "", False, "2026-01-01_latest"),
            ("2026-01-01", "", True, "2026-01-01_latest-filtered"),
            ("", "2026-01-31", False, "earliest_2026-01-31"),
            ("", "2026-01-31", True, "earliest_2026-01-31-filtered"),
        ]
        for frm, to, hf, want in cases:
            with self.subTest(frm=frm, to=to, hf=hf):
                self.assertEqual(engine.batch_label(frm, to, hf), want)

    def test_project_mutex_name_blank_and_kind(self):
        self.assertEqual(engine._project_mutex_name("", "client"), "")
        self.assertEqual(engine._project_mutex_name("   ", "weekly"), "")
        a = engine._project_mutex_name(" D:/demo/./p ", "client")
        b = engine._project_mutex_name("D:/demo/p", "client")
        self.assertTrue(a and a == b)
        self.assertFalse(engine._mutex_open(""))

    def test_lock_status_priority_and_weekly_gate_patchable(self):
        with mock.patch.object(engine, "_mutex_open", side_effect=lambda n: ".weekly." in n):
            self.assertEqual(engine.lock_status("D:/proj"), "weekly")
            msg = engine._weekly_lock_check("D:/proj")
            self.assertIn("每周增量任务", msg)
        with mock.patch.object(engine, "_mutex_open", return_value=False):
            self.assertEqual(engine.lock_status("D:/proj"), "")
            self.assertEqual(engine._weekly_lock_check("D:/proj"), "")
        with mock.patch.object(engine, "_mutex_open", side_effect=lambda n: ".client." in n):
            self.assertEqual(engine.lock_status("D:/proj"), "client")

    def test_project_lock_reentrant_and_patch_weekly_pierces(self):
        if os.name != "nt":
            self.skipTest("命名互斥体仅 Windows 生效")
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(engine, "_weekly_lock_check", return_value="weekly 占用"):
                lk_blocked = engine.ProjectLock(td, "client")
                try:
                    self.assertEqual(lk_blocked.acquire(), "weekly 占用")
                    self.assertFalse(lk_blocked._owned)
                finally:
                    lk_blocked.release()
            with mock.patch.object(engine, "_weekly_lock_check", return_value=""):
                lk1 = engine.ProjectLock(td, "client")
                lk2 = engine.ProjectLock(td, "client")
                try:
                    self.assertEqual(lk1.acquire(), "")
                    self.assertTrue(lk1._owned)
                    self.assertIn("本程序已在跑", lk2.acquire())
                    lk1.release()
                    lk1.release()  # 幂等
                    self.assertNotIn(lk1.name, engine.ProjectLock._held)
                    self.assertEqual(lk2.acquire(), "")
                finally:
                    lk2.release()
                    lk1.release()
                self.assertNotIn(lk1.name, engine.ProjectLock._held)

    @unittest.skipIf(os.name != "nt", "CreateMutexW 分支仅 Windows")
    def test_project_lock_error_already_exists_closes_handle(self):
        fake_k32 = mock.Mock()
        fake_k32.CreateMutexW.return_value = 987654
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(engine, "_weekly_lock_check", return_value=""), \
                mock.patch.object(engine.ctypes, "WinDLL", return_value=fake_k32), \
                mock.patch.object(engine.ctypes, "set_last_error", lambda v: None), \
                mock.patch.object(engine.ctypes, "get_last_error", return_value=183):
            lk = engine.ProjectLock(td, "client")
            msg = lk.acquire()
            self.assertIn("另一进程正在操作", msg)
            self.assertFalse(lk._owned)
            self.assertIsNone(lk.handle)
            fake_k32.CloseHandle.assert_called_once_with(987654)
            lk.release()

    def test_emit_and_say_isolate_bad_callbacks(self):
        seen = []
        engine._emit(None, {"x": 1})
        engine._say(None, "hi")
        engine._emit(lambda p: (_ for _ in ()).throw(RuntimeError("bad")), {"x": 1})
        engine._say(lambda t: (_ for _ in ()).throw(RuntimeError("bad")), "hi")
        engine._emit(seen.append, {"ok": True})
        engine._say(seen.append, "progress")
        self.assertEqual(seen, [{"ok": True}, "progress"])

    def test_write_state_oserror_fallback_and_unicode(self):
        with tempfile.TemporaryDirectory() as td:
            batch = os.path.join(td, "batch")
            engine._write_state(batch, {"标题": "合成数据", "n": 0})
            self.assertEqual(engine.read_state(batch), {"标题": "合成数据", "n": 0})
            self.assertFalse(os.path.exists(os.path.join(batch, engine.STATE_NAME + ".tmp")))
            # 传文件路径当目录：拼接后的目标路径无法读取，安全返回 {}
            self.assertEqual(engine.read_state(os.path.join(batch, engine.STATE_NAME)), {})
            self.assertEqual(engine.load_concepts(os.path.join(td, "missing")), {})
            write_text(os.path.join(td, "work", "concepts_merged.json"), "null")
            self.assertEqual(engine.load_concepts(td), {})

    def test_preflight_patch_parse_range_pierces(self):
        with mock.patch.object(engine, "parse_range",
                               return_value=(False, "", "", "patched-range")) as pr:
            out = engine.preflight("2026-01-01", "")
            self.assertEqual(out, {"ok": False, "error": "patched-range"})
            pr.assert_called_once_with("2026-01-01", "")


class EngineOrchestrationGateTests(unittest.TestCase):
    """同步 / 导出 / 续跑 / 转写的锁释放与 fail-closed 门禁（全部 mock，不联网、不起子进程）。"""

    def test_sync_early_gates_and_lock_busy(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(config, "load", return_value={}), \
                mock.patch.object(engine, "status", return_value={"ready": False, "message": "缺 Cookie"}):
            r = engine.sync(td)
            self.assertFalse(r["ok"])
            self.assertIn("缺 Cookie", r["error"])

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(config, "load", return_value={}), \
                mock.patch.object(engine, "status", return_value={"ready": True, "project_dir": td}):
            r_bad_date = engine.sync(td, frm="2026-13-01")
            self.assertFalse(r_bad_date["ok"])
            self.assertIn("YYYY-MM-DD", r_bad_date["error"])
            r_no_dest = engine.sync("")
            self.assertFalse(r_no_dest["ok"])
            self.assertIn("未选择交付目录", r_no_dest["error"])
            with mock.patch.object(engine, "_weekly_lock_check", return_value="weekly busy"):
                r_wk = engine.sync(dest=td)
                self.assertFalse(r_wk["ok"])
                self.assertEqual(r_wk["error"], "weekly busy")

    def test_sync_releases_lock_when_body_raises(self):
        events = []

        class FakeLock:
            def __init__(self, project, kind):
                events.append(("init", project, kind))

            def acquire(self):
                events.append("acquire")
                return ""

            def release(self):
                events.append("release")

        st = {"ready": True, "project_dir": "D:/fake-proj"}
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(config, "load", return_value={}), \
                mock.patch.object(engine, "status", return_value=st), \
                mock.patch.object(engine, "_weekly_lock_check", return_value=""), \
                mock.patch.object(engine, "ProjectLock", FakeLock), \
                mock.patch.object(engine, "_sync_locked", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                engine.sync(dest=td)
        self.assertIn("acquire", events)
        self.assertEqual(events[-1], "release")

    def test_retry_gate_matrix(self):
        with tempfile.TemporaryDirectory() as td:
            batch = os.path.join(td, "b1")
            os.makedirs(batch)
            self.assertIn("无法续跑", engine.retry(os.path.join(td, "nope"))["error"])
            engine._write_state(batch, {"stage": "done"})
            self.assertIn("无需续跑", engine.retry(batch)["error"])
            engine._write_state(batch, {"stage": "rebuild", "collect": {"gates_ok": False}})
            self.assertIn("采集阶段就中止", engine.retry(batch)["error"])
            engine._write_state(batch, {
                "stage": "rebuild",
                "collect": {"gates_ok": True, "account": {"matched": False}},
            })
            self.assertIn("账号身份未通过核对", engine.retry(batch)["error"])

    def test_retry_success_path_releases_lock(self):
        sentinel = {"ok": True, "resumed": True}
        with tempfile.TemporaryDirectory() as td:
            batch = os.path.join(td, "b1")
            engine._write_state(batch, {
                "stage": "rebuild", "project_dir": td,
                "collect": {"gates_ok": True, "account": {"matched": True}},
            })
            fake_lock = mock.Mock()
            fake_lock.acquire.return_value = ""
            with mock.patch.object(config, "load", return_value={}), \
                    mock.patch.object(engine, "status", return_value={"python_ok": True, "project_dir": td}), \
                    mock.patch.object(engine, "_weekly_lock_check", return_value=""), \
                    mock.patch.object(engine, "ProjectLock", return_value=fake_lock), \
                    mock.patch.object(engine, "_retry_locked", return_value=sentinel) as rl:
                self.assertEqual(engine.retry(batch), sentinel)
                rl.assert_called_once()
            fake_lock.release.assert_called_once_with()

    def test_export_only_offline_and_manifest_failure(self):
        with tempfile.TemporaryDirectory() as td:
            proj = os.path.join(td, "proj")
            dest = os.path.join(td, "out")
            os.makedirs(proj)
            fake_manifest_res = {"ok": True, "total": 1, "stats": {"video": {"total": 1}}, "gaps": []}
            with mock.patch.object(config, "load", return_value={}), \
                    mock.patch.object(engine, "status", return_value={"project_ok": True, "project_dir": proj, "kb_dir": ""}), \
                    mock.patch.object(engine, "load_rows", return_value=[{"作品ID": "1"}]), \
                    mock.patch.object(engine, "load_concepts", return_value={}), \
                    mock.patch.object(engine.manifest, "build", return_value=fake_manifest_res) as mb:
                out = engine.export_only(dest, frm="2026-01-01", to="", project_dir=proj)
                self.assertTrue(out["ok"])
                self.assertEqual(out["total"], 1)
                st_on_disk = engine.read_state(out["batch_path"])
                self.assertEqual(st_on_disk["mode"], "export_only")
                self.assertEqual(st_on_disk["range"], {"from": "2026-01-01", "to": ""})
                self.assertEqual(mb.call_args.args[2], "2026-01-01")

            with mock.patch.object(config, "load", return_value={}), \
                    mock.patch.object(engine, "status", return_value={"project_ok": True, "project_dir": proj, "kb_dir": ""}), \
                    mock.patch.object(engine, "load_rows", return_value=[]), \
                    mock.patch.object(engine.manifest, "build", return_value={"ok": False, "error": "合成失败"}):
                bad = engine.export_only(dest, project_dir=proj)
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["error"], "合成失败")
                self.assertTrue(bad["batch_path"])

    def test_transcribe_missing_writes_and_removes_ids_file(self):
        released = []
        seen_ids_path = []

        class FakeLock:
            def __init__(self, project, kind):
                pass

            def acquire(self):
                return ""

            def release(self):
                released.append(1)

        def fake_run_script(py, script, args, cwd, log, on_line=None, cancel=None):
            self.assertEqual(len(args), 2)
            ids_file = args[1]
            self.assertTrue(os.path.isfile(ids_file))
            with open(ids_file, encoding="utf-8") as f:
                seen_ids_path.append(json.load(f))
            return {"code": 0, "lines": ["done"]}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(config, "load", return_value={}), \
                    mock.patch.object(engine, "status", return_value={"project_ok": True, "python_ok": True, "project_dir": td, "python": sys.executable}), \
                    mock.patch.object(engine.detect, "find_transcribe_script", return_value=os.path.join(td, "transcribe_videos.py")), \
                    mock.patch.object(engine, "_weekly_lock_check", return_value=""), \
                    mock.patch.object(engine, "ProjectLock", FakeLock), \
                    mock.patch.object(engine.pipeline, "run_script", side_effect=fake_run_script):
                out = engine.transcribe_missing(ids=[" 101 ", "", "102"], project_dir=td)
                self.assertTrue(out["ok"])
                self.assertEqual(out["count"], 2)
                ids_path = os.path.join(td, "work", "_client_transcribe_ids.json")
                self.assertEqual(seen_ids_path, [{"new_ids": ["101", "102"]}])
                self.assertFalse(os.path.exists(ids_path))
                self.assertEqual(released, [1])

    def test_run_rebuild_phase_optional_audit_and_kb_skip(self):
        steps_run = []
        events = []

        def fake_run(py, script, args, cwd, log, cancel=None):
            steps_run.append(os.path.basename(script))
            return {"code": 0, "lines": []}

        with tempfile.TemporaryDirectory() as td:
            logs = os.path.join(td, "logs")
            os.makedirs(logs)
            state_obj = {"logs": {}}
            with mock.patch.object(engine.pipeline, "run_script", side_effect=fake_run):
                ok_rb, audit_rc, _lines, intro_rc, err = engine._run_rebuild_phase(
                    sys.executable, td, logs, False, events.append, None, None,
                    state_obj, lambda m: {"error": m}, lambda: {"cancelled": True})
            self.assertTrue(ok_rb)
            self.assertIsNone(audit_rc)
            self.assertIsNone(intro_rc)
            self.assertIsNone(err)
            self.assertEqual(steps_run, ["make_tables.py"])
            self.assertIn({"type": "stage", "name": "notes", "state": "skip"}, events)
            self.assertIn({"type": "stage", "name": "audit", "state": "skip"}, events)


class HomepageExtraBoundaryTests(unittest.TestCase):
    """homepage_monitor 拆分后纯函数、异常恢复、子进程假对象与 patch 穿透补盲。"""

    def test_pure_helpers_edges(self):
        self.assertIsNone(hm._parse_dt(None))
        self.assertIsNone(hm._parse_dt("2026/11/09"))
        self.assertEqual(hm._extract_sec_uid("https://www.douyin.com/user/short"), "")
        sec24 = "A" * 24
        self.assertEqual(hm._extract_sec_uid(f"https://www.douyin.com/user/{sec24}?x=1"), sec24)
        self.assertEqual(hm._sanitize_mark(" .博主_名称. "), "博主_名称")
        self.assertEqual(hm._sanitize_mark("..."), "")
        self.assertEqual(hm._sha256_bytes(b""),
                         "E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855")
        self.assertEqual(hm._earliest_to_timestamp("2026/11/06 12:00"), hm._earliest_to_timestamp("2026-11-06"))

    def test_detect_subdir_mark_token_and_data_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "Data"))
            self.assertEqual(hm._detect_target_subdir(td, added_files=["Data/x.mp4"]), "")
            os.makedirs(os.path.join(td, "UID555_旅游_阿甲"))
            self.assertEqual(hm._detect_target_subdir(td, mark="旅游"), "UID555_旅游_阿甲")

    def test_wait_process_fake_poll_cancel_and_timeout(self):
        class FakeProc:
            def __init__(self, poll_values):
                self.poll_values = list(poll_values)
                self.terminated = False
                self.killed = False
                self.wait_calls = []

            def poll(self):
                return self.poll_values.pop(0) if self.poll_values else None

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                self.wait_calls.append(timeout)
                return 0

        p_ok = FakeProc([0])
        with mock.patch.object(hm.time, "sleep", lambda s: None):
            self.assertEqual(hm._wait_process(p_ok, timeout=5), (0, ""))
        self.assertFalse(p_ok.terminated)

        cancel = mock.Mock()
        cancel.is_set.return_value = True
        p_cancel = FakeProc([None])
        with mock.patch.object(hm.time, "sleep", lambda s: None):
            self.assertEqual(hm._wait_process(p_cancel, cancel=cancel, timeout=5), (None, "cancelled"))
        self.assertTrue(p_cancel.terminated)

        p_timeout = FakeProc([None, None])
        ticks = iter([0.0, 100.0])
        with mock.patch.object(hm.time, "sleep", lambda s: None), \
                mock.patch.object(hm.time, "monotonic", side_effect=lambda: next(ticks)):
            self.assertEqual(hm._wait_process(p_timeout, timeout=1), (None, "timeout"))
        self.assertTrue(p_timeout.terminated)

    def test_run_target_early_validation_matrix(self):
        with tempfile.TemporaryDirectory() as td:
            r1 = hm.run_target({"id": "t1", "dest": td}, "", sys.executable, "")
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error_code"], "path")
            self.assertTrue(r1["settings_restored"])
            proj = os.path.join(td, "proj")
            os.makedirs(proj)
            r2 = hm.run_target({"id": "t1", "dest": td}, proj, os.path.join(td, "none.exe"), "")
            self.assertEqual(r2["error_code"], "path")
            self.assertIn("解释器", r2["error"])
            r3 = hm.run_target({"id": "t1", "dest": ""}, proj, sys.executable, "")
            self.assertEqual(r3["error"], "未设置输出目录")
            r4 = hm.run_target({"id": "t1", "dest": td}, proj, sys.executable, "")
            self.assertEqual(r4["error_code"], "cookie")
            cookie_file = os.path.join(td, "c.txt")
            write_text(cookie_file, "   ")
            r5 = hm.run_target({"id": "t1", "dest": td}, proj, sys.executable, cookie_file)
            self.assertEqual(r5["error_code"], "cookie")

    def _make_fake_project(self, td):
        proj = os.path.join(td, "proj")
        settings = os.path.join(proj, "Volume", "settings.json")
        raw = '{"cookie": "old-placeholder", "download": false}\n'.encode("utf-8")
        write_bytes(settings, raw)
        cookie_file = os.path.join(td, "cookie.txt")
        write_text(cookie_file, "synthetic=1")
        return proj, settings, raw, cookie_file

    def test_run_target_missing_main_restores_bytes_and_removes_bak(self):
        with tempfile.TemporaryDirectory() as td:
            proj, settings, raw, cookie_file = self._make_fake_project(td)
            target = {"id": "t1", "name": "合成目标", "dest": os.path.join(td, "out"),
                      "url": "https://www.douyin.com/user/" + "B" * 24}
            with mock.patch.object(hm.subprocess, "Popen", side_effect=AssertionError("Popen 不应启动")):
                out = hm.run_target(target, proj, sys.executable, cookie_file)
            self.assertFalse(out["ok"])
            self.assertEqual(out["error_code"], "path")
            self.assertIn("main.py", out["error"])
            self.assertTrue(out["settings_sha_ok"])
            with open(settings, "rb") as f:
                self.assertEqual(f.read(), raw)
            self.assertFalse(os.path.exists(os.path.join(proj, "Volume", ".settings.json.hp_bak")))

    def test_run_target_write_exception_still_restores_and_no_popen(self):
        with tempfile.TemporaryDirectory() as td:
            proj, settings, raw, cookie_file = self._make_fake_project(td)
            write_text(os.path.join(proj, "main.py"), "# offline placeholder")
            orig_atomic = hm._atomic_write_bytes

            def flaky_atomic(path, payload):
                if path == settings and payload != raw:
                    raise RuntimeError("simulated disk full")
                return orig_atomic(path, payload)

            target = {"id": "t2", "name": "合成目标2", "dest": os.path.join(td, "out"),
                      "url": "https://www.douyin.com/user/" + "C" * 24}
            with mock.patch.object(hm, "_atomic_write_bytes", side_effect=flaky_atomic), \
                    mock.patch.object(hm.subprocess, "Popen", side_effect=AssertionError("Popen 不应启动")):
                out = hm.run_target(target, proj, sys.executable, cookie_file)
            self.assertFalse(out["ok"])
            self.assertEqual(out["error_code"], "script_error")
            self.assertIn("simulated disk full", out["error"])
            self.assertTrue(out["settings_sha_ok"])
            with open(settings, "rb") as f:
                self.assertEqual(f.read(), raw)
            self.assertFalse(os.path.exists(os.path.join(proj, "Volume", ".settings.json.hp_bak")))

    def test_fast_probe_targets_boundaries_and_offline_child(self):
        sec24 = "D" * 24
        targets = [{"id": "t1", "url": f"https://www.douyin.com/user/{sec24}"}]
        self.assertEqual(hm._fast_probe_targets([], "p", sys.executable, "c"), {})
        self.assertEqual(hm._fast_probe_targets([{"id": "t1", "url": "bad"}], "p", sys.executable, "c"), {})
        with tempfile.TemporaryDirectory() as td:
            cookie_file = os.path.join(td, "c.txt")
            write_text(cookie_file, "synthetic=2")
            self.assertEqual(hm._fast_probe_targets(targets, td, os.path.join(td, "no.exe"), cookie_file), {})
            self.assertEqual(hm._fast_probe_targets(targets, td, sys.executable, os.path.join(td, "no_cookie")), {})
            good_script = (
                "import sys, json\n"
                "sys.stdin.read()\n"
                "print('HP_PROBE_JSON=' + json.dumps({'t1': {'probed': True, 'unseen_count': 0}}), flush=True)\n"
            )
            got = hm._fast_probe_targets(targets, td, sys.executable, cookie_file,
                                         script_override=good_script, timeout_secs=15)
            self.assertEqual(got, {"t1": {"probed": True, "unseen_count": 0}})
            noise_script = "import sys\nsys.stdin.read()\nprint('NOT_JSON', flush=True)\n"
            self.assertEqual(hm._fast_probe_targets(targets, td, sys.executable, cookie_file,
                                                     script_override=noise_script, timeout_secs=15), {})

    def test_run_all_lock_busy_and_exception_release(self):
        cfg = {"project_dir": "", "homepage_monitor": {"targets": []}}
        self.assertFalse(hm.run_all(cfg)["ok"])
        with tempfile.TemporaryDirectory() as td:
            tdef = {"id": "t1", "name": "甲", "url": "https://www.douyin.com/user/" + "E" * 24,
                    "dest": os.path.join(td, "d"), "enabled": True, "schedule": "daily"}
            cfg = {"project_dir": td, "homepage_monitor": {"targets": [tdef]}}
            busy_lock = mock.Mock()
            busy_lock.acquire.return_value = "locked-by-other"
            with mock.patch.object(engine, "ProjectLock", return_value=busy_lock):
                r = hm.run_all(cfg)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "locked")

            ok_lock = mock.Mock()
            ok_lock.acquire.return_value = ""
            with mock.patch.object(engine, "ProjectLock", return_value=ok_lock), \
                    mock.patch.object(hm, "load_state", return_value={"targets": {}}), \
                    mock.patch.object(hm, "save_state", return_value=None), \
                    mock.patch.object(detect, "resolve_python", return_value=sys.executable), \
                    mock.patch.object(hm, "run_target", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    hm.run_all(cfg)
            ok_lock.release.assert_called_once_with()

    def test_run_all_fast_probe_skip_and_hook(self):
        with tempfile.TemporaryDirectory() as td:
            sec = "F" * 24
            t1 = {"id": "t1", "name": "甲", "url": f"https://www.douyin.com/user/{sec}",
                  "dest": os.path.join(td, "d1"), "enabled": True, "schedule": "auto"}
            t2 = {"id": "t2", "name": "乙", "url": f"https://www.douyin.com/user/{sec}",
                  "dest": os.path.join(td, "d2"), "enabled": True, "schedule": "auto"}
            cfg = {"project_dir": td, "homepage_monitor": {"targets": [t1, t2]}}
            prev = {"targets": {
                "t1": {"ok": True, "finished_at": hm._now_str(), "no_new_streak": 0},
                "t2": {"ok": True, "finished_at": hm._now_str(), "no_new_streak": 1},
            }}
            ok_lock = mock.Mock()
            ok_lock.acquire.return_value = ""
            t2_res = {"ok": True, "id": "t2", "name": "乙", "new_count": 2, "new_files": ["a.mp4", "b.mp4"],
                      "settings_sha_ok": True, "finished_at": hm._now_str()}
            with mock.patch.object(engine, "ProjectLock", return_value=ok_lock), \
                    mock.patch.object(hm, "load_state", return_value=prev), \
                    mock.patch.object(hm, "save_state", return_value=None), \
                    mock.patch.object(detect, "resolve_python", return_value=sys.executable), \
                    mock.patch.object(hm, "_fast_probe_targets", return_value={"t1": {"probed": True, "unseen_count": 0}}), \
                    mock.patch.object(hm, "run_target", return_value=dict(t2_res)) as rt, \
                    mock.patch.object(hm, "_run_post_sync_hook", return_value={"ran": False, "ok": True}):
                out = hm.run_all(cfg)
            self.assertTrue(out["ok"])
            self.assertEqual(out["fast_skipped"], 1)
            self.assertEqual(out["new_total"], 2)
            self.assertEqual(len(out["results"]), 2)
            self.assertEqual(rt.call_count, 1)
            self.assertIn("秒跳过", out["summary"])
            ok_lock.release.assert_called_once_with()

    def test_homepage_monkeypatch_facade_pierces_submodules(self):
        with mock.patch.object(hm, "cooldown_hours", return_value=(1, "自定义冷却")):
            due = hm.compute_due_info({"enabled": True}, {"ok": True, "finished_at": "2026-11-09 00:00:00"},
                                      now=dt.datetime(2026, 11, 9, 0, 30))
        self.assertFalse(due["due"])
        self.assertEqual(due["interval_label"], "自定义冷却")

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(hm, "_count_files", return_value=7), \
                mock.patch.object(hm, "load_state", return_value={}), \
                mock.patch.object(engine, "lock_status", return_value="client"):
            cfg = {"project_dir": td, "homepage_monitor": {"targets": [
                {"id": "t1", "name": "甲", "dest": td, "enabled": True, "schedule": "manual"}]}}
            out = hm.refresh_counts(cfg)
        self.assertEqual(out["total_files"], 7)
        self.assertEqual(out["targets"][0]["file_count"], 7)
        self.assertEqual(out["lock_holder"], "client")

    def test_refresh_cookie_early_gates_offline(self):
        self.assertIn("项目目录", hm.refresh_cookie({"project_dir": ""})["error"])
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(detect, "resolve_python", return_value=""):
            self.assertIn("解释器", hm.refresh_cookie({"project_dir": td})["error"])
        py_file = os.path.join(td, "fake_python.exe")
        write_bytes(py_file)
        with mock.patch.object(detect, "resolve_python", return_value=py_file):
            out = hm.refresh_cookie({"project_dir": td, "homepage_monitor": {}})
            self.assertIn("续登脚本", out["error"])


if __name__ == "__main__":
    unittest.main()

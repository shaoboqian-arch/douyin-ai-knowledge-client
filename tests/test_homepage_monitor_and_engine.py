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
        ok, _f, _t, err = engine.parse_range("2026-11-01", "")
        self.assertFalse(ok)
        self.assertIn("要么都填", err)
        ok, _f, _t, err = engine.parse_range("", "2026-11-01")
        self.assertFalse(ok)
        ok, _f, _t, err = engine.parse_range("2026/11/01", "2026-11-30")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", err)
        ok, _f, _t, err = engine.parse_range("2026-11-30", "2026-11-01")
        self.assertFalse(ok)
        self.assertIn("早于", err)

        self.assertEqual(engine.batch_label("", ""), "all")
        self.assertEqual(engine.batch_label("2026-11-01", "2026-11-30"),
                         "2026-11-01_2026-11-30")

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


if __name__ == "__main__":
    unittest.main()

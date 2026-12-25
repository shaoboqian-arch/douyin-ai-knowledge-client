# -*- coding: utf-8 -*-
"""Verify multi-target homepage monitor, cross-process ProjectLock, atomic settings restore, and APIs."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest().upper()


def test_cross_process_lock():
    import engine
    with tempfile.TemporaryDirectory() as tmp:
        child_code = (
            f"import sys, time; sys.path.insert(0, r'{os.path.join(ROOT, 'src')}'); "
            f"import engine; lk = engine.ProjectLock(r'{tmp}', 'client'); "
            f"err = lk.acquire(); print('CHILD_ERR=' + err, flush=True); "
            f"time.sleep(2.5); lk.release()"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            line = proc.stdout.readline().strip()
            assert line == "CHILD_ERR=", f"child failed to acquire lock: {line}"
            assert engine.lock_status(tmp) == "client", "lock_status should detect client mutex"
            parent_lock = engine.ProjectLock(tmp, "client")
            err = parent_lock.acquire()
            assert err != "", "parent ProjectLock must reject mutex held by child process"
        finally:
            proc.terminate()
            proc.wait(timeout=5)
    print("PASS test_cross_process_lock")


def test_config_roundtrip():
    import config
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "settings.json")
        raw = {
            "project_dir": tmp,
            "auto_refresh_on_start": False,
            "homepage_monitor": {
                "enabled": True,
                "auto_sync_on_start": False,
                "cookie_file": "Volume/cookie_test.txt",
                "targets": [
                    {"id": "demo-1", "name": "示例目标", "url": "https://example.com/u/1", "dest": tmp, "enabled": True},
                    {"id": "demo-1", "name": "重名ID", "url": "https://example.com/u/2", "dest": tmp, "enabled": False},
                ],
            },
        }
        config.save(raw, cfg_path)
        loaded = config.load(cfg_path)
        assert loaded["auto_refresh_on_start"] is False
        hp = loaded["homepage_monitor"]
        assert hp["enabled"] is True
        assert hp["auto_sync_on_start"] is False
        assert len(hp["targets"]) == 2
        assert hp["targets"][0]["id"] != hp["targets"][1]["id"], "duplicate target ids must be deduplicated"

        # 分享文案自动提取纯链接
        t_share = config.normalize_target({
            "name": "分享测试",
            "url": "长按复制此条消息，打开某应用查看TA的作品。 https://example.com/abc123/）",
            "dest": tmp,
        })
        assert t_share["url"] == "https://example.com/abc123/", f"unexpected extracted url: {t_share['url']}"
    print("PASS test_config_roundtrip")


def test_atomic_restore_and_exit_code():
    import homepage_monitor as hm
    with tempfile.TemporaryDirectory() as tmp:
        vol = os.path.join(tmp, "Volume")
        dest = os.path.join(tmp, "out")
        os.makedirs(vol, exist_ok=True)
        os.makedirs(dest, exist_ok=True)
        settings_file = os.path.join(vol, "settings.json")
        orig = json.dumps({"cookie": "ORIG_PLACEHOLDER", "root": "ORIG"}, indent=2).encode("utf-8")
        with open(settings_file, "wb") as f:
            f.write(orig)
        orig_sha = _sha256(settings_file)
        cookie_file = os.path.join(vol, "cookie_test.txt")
        with open(cookie_file, "w", encoding="utf-8") as f:
            f.write("ISOLATED_PLACEHOLDER")

        # 1. Generic mode: main.py writes a new file and exits 0 -> ok & settings restored
        main_py = os.path.join(tmp, "main.py")
        with open(main_py, "w", encoding="utf-8") as f:
            f.write(
                "import json, pathlib\n"
                "s = json.loads(pathlib.Path('Volume/settings.json').read_text('utf-8'))\n"
                "assert s['cookie'] == 'ISOLATED_PLACEHOLDER'\n"
                "pathlib.Path(s['root'], 'sample_01.mp4').write_bytes(b'ok')\n"
            )
        t = {"id": "t1", "name": "Demo", "url": "https://example.com/u/1", "mark": "demo", "dest": dest, "enabled": True}
        res = hm.run_target(t, tmp, sys.executable, cookie_file)
        assert res["ok"] is True, f"expected ok, got {res}"
        assert res["new_count"] == 1 and res["new_files"] == ["sample_01.mp4"]
        assert res["settings_sha_ok"] is True and _sha256(settings_file) == orig_sha

        # 2. Legacy script mode: script exits 0 but prints DOWNLOAD_EXIT 1 -> must fail!
        bad_script = os.path.join(tmp, "bad_legacy.py")
        with open(bad_script, "w", encoding="utf-8") as f:
            f.write("print('DOWNLOAD_EXIT 1')\nprint('SETTINGS_RESTORED')\n")
        t2 = {"id": "t2", "name": "LegacyBad", "url": "", "script": "bad_legacy.py", "dest": dest, "enabled": True}
        res2 = hm.run_target(t2, tmp, sys.executable, cookie_file)
        assert res2["ok"] is False and res2["error_code"] == "script_error", f"expected script_error, got {res2}"
        assert _sha256(settings_file) == orig_sha

        # 3. Blank mark stays empty (does not turn into 'target'); Chinese mark kept
        assert hm._sanitize_mark("") == ""
        assert hm._sanitize_mark("示例博主") == "示例博主"
        assert hm._sanitize_mark("a/b:c") == "a_b_c"

        # 4. Shared dest deduplicated total_files & per-target subdir file_count
        sub_a = os.path.join(dest, "UID111_alpha_发布作品")
        sub_b = os.path.join(dest, "UID222_beta_发布作品")
        os.makedirs(sub_a, exist_ok=True)
        os.makedirs(sub_b, exist_ok=True)
        for i in range(2):
            open(os.path.join(sub_a, f"a{i}.mp4"), "wb").close()
        for i in range(3):
            open(os.path.join(sub_b, f"b{i}.mp4"), "wb").close()
        os.environ["DYSYNC_HOMEPAGE_STATE"] = os.path.join(tmp, "hp_state.json")
        try:
            hm.save_state({
                "targets": {
                    "ta": {"ok": True, "subdir": "UID111_alpha_发布作品", "new_count": 0},
                    "tb": {"ok": True, "subdir": "UID222_beta_发布作品", "new_count": 0},
                }
            })
            snap = hm.refresh_counts({
                "project_dir": tmp,
                "homepage_monitor": {
                    "enabled": True,
                    "targets": [
                        {"id": "ta", "name": "Alpha", "mark": "alpha", "dest": dest, "enabled": True},
                        {"id": "tb", "name": "Beta", "mark": "beta", "dest": dest, "enabled": True},
                    ],
                },
            })
            # sample_01.mp4 + 2 in sub_a + 3 in sub_b = 6 unique files in dest (NOT 12)
            assert snap["total_files"] == 6, f"expected deduplicated total_files=6, got {snap['total_files']}"
            counts = {x["id"]: x["file_count"] for x in snap["targets"]}
            assert counts == {"ta": 2, "tb": 3}, f"expected per-subdir counts, got {counts}"
        finally:
            os.environ.pop("DYSYNC_HOMEPAGE_STATE", None)
        # 5. in_place mode: routes videos/images into existing 视频作品/图文作品, no UID/Data subdir, cleans stage dir
        ip_dest = os.path.join(tmp, "inplace_dest")
        os.makedirs(os.path.join(ip_dest, "视频作品"), exist_ok=True)
        os.makedirs(os.path.join(ip_dest, "图文作品"), exist_ok=True)
        with open(os.path.join(ip_dest, "视频作品", "7546125703060065593old.mp4"), "wb") as f:
            f.write(b"old")
        import sqlite3
        dbp = os.path.join(vol, "DouK-Downloader.db")
        con = sqlite3.connect(dbp)
        con.execute("CREATE TABLE IF NOT EXISTS download_data (ID TEXT PRIMARY KEY)")
        con.commit()
        con.close()
        with open(main_py, "w", encoding="utf-8") as f:
            f.write(
                "import json, pathlib\n"
                "s = json.loads(pathlib.Path('Volume/settings.json').read_text('utf-8'))\n"
                "sub = pathlib.Path(s['root'], 'UID123_demo_发布作品')\n"
                "sub.mkdir(parents=True, exist_ok=True)\n"
                "(sub / 'new_vid.mp4').write_bytes(b'v')\n"
                "(sub / 'new_img.jpeg').write_bytes(b'i')\n"
                "data_dir = pathlib.Path(s['root'], 'Data')\n"
                "data_dir.mkdir(parents=True, exist_ok=True)\n"
                "(data_dir / 'skip.json').write_text('{}', encoding='utf-8')\n"
            )
        t_ip = {"id": "tip", "name": "InPlace", "url": "https://example.com/u/ip", "mark": "", "dest": ip_dest, "enabled": True, "in_place": True}
        res_ip = hm.run_target(t_ip, tmp, sys.executable, cookie_file)
        assert res_ip["ok"] is True, f"in_place run failed: {res_ip}"
        assert res_ip["subdir"] == "", f"in_place must have empty subdir, got {res_ip['subdir']}"
        assert os.path.isfile(os.path.join(ip_dest, "视频作品", "new_vid.mp4"))
        assert os.path.isfile(os.path.join(ip_dest, "图文作品", "new_img.jpeg"))
        assert not os.path.exists(os.path.join(ip_dest, "UID123_demo_发布作品"))
        assert not os.path.exists(os.path.join(ip_dest, "Data"))
        con = sqlite3.connect(dbp)
        seeded_rows = [r[0] for r in con.execute("SELECT ID FROM download_data").fetchall()]
        con.close()
        assert "7546125703060065593" in seeded_rows, "existing aweme_id must be seeded into DouK-Downloader.db"
        assert _sha256(settings_file) == orig_sha
    print("PASS test_atomic_restore_and_exit_code")


def test_web_api_endpoints():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DYSYNC_SETTINGS"] = os.path.join(tmp, "settings.json")
        os.environ["DYSYNC_HOMEPAGE_STATE"] = os.path.join(tmp, "hp_state.json")
        os.environ["DYSYNC_NO_AUTO_SYNC"] = "1"
        import web_ui
        srv, port, tok, _ctrl = web_ui.create_server()
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            def call(path, method="GET", body=None, use_tok=True):
                headers = {"X-Auth-Token": tok} if use_tok else {}
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode("utf-8")
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                return json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))

            try:
                call("/api/homepage/state", use_tok=False)
                raise AssertionError("expected 403 without token")
            except urllib.error.HTTPError as e:
                assert e.code == 403

            st = call("/api/homepage/state")
            assert isinstance(st, dict) and "targets" in st

            saved = call("/api/homepage/target/save", "POST", {
                "name": "测试目标",
                "url": "https://example.com/user/123",
                "dest": tmp,
                "enabled": True,
            })
            assert saved["ok"] is True
            tid = saved["target"]["id"]
            assert saved["homepage"]["target_count"] == 1

            tog = call("/api/homepage/target/toggle", "POST", {"id": tid, "enabled": False})
            assert tog["ok"] is True and tog["homepage"]["enabled_count"] == 0

            dl = call("/api/homepage/target/delete", "POST", {"id": tid})
            assert dl["ok"] is True and dl["homepage"]["target_count"] == 0
        finally:
            srv.shutdown()
            srv.server_close()
            os.environ.pop("DYSYNC_SETTINGS", None)
            os.environ.pop("DYSYNC_HOMEPAGE_STATE", None)
            os.environ.pop("DYSYNC_NO_AUTO_SYNC", None)
    print("PASS test_web_api_endpoints")


def test_schedule_and_hidden_spawn():
    import datetime as dt
    import homepage_monitor as hm

    if os.name == "nt":
        kw = hm._hidden_popen_kwargs()
        assert kw.get("creationflags") == hm.CREATE_NO_WINDOW
        assert kw.get("startupinfo") is not None

    now = dt.datetime(2026, 12, 20, 20, 0, 0)
    # 首次运行立即到期
    assert hm.compute_due_info({"enabled": True, "schedule": "auto"}, {}, now=now)["due"] is True
    # 仅手动永不自动到期
    assert hm.compute_due_info({"enabled": True, "schedule": "manual"}, {}, now=now)["due"] is False
    # 智能自动：streak 0 -> 18h 冷却
    fresh = {"ok": True, "finished_at": "2026-12-20 10:00:00", "no_new_streak": 0}
    assert hm.compute_due_info({"enabled": True, "schedule": "auto"}, fresh, now=now)["due"] is False
    old_20h = {"ok": True, "finished_at": "2026-12-19 23:00:00", "no_new_streak": 0}
    assert hm.compute_due_info({"enabled": True, "schedule": "auto"}, old_20h, now=now)["due"] is True
    # streak 2 -> 66h 冷却
    s2 = {"ok": True, "finished_at": "2026-12-18 20:00:00", "no_new_streak": 2}
    assert hm.compute_due_info({"enabled": True, "schedule": "auto"}, s2, now=now)["due"] is False
    # streak 4 -> 162h 冷却
    s4 = {"ok": True, "finished_at": "2026-12-15 20:00:00", "no_new_streak": 4}
    assert hm.compute_due_info({"enabled": True, "schedule": "auto"}, s4, now=now)["due"] is False
    # 增量 earliest 格式 YYYY/MM/DD
    assert hm._incremental_earliest({"ok": True, "finished_at": "2026-12-20 19:00:00"}) == "2026/12/17"
    print("PASS test_schedule_and_hidden_spawn")


def test_last_run_new_parity():
    import homepage_monitor as hm

    with tempfile.TemporaryDirectory() as tmp:
        cfg_file = os.path.join(tmp, "settings.json")
        st_file = os.path.join(tmp, "hp_state.json")
        os.environ["DYSYNC_SETTINGS"] = cfg_file
        os.environ["DYSYNC_HOMEPAGE_STATE"] = st_file
        try:
            cfg = {
                "project_dir": tmp,
                "homepage_monitor": {
                    "enabled": True,
                    "targets": [
                        {"id": "t1", "name": "A", "url": "https://www.douyin.com/user/aaa", "dest": tmp, "enabled": True, "in_place": True},
                        {"id": "t2", "name": "B", "url": "https://www.douyin.com/user/bbb", "dest": tmp, "enabled": True, "in_place": True},
                    ],
                },
            }
            with open(cfg_file, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False)

            # 1) 第一轮：run_id = r1，两目标均参与 (+5, +3) -> total_new == 8
            hm.save_state({
                "last_run_id": "r1",
                "last_run_at": "2026-12-21 09:05:00",
                "targets": {
                    "t1": {"ok": True, "id": "t1", "new_count": 5, "run_id": "r1", "finished_at": "2026-12-21 09:01:00"},
                    "t2": {"ok": True, "id": "t2", "new_count": 3, "run_id": "r1", "finished_at": "2026-12-21 09:05:00"},
                },
            })
            snap1 = hm.refresh_counts(cfg)
            assert snap1["total_new"] == 8, f"expected 8 got {snap1['total_new']}"
            assert sum(t["current_new_count"] for t in snap1["targets"]) == 8
            assert all(t["in_last_run"] for t in snap1["targets"])

            # 2) 第二轮：run_id = r2，仅 t2 参与 (+2) -> total_new == 2，t1 不再算入本轮
            hm.save_state({
                "last_run_id": "r2",
                "last_run_at": "2026-12-21 10:00:00",
                "targets": {
                    "t1": {"ok": True, "id": "t1", "new_count": 5, "run_id": "r1", "finished_at": "2026-12-21 09:01:00"},
                    "t2": {"ok": True, "id": "t2", "new_count": 2, "run_id": "r2", "finished_at": "2026-12-21 10:00:00"},
                },
            })
            snap2 = hm.refresh_counts(cfg)
            assert snap2["total_new"] == 2, f"expected 2 got {snap2['total_new']}"
            by_id2 = {t["id"]: t for t in snap2["targets"]}
            assert by_id2["t1"]["in_last_run"] is False and by_id2["t1"]["current_new_count"] == 0
            assert by_id2["t2"]["in_last_run"] is True and by_id2["t2"]["current_new_count"] == 2
            assert sum(t["current_new_count"] for t in snap2["targets"]) == snap2["total_new"]

            # 3) 兼容旧版无 last_run_id：按时间聚类仅计当天批次
            hm.save_state({
                "last_run_at": "2026-12-21 09:25:16",
                "targets": {
                    "t1": {"ok": True, "id": "t1", "new_count": 1488, "finished_at": "2026-12-20 19:52:08"},
                    "t2": {"ok": True, "id": "t2", "new_count": 23, "finished_at": "2026-12-21 09:24:31"},
                },
            })
            snap3 = hm.refresh_counts(cfg)
            assert snap3["total_new"] == 23, f"expected 23 got {snap3['total_new']}"
            by_id3 = {t["id"]: t for t in snap3["targets"]}
            assert by_id3["t1"]["in_last_run"] is False and by_id3["t1"]["current_new_count"] == 0
            assert by_id3["t2"]["in_last_run"] is True and by_id3["t2"]["current_new_count"] == 23
        finally:
            os.environ.pop("DYSYNC_SETTINGS", None)
            os.environ.pop("DYSYNC_HOMEPAGE_STATE", None)
    print("PASS test_last_run_new_parity")


def test_post_sync_hook():
    import config
    import homepage_monitor as hm

    assert config.normalize_homepage_monitor({})["post_sync_hook"] == ""
    assert config.normalize_homepage_monitor({"post_sync_hook": "  demo.py  "})["post_sync_hook"] == "demo.py"

    r_empty = hm._run_post_sync_hook({"post_sync_hook": ""})
    assert r_empty["ran"] is False and r_empty["skipped"] is True and r_empty["ok"] is True

    r_miss = hm._run_post_sync_hook({"post_sync_hook": os.path.join(tempfile.gettempdir(), "no_such_hook_xyz.py")})
    assert r_miss["ran"] is False and r_miss["skipped"] is True and r_miss["ok"] is True

    with tempfile.TemporaryDirectory() as tmp:
        out_file = os.path.join(tmp, "marker.txt")
        ok_hook = os.path.join(tmp, "ok_hook.py")
        with open(ok_hook, "w", encoding="utf-8") as f:
            f.write(
                "import os\n"
                f"open(r'{out_file}', 'w', encoding='utf-8').write(os.environ.get('DYSYNC_SETTINGS_PATH', 'missing'))\n"
            )
        r_ok = hm._run_post_sync_hook({"post_sync_hook": ok_hook}, python_exe=sys.executable)
        assert r_ok["ran"] is True and r_ok["ok"] is True and r_ok["exit"] == 0
        assert os.path.isfile(out_file)

        fail_hook = os.path.join(tmp, "fail_hook.py")
        with open(fail_hook, "w", encoding="utf-8") as f:
            f.write("raise SystemExit(7)\n")
        r_fail = hm._run_post_sync_hook({"post_sync_hook": fail_hook}, python_exe=sys.executable)
        assert r_fail["ran"] is True and r_fail["ok"] is False and r_fail["exit"] == 7
    print("PASS test_post_sync_hook")


def test_probe_optimizations():
    import threading
    import time
    import homepage_monitor as hm

    # 1. _earliest_to_timestamp 边界
    assert hm._earliest_to_timestamp("") == 0
    assert hm._earliest_to_timestamp("invalid") == 0
    ts = hm._earliest_to_timestamp("2026/12/22")
    assert ts > 0 and hm._earliest_to_timestamp("2026-12-22") == ts

    # 2. _FAST_PROBE_SCRIPT 源码已含 Semaphore(6)、earliest_ts 过滤与 HP_PROBE_PROGRESS
    assert "Semaphore(6)" in hm._FAST_PROBE_SCRIPT
    assert "HP_PROBE_PROGRESS=" in hm._FAST_PROBE_SCRIPT
    assert "earliest_ts" in hm._FAST_PROBE_SCRIPT

    # 3. _fast_probe_targets 流式进度回调与秒级取消
    with tempfile.TemporaryDirectory() as tmp:
        cookie = os.path.join(tmp, "ck.txt")
        open(cookie, "w", encoding="utf-8").write("fake=1")
        targets = [{"id": "t1", "url": "https://www.douyin.com/user/SEC_UID_PLACEHOLDER_000001", "earliest_ts": ts}]

        seen_prog = []
        fake_ok = (
            'import json\n'
            'print("HP_PROBE_PROGRESS=1/1", flush=True)\n'
            'print("HP_PROBE_JSON=" + json.dumps({"t1": {"probed": True, "unseen_count": 0}}), flush=True)\n'
        )
        res = hm._fast_probe_targets(
            targets, tmp, sys.executable, cookie,
            on_progress=seen_prog.append,
            script_override=fake_ok,
        )
        assert res.get("t1", {}).get("probed") is True
        assert any("1/1" in m for m in seen_prog), f"missing progress callback: {seen_prog}"

        cancel = threading.Event()
        fake_slow = "import time\ntime.sleep(15)\n"
        def _stop_soon():
            time.sleep(0.4)
            cancel.set()
        threading.Thread(target=_stop_soon, daemon=True).start()
        t0 = time.monotonic()
        res_cancel = hm._fast_probe_targets(
            targets, tmp, sys.executable, cookie,
            cancel=cancel,
            script_override=fake_slow,
        )
        dt_cancel = time.monotonic() - t0
        assert res_cancel == {}
        assert dt_cancel < 4.0, f"cancel took too long: {dt_cancel:.2f}s"
    print("PASS test_probe_optimizations")


if __name__ == "__main__":
    test_cross_process_lock()
    test_config_roundtrip()
    test_atomic_restore_and_exit_code()
    test_schedule_and_hidden_spawn()
    test_last_run_new_parity()
    test_post_sync_hook()
    test_probe_optimizations()
    test_web_api_endpoints()
    print("ALL HOMEPAGE MONITOR TESTS PASSED")

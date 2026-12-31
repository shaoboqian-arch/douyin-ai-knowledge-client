# -*- coding: utf-8 -*-
"""P28 双引擎融合离线集成测试：画廊逐字节同源、UKE 桥接、web_ui 四路由与打包门禁。

全部离线：不拉起真实 UKE / Edge / 资源管理器，子进程、窗口与系统打开均通过依赖注入替换。
"""
from __future__ import annotations

import ast
import hashlib
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import media_gallery  # noqa: E402
import uke_viewer  # noqa: E402
import web_ui  # noqa: E402

MEDIA_GALLERY_SHA256 = "91a7c6edb624850d8e176b3b77d56681ed3945590b766ed41ca981cb55a6e63a"
GALLERY_HTML_SHA256 = "ed1b0257d2028599ad10b00a1593b3f50f470746b45cf39ba732f37b119eeeda"
P27_COMMIT = "2363411b1f6c1925f1f06c033365b380576307e3"


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_fake_uke(base: Path) -> Path:
    uke = base / "uke-knowledge-hub"
    (uke / "src" / "uke_hub").mkdir(parents=True, exist_ok=True)
    (uke / "open_ui.py").write_text("# fake open_ui\n", encoding="utf-8")
    (uke / "src" / "uke_hub" / "ui_server.py").write_text("# fake ui_server\n", encoding="utf-8")
    return uke


class GallerySourceIntegrityTests(unittest.TestCase):
    def test_media_gallery_sha256_matches_p27(self):
        self.assertEqual(sha256_of(SRC / "media_gallery.py"), MEDIA_GALLERY_SHA256)
        self.assertEqual(media_gallery.__name__, "media_gallery")
        self.assertTrue(P27_COMMIT)

    def test_gallery_html_sha256_matches_p27(self):
        self.assertEqual(sha256_of(SRC / "ui" / "gallery" / "index.html"), GALLERY_HTML_SHA256)

    def test_gallery_files_have_no_local_secret_literals(self):
        local_list = ROOT / "tests" / "public_safe.local.txt"
        if not local_list.is_file():
            self.skipTest("本机敏感词名单不存在（CI 环境跳过）")
        terms = [
            line.strip().lower()
            for line in local_list.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for rel in (Path("src/media_gallery.py"), Path("src/ui/gallery/index.html")):
            low = (ROOT / rel).read_text(encoding="utf-8").lower()
            for term in terms:
                self.assertNotIn(term, low, f"{rel} 命中敏感词")


class FakeProc:
    def __init__(self, stdout_text="", pid=43210):
        self.stdout = io.StringIO(stdout_text)
        self.stderr = None
        self.pid = pid
        self.returncode = None
        self.terminated = 0
        self.killed = 0
        self._alive = True

    def poll(self):
        if not self._alive:
            if self.returncode is None:
                self.returncode = 0
            return self.returncode
        return None

    def terminate(self):
        self.terminated += 1
        self._alive = False
        self.returncode = 0

    def kill(self):
        self.killed += 1
        self._alive = False
        self.returncode = -9

    def wait(self, timeout=None):
        if self._alive:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
        return self.returncode


def vault_json_line(url="http://127.0.0.1:54321/?pure=1&system=md-vault", port=54321):
    return json.dumps({
        "service": "uke-knowledge-hub",
        "mode": "vault-readonly",
        "url": url,
        "baseUrl": "http://127.0.0.1:54321",
        "port": port,
        "ready": True,
    }, ensure_ascii=False) + "\n"


class UkeViewerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.uke = make_fake_uke(self.td)
        self.vault = self.td / "vault-a"
        self.vault.mkdir()
        self._env_clean = {"UKE_HOME": "", "UKE_REPO_DIR": ""}

    def tearDown(self):
        uke_viewer.close_all_vault_sessions()
        self._tmp.cleanup()

    def test_find_uke_dir_configured_beats_env(self):
        other = make_fake_uke(self.td / "other")
        with mock.patch.dict(os.environ, {"UKE_HOME": str(other), "UKE_REPO_DIR": ""}):
            self.assertEqual(uke_viewer.find_uke_dir(str(self.uke)), str(self.uke.resolve()))

    def test_find_uke_dir_env_priority_home_over_repo_dir(self):
        home_uke = make_fake_uke(self.td / "home")
        repo_uke = make_fake_uke(self.td / "repodir")
        with mock.patch.dict(os.environ, {
            "UKE_HOME": str(home_uke), "UKE_REPO_DIR": str(repo_uke),
        }):
            self.assertEqual(uke_viewer.find_uke_dir(""), str(home_uke.resolve()))

    def test_find_uke_dir_extra_hints_before_relative(self):
        hinted = make_fake_uke(self.td / "hinted")
        with mock.patch.dict(os.environ, self._env_clean):
            found = uke_viewer.find_uke_dir("", extra_hints=[str(self.td / "hinted")])
        self.assertEqual(found, str(hinted.resolve()))
        # extra_hints 传入父目录时也能命中其下 uke-knowledge-hub
        found2 = uke_viewer.find_uke_dir("", extra_hints=[str(hinted.parent)])
        self.assertEqual(found2, str(hinted.resolve()))

    def test_find_uke_dir_relative_sibling_probe_and_isolated_miss(self):
        fake_file = self.td / "douyin-client" / "src" / "uke_viewer.py"
        fake_cwd = self.td / "isolated-cwd"
        fake_cwd.mkdir()
        with mock.patch.dict(os.environ, self._env_clean), \
                mock.patch.object(uke_viewer, "__file__", str(fake_file)), \
                mock.patch.object(uke_viewer.os, "getcwd", return_value=str(fake_cwd)):
            # 先把本用例 setUp 创建的 self.uke 移走，确保所有相对候选均不存在
            parked = self.td / "parked-uke"
            self.uke.rename(parked)
            try:
                self.assertEqual(uke_viewer.find_uke_dir(), "")
                # repo_root = <td>/douyin-client，其父目录为 <td>；同级 uke-knowledge-hub 即被探测到
                sibling = self.td / "uke-knowledge-hub"
                parked.rename(sibling)
                self.assertEqual(uke_viewer.find_uke_dir(), str(sibling.resolve()))
            finally:
                cur = self.td / "uke-knowledge-hub"
                if cur.exists():
                    cur.rename(self.uke)

    def test_find_uke_dir_rejects_incomplete_root(self):
        bad = self.td / "bad-uke"
        bad.mkdir()
        (bad / "open_ui.py").write_text("# partial\n", encoding="utf-8")
        iso_root = self.td / "iso-tree" / "level2" / "proj"
        with mock.patch.dict(os.environ, self._env_clean), \
                mock.patch.object(uke_viewer, "__file__", str(iso_root / "src" / "u.py")), \
                mock.patch.object(uke_viewer.os, "getcwd", return_value=str(iso_root / "cwd")):
            self.assertEqual(uke_viewer.find_uke_dir(str(bad)), "")
        # 非隔离环境下 configured 不完整则继续向下回退，绝不会误把不完整目录当 UKE 根
        found = uke_viewer.find_uke_dir(str(bad))
        self.assertNotEqual(found, str(bad))

    def test_find_python_for_uke_non_frozen_and_frozen(self):
        with mock.patch.object(uke_viewer.sys, "frozen", False, create=True), \
                mock.patch.object(uke_viewer.sys, "executable", r"D:\py\python.exe"):
            self.assertEqual(uke_viewer.find_python_for_uke(r"D:\other\python.exe"), r"D:\py\python.exe")
        with mock.patch.object(uke_viewer.sys, "frozen", True, create=True):
            self.assertEqual(uke_viewer.find_python_for_uke(r"D:\cfg\python.exe"), r"D:\cfg\python.exe")
            with mock.patch.object(uke_viewer.shutil, "which", return_value=r"D:\which\python.exe"):
                self.assertEqual(uke_viewer.find_python_for_uke(""), r"D:\which\python.exe")
            with mock.patch.object(uke_viewer.shutil, "which", return_value=None):
                self.assertEqual(uke_viewer.find_python_for_uke(""), "")

    def test_open_kb_cmd_args_and_success(self):
        captured = {}

        def fake_runner(cmd, **kw):
            captured["cmd"] = cmd
            captured["kw"] = kw
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                "service": "uke-knowledge-hub", "url": "http://127.0.0.1:18722",
                "openUrl": "http://127.0.0.1:18722/?pure=1", "ready": True,
                "window": "edge-app",
            }), stderr="")

        out = uke_viewer.open_douyin_kb_in_uke(
            uke_dir=str(self.uke), python_exe=r"C:\py\python.exe",
            title="自定义资料库", date_from="2026-01-01", date_to="2026-12-31",
            port=18722, runner=fake_runner,
        )
        self.assertTrue(out["ok"])
        self.assertEqual(out["window"], "edge-app")
        cmd = captured["cmd"]
        self.assertEqual(cmd[0], r"C:\py\python.exe")
        self.assertEqual(cmd[1], os.path.join(str(self.uke.resolve()), "open_ui.py"))
        idx = cmd.index("--pure")
        self.assertEqual(cmd[idx:idx + 4], ["--pure", "--system", "douyin-fav", "--title"])
        self.assertIn("--date-from", cmd)
        self.assertIn("2026-01-01", cmd)
        self.assertIn("--date-to", cmd)
        self.assertIn("--port", cmd)
        self.assertEqual(cmd[cmd.index("--port") + 1], "18722")
        self.assertNotIn("--no-window", cmd)
        self.assertEqual(captured["kw"]["cwd"], str(self.uke.resolve()))
        self.assertEqual(
            captured["kw"]["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )

    def test_open_kb_minimal_cmd_has_no_optional_flags(self):
        captured = {}

        def fake_runner(cmd, **kw):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, stdout='{"ready": true, "url": "http://127.0.0.1:1"}')

        out = uke_viewer.open_douyin_kb_in_uke(uke_dir=str(self.uke), runner=fake_runner)
        self.assertTrue(out["ok"])
        for flag in ("--date-from", "--date-to", "--port"):
            self.assertNotIn(flag, captured["cmd"])

    def test_open_kb_failure_modes_do_not_raise(self):
        cases = [
            subprocess.CompletedProcess("c", 1, stdout='{"ready": false, "error": "api-not-ready"}'),
            subprocess.CompletedProcess("c", 1, stdout="not json"),
            subprocess.CompletedProcess("c", 0, stdout='{"ready": false, "error": "down"}'),
        ]
        for res in cases:
            out = uke_viewer.open_douyin_kb_in_uke(
                uke_dir=str(self.uke), runner=lambda cmd, **kw: res
            )
            self.assertFalse(out["ok"])
            self.assertIn("error", out)

        def boom(cmd, **kw):
            raise OSError("spawn failed")

        self.assertFalse(uke_viewer.open_douyin_kb_in_uke(uke_dir=str(self.uke), runner=boom)["ok"])
        with mock.patch.dict(os.environ, self._env_clean), \
                mock.patch.object(uke_viewer, "__file__", str(self.td / "iso" / "src" / "u.py")), \
                mock.patch.object(uke_viewer.os, "getcwd", return_value=str(self.td)):
            out = uke_viewer.open_douyin_kb_in_uke(
                uke_dir="", runner=lambda cmd, **kw: (_ for _ in ()).throw(AssertionError("不应调用"))
            )
            self.assertFalse(out["ok"])

    def test_open_kb_frozen_without_python_fails_cleanly(self):
        with mock.patch.object(uke_viewer.sys, "frozen", True, create=True), \
                mock.patch.object(uke_viewer.shutil, "which", return_value=None):
            out = uke_viewer.open_douyin_kb_in_uke(uke_dir=str(self.uke))
        self.assertFalse(out["ok"])
        self.assertIn("Python", out["error"])

    def test_open_vault_success_and_same_dir_reuse(self):
        procs = []
        popen_calls = []

        def fake_popen(cmd, **kw):
            popen_calls.append((cmd, kw))
            p = FakeProc(stdout_text=vault_json_line(), pid=111 + len(procs))
            procs.append(p)
            return p

        win_calls = []

        def fake_win(url, title=""):
            win_calls.append((url, title))
            return True

        r1 = uke_viewer.open_vault_dir_in_uke(
            str(self.vault), uke_dir=str(self.uke), python_exe=r"C:\py\python.exe",
            title="批次A", open_window_fn=fake_win, popen_fn=fake_popen,
        )
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["reused"])
        cmd, kw = popen_calls[0]
        self.assertEqual(cmd[0], r"C:\py\python.exe")
        self.assertIn("--vault-dir", cmd)
        self.assertEqual(cmd[cmd.index("--vault-dir") + 1], str(self.vault.resolve()))
        self.assertIn("--no-window", cmd)
        self.assertNotIn("--pure", cmd)
        self.assertTrue(kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0))

        # 同目录（带尾部斜杠等价路径）复用已存活会话，不重复起进程
        r2 = uke_viewer.open_vault_dir_in_uke(
            str(self.vault) + os.sep, uke_dir=str(self.uke), python_exe=r"C:\py\python.exe",
            title="批次A", open_window_fn=fake_win, popen_fn=fake_popen,
        )
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["reused"])
        self.assertEqual(r1["url"], r2["url"])
        self.assertEqual(len(popen_calls), 1)
        self.assertEqual(len(win_calls), 2)
        self.assertEqual(len(uke_viewer.active_vault_sessions()), 1)

        closed = uke_viewer.close_all_vault_sessions()
        self.assertEqual(closed, 1)
        self.assertEqual(procs[0].terminated, 1)
        self.assertTrue(procs[0].stdout.closed)
        self.assertEqual(uke_viewer.active_vault_sessions(), [])

    def test_open_vault_respawns_when_previous_process_exited(self):
        procs = []

        def fake_popen(cmd, **kw):
            p = FakeProc(stdout_text=vault_json_line(), pid=200 + len(procs))
            procs.append(p)
            return p

        r1 = uke_viewer.open_vault_dir_in_uke(
            str(self.vault), uke_dir=str(self.uke), python_exe="py",
            open_window_fn=lambda url, title="": True, popen_fn=fake_popen,
        )
        procs[0]._alive = False
        procs[0].returncode = 0  # 模拟旧会话进程已自行退出
        r2 = uke_viewer.open_vault_dir_in_uke(
            str(self.vault), uke_dir=str(self.uke), python_exe="py",
            open_window_fn=lambda url, title="": True, popen_fn=fake_popen,
        )
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertFalse(r2["reused"])
        self.assertEqual(len(procs), 2)
        self.assertEqual(procs[0].terminated, 0)
        self.assertNotEqual(r1["pid"], r2["pid"])

    def test_open_vault_bad_json_and_ready_false_kill_process(self):
        for payload in ("not-json\n", json.dumps({"ready": False, "error": "vault-init-failed: x"}) + "\n"):
            procs = []

            def fake_popen(cmd, **kw):
                p = FakeProc(stdout_text=payload)
                procs.append(p)
                return p

            out = uke_viewer.open_vault_dir_in_uke(
                str(self.vault), uke_dir=str(self.uke), python_exe="py",
                open_window_fn=lambda url, title="": True, popen_fn=fake_popen,
            )
            self.assertFalse(out["ok"])
            self.assertEqual(len(procs), 1)
            self.assertFalse(procs[0]._alive)
            self.assertEqual(uke_viewer.active_vault_sessions(), [])

    def test_open_vault_window_failure_terminates_process(self):
        procs = []

        def fake_popen(cmd, **kw):
            p = FakeProc(stdout_text=vault_json_line())
            procs.append(p)
            return p

        out = uke_viewer.open_vault_dir_in_uke(
            str(self.vault), uke_dir=str(self.uke), python_exe="py",
            open_window_fn=lambda url, title="": False, popen_fn=fake_popen,
        )
        self.assertFalse(out["ok"])
        self.assertEqual(len(uke_viewer.active_vault_sessions()), 0)
        self.assertTrue(procs[0].stdout.closed)

    def test_open_vault_missing_prerequisites(self):
        bad_popen = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应拉起进程"))
        self.assertFalse(uke_viewer.open_vault_dir_in_uke(
            str(self.td / "missing"), uke_dir=str(self.uke), python_exe="py", popen_fn=bad_popen
        )["ok"])
        with mock.patch.dict(os.environ, self._env_clean), \
                mock.patch.object(uke_viewer, "__file__", str(self.td / "iso" / "src" / "u.py")), \
                mock.patch.object(uke_viewer.os, "getcwd", return_value=str(self.td)):
            self.assertFalse(uke_viewer.open_vault_dir_in_uke(
                str(self.vault), uke_dir=str(self.td / "no-uks"), python_exe="py",
                popen_fn=bad_popen,
            )["ok"])
        with mock.patch.object(uke_viewer.sys, "frozen", True, create=True), \
                mock.patch.object(uke_viewer.shutil, "which", return_value=None):
            self.assertFalse(uke_viewer.open_vault_dir_in_uke(
                str(self.vault), uke_dir=str(self.uke), python_exe="", popen_fn=bad_popen
            )["ok"])

    def test_open_vault_stdout_timeout_stops_process(self):
        class SlowPipe:
            closed = False

            def readline(self):
                time.sleep(0.4)
                return ""

            def close(self):
                self.closed = True

        proc = FakeProc(stdout_text="")
        proc.stdout = SlowPipe()
        with mock.patch.object(uke_viewer, "READY_TIMEOUT_SECS", 0.05):
            out = uke_viewer.open_vault_dir_in_uke(
                str(self.vault), uke_dir=str(self.uke), python_exe="py",
                open_window_fn=lambda url, title="": True,
                popen_fn=lambda cmd, **kw: proc,
            )
        self.assertFalse(out["ok"])
        self.assertIn("超时", out["error"])
        self.assertFalse(proc._alive)

    def test_close_cleans_created_temp_index_dirs_and_atexit_registered_once(self):
        fake_temp_root = self.td / "temp-root"
        fake_temp_root.mkdir()
        # 预先存在的同前缀目录属于其它会话，不应被误删
        other_dir = fake_temp_root / "uke-vault-idx-other999"
        other_dir.mkdir()

        def fake_popen(cmd, **kw):
            (fake_temp_root / "uke-vault-idx-new777").mkdir(exist_ok=True)
            return FakeProc(stdout_text=vault_json_line())

        registered = []
        with mock.patch.object(uke_viewer.tempfile, "gettempdir", return_value=str(fake_temp_root)), \
                mock.patch.object(uke_viewer.atexit, "register", side_effect=lambda fn: registered.append(fn)), \
                mock.patch.object(uke_viewer, "_ATEXIT_HOOK_READY", False):
            r1 = uke_viewer.open_vault_dir_in_uke(
                str(self.vault), uke_dir=str(self.uke), python_exe="py",
                open_window_fn=lambda url, title="": True, popen_fn=fake_popen,
            )
            self.assertTrue(r1["ok"])
            self.assertEqual(len(registered), 1)
            self.assertEqual(registered[0], uke_viewer.close_all_vault_sessions)
            with mock.patch.object(uke_viewer.tempfile, "gettempdir", return_value=str(fake_temp_root)):
                uke_viewer.close_all_vault_sessions()
            self.assertFalse((fake_temp_root / "uke-vault-idx-new777").exists())
            self.assertTrue(other_dir.exists(), "不应清理非本会话创建的索引目录")


def bare_controller():
    return object.__new__(web_ui.DouyinWebController)


class WebUiDualRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.batch = self.td / "batch-001"
        (self.batch / "01_AI笔记").mkdir(parents=True)
        (self.batch / "01_AI笔记" / "note.md").write_text("# 标题\n正文内容 123456", encoding="utf-8")
        (self.batch / "pic.jpg").write_bytes(b"0123456789abcdef")
        self.outside = self.td / "outside.txt"
        self.outside.write_text("OUTSIDE-SECRET", encoding="utf-8")
        self.hp1 = self.td / "hp-a"
        self.hp2 = self.td / "hp-b"
        self.hp1.mkdir()
        self.hp2.mkdir()
        self.trashed = []
        self.opened_files = []
        mgr = media_gallery.GalleryManager(
            opener=lambda p: self.opened_files.append(p),
            revealer=lambda p: None,
            trasher=self._fake_trash,
        )
        self.ctrl = bare_controller()
        self.ctrl._gallery_mgr = mgr
        self.ctrl.last_batch = str(self.batch)
        self.srv, self.port, self.tok, _ = web_ui.create_server(controller=self.ctrl, token="test-tok-123")
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def _fake_trash(self, paths):
        self.trashed.extend(paths)
        return (True, "")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)
        local_srv = getattr(self.ctrl, "_gallery_local_srv", None)
        if local_srv is not None:
            local_srv.shutdown()
            local_srv.server_close()
        uke_viewer.close_all_vault_sessions()
        self._tmp.cleanup()

    def request(self, method, path, body=None, token=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = body if isinstance(body, (bytes, str)) else json.dumps(body, ensure_ascii=False)
            if isinstance(payload, str):
                payload = payload.encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(payload)))
        if token is not None:
            hdrs["X-Auth-Token"] = token
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def test_bare_controller_lazy_gallery_manager(self):
        c = bare_controller()
        self.assertFalse(hasattr(c, "_gallery_mgr"))
        mgr = c._ensure_gallery_manager()
        self.assertIsInstance(mgr, media_gallery.GalleryManager)
        self.assertIs(c._ensure_gallery_manager(), mgr)

    def test_gallery_page_get_and_head_and_unauthorized_index(self):
        code, hdrs, raw = self.request("GET", "/gallery/?sid=any")
        self.assertEqual(code, 200)
        self.assertIn("text/html", hdrs.get("Content-Type", ""))
        self.assertIn(b"window.__GALLERY_TOKEN__", raw)

        code, hdrs, raw = self.request("HEAD", "/gallery/")
        self.assertEqual(code, 200)
        self.assertEqual(raw, b"")

        # 无有效 sid 且无 token：拒绝访问扫描接口
        code, _, raw = self.request("GET", "/api/gallery/index?sid=nope")
        self.assertEqual(code, 403)

    def test_gallery_file_index_range_head_raw_and_sandbox(self):
        mgr = self.ctrl._ensure_gallery_manager()
        sid = mgr.register_roots([str(self.batch)], title="批次测试", profile="folder")
        rel_md = "01_AI笔记/note.md"

        code, _, raw = self.request("GET", f"/api/gallery/index?sid={sid}")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

        import urllib.parse as up
        qs = f"sid={sid}&path={up.quote(rel_md)}"
        code, hdrs, raw = self.request("GET", f"/api/gallery/file?{qs}")
        self.assertEqual(code, 200)
        self.assertIn("正文内容", raw.decode("utf-8"))

        code, hdrs, raw = self.request("GET", f"/api/gallery/file?{qs}", headers={"Range": "bytes=0-3"})
        self.assertEqual(code, 206)
        full = (self.batch / "01_AI笔记" / "note.md").read_bytes()
        self.assertEqual(raw, full[0:4])
        self.assertIn("Content-Range", hdrs)

        code, hdrs, raw = self.request("HEAD", f"/api/gallery/file?{qs}")
        self.assertEqual(code, 200)
        self.assertEqual(raw, b"")
        self.assertEqual(int(hdrs["Content-Length"]), len(full))

        # raw 分享流路径 /api/gallery/raw/<sid>/<rel>
        raw_path = f"/api/gallery/raw/{up.quote(sid)}/{up.quote(rel_md, safe='')}"
        code, _, raw = self.request("GET", raw_path)
        self.assertEqual(code, 200)
        self.assertIn("正文内容", raw.decode("utf-8"))

        # 路径穿越沙箱：禁止读取根目录外的 outside.txt
        for bad in ("../outside.txt", "..%2F..%2Foutside.txt"):
            code, _, raw = self.request("GET", f"/api/gallery/file?sid={sid}&path={bad}")
            self.assertIn(code, (400, 403, 404))
            self.assertNotIn(b"OUTSIDE-SECRET", raw)

    def test_gallery_trash_route_sandbox_and_auth(self):
        mgr = self.ctrl._ensure_gallery_manager()
        sid = mgr.register_roots([str(self.batch)], title="t", profile="folder")
        rel = "pic.jpg"
        # 有效 token + 根目录内文件：成功
        code, _, raw = self.request(
            "POST", "/api/gallery/trash",
            body={"sid": sid, "paths": [rel]}, token=self.tok,
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "trashed": 1})
        self.assertEqual(len(self.trashed), 1)

        # 根目录本身 / 越界路径被拒绝且不调 trasher
        self.trashed.clear()
        for bad_path in ("", "../outside.txt"):
            code, _, _ = self.request(
                "POST", "/api/gallery/trash",
                body={"sid": sid, "paths": [bad_path]}, token=self.tok,
            )
            self.assertEqual(code, 403)
        self.assertEqual(self.trashed, [])

        # 错误 token 且未知 sid：403
        code, _, _ = self.request(
            "POST", "/api/gallery/trash",
            body={"sid": "bogus", "paths": ["pic.jpg"]}, token="wrong",
        )
        self.assertEqual(code, 403)

    def test_open_folder_default_uke_and_token_guard(self):
        code, _, _ = self.request("POST", "/api/open-folder", body={}, token="bad")
        self.assertEqual(code, 403)
        with mock.patch.object(
            web_ui.uke_viewer, "open_vault_dir_in_uke",
            return_value={"ok": True, "url": "http://127.0.0.1:5000/?pure=1"},
        ) as m_uke, mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            code, _, raw = self.request("POST", "/api/open-folder", body={}, token=self.tok)
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(code, 200)
        self.assertEqual(res["via"], "uke")
        self.assertTrue(res["ok"])
        m_uke.assert_called_once()
        self.assertEqual(m_uke.call_args.args[0], str(self.batch))
        m_open.assert_not_called()

    def test_open_folder_uke_fail_falls_back_to_gallery_folder_profile(self):
        with mock.patch.object(
            web_ui.uke_viewer, "open_vault_dir_in_uke", return_value={"ok": False, "error": "no uke"}
        ), mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True) as m_win:
            res = self.ctrl.open_folder(mode="uke")
        self.assertEqual(res["via"], "gallery")
        sess = self.ctrl._ensure_gallery_manager().get_session(res["sid"])
        self.assertEqual(sess["profile"], "folder")
        self.assertEqual(sess["title"], "抖音收藏导出批次")
        self.assertEqual(sess["roots"], [str(self.batch.resolve())])
        m_win.assert_called_once()

    def test_open_folder_modes_and_final_explorer_fallback(self):
        with mock.patch.object(web_ui.uke_viewer, "open_vault_dir_in_uke") as m_uke, \
                mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=False), \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            res = self.ctrl.open_folder(mode="gallery")
            self.assertEqual(res["via"], "explorer")
            m_uke.assert_not_called()

        m_uke.reset_mock()
        with mock.patch.object(web_ui.uke_viewer, "open_vault_dir_in_uke", return_value={"ok": False}), \
                mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=False), \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            res = self.ctrl.open_folder()  # 默认 uke 失败 -> gallery 失败 -> explorer
            self.assertEqual(res["via"], "explorer")
            m_open.assert_called_with(str(self.batch))

        with mock.patch.object(web_ui.uke_viewer, "open_vault_dir_in_uke") as m_uke, \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            res = self.ctrl.open_folder(mode="explorer")
            self.assertEqual(res, {"ok": True, "via": "explorer"})
            m_uke.assert_not_called()

        self.ctrl.last_batch = str(self.td / "nope")
        self.assertEqual(self.ctrl.open_folder(), {"ok": False, "error": "目录不存在"})

    def test_open_kb_modes_and_fallback_chain(self):
        with mock.patch.object(web_ui.uke_viewer, "open_douyin_kb_in_uke", return_value={"ok": True}) as m_uke:
            self.assertEqual(self.ctrl.open_kb(str(self.batch)), {"ok": True, "via": "uke"})
            m_uke.assert_called_once()

        with mock.patch.object(web_ui.uke_viewer, "open_douyin_kb_in_uke", return_value={"ok": False, "error": "x"}), \
                mock.patch.object(web_ui.detect, "open_in_obsidian", return_value=True) as m_obs, \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            self.assertEqual(self.ctrl.open_kb(str(self.batch)), {"ok": True, "via": "obsidian"})
            m_open.assert_not_called()

        with mock.patch.object(web_ui.uke_viewer, "open_douyin_kb_in_uke", return_value={"ok": False}), \
                mock.patch.object(web_ui.detect, "open_in_obsidian", return_value=False), \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            self.assertEqual(self.ctrl.open_kb(str(self.batch)), {"ok": True, "via": "explorer"})
            m_open.assert_called_with(str(self.batch))

        with mock.patch.object(web_ui.uke_viewer, "open_douyin_kb_in_uke") as m_uke, \
                mock.patch.object(web_ui.detect, "open_in_obsidian", return_value=True):
            self.assertEqual(self.ctrl.open_kb(str(self.batch), mode="obsidian"), {"ok": True, "via": "obsidian"})
            m_uke.assert_not_called()

        with mock.patch.object(web_ui.uke_viewer, "open_douyin_kb_in_uke") as m_uke, \
                mock.patch.object(web_ui.detect, "open_in_obsidian") as m_obs, \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            self.assertEqual(self.ctrl.open_kb(str(self.batch), mode="explorer"), {"ok": True, "via": "explorer"})
            m_uke.assert_not_called()
            m_obs.assert_not_called()

        self.assertEqual(self.ctrl.open_kb(str(self.td / "no-kb")), {"ok": False, "error": "知识库目录不可用"})

        # 用 HTTP + mock startfile 验证真实路由分发
        with mock.patch.object(web_ui.os, "startfile", create=True):
            code, _, raw = self.request(
                "POST", "/api/settings/open-kb",
                body={"kb_dir": str(self.batch), "mode": "explorer"}, token=self.tok,
            )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["via"], "explorer")

    def test_homepage_open_folder_gallery_explorer_and_missing(self):
        with mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True):
            res = self.ctrl.homepage_open_folder(str(self.hp1), name="创作者甲")
        self.assertEqual(res["via"], "gallery")
        sess = self.ctrl._ensure_gallery_manager().get_session(res["sid"])
        self.assertEqual(sess["profile"], "douyin")
        self.assertEqual(sess["title"], "创作者甲")

        with mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=False), \
                mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            res = self.ctrl.homepage_open_folder(str(self.hp1), name="创作者甲")
            self.assertEqual(res["via"], "explorer")
            m_open.assert_called_with(str(self.hp1))

        with mock.patch.object(web_ui.os, "startfile", create=True) as m_open:
            code, _, raw = self.request(
                "POST", "/api/homepage/open-folder",
                body={"dest": str(self.hp1), "mode": "explorer"}, token=self.tok,
            )
        self.assertEqual(json.loads(raw.decode("utf-8"))["via"], "explorer")

        code, _, raw = self.request(
            "POST", "/api/homepage/open-folder",
            body={"dest": str(self.td / "missing")}, token=self.tok,
        )
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": False, "error": "目录不存在"})

    def _mock_hp_cfg(self):
        cfg = {
            "homepage_monitor": {
                "enabled": True,
                "targets": [
                    {"id": "t-a", "name": "甲", "url": "https://example.com/a", "dest": str(self.hp1)},
                    {"id": "t-b", "name": "乙", "url": "https://example.com/b", "dest": str(self.hp2)},
                    {"id": "t-c", "name": "丙", "url": "https://example.com/c", "dest": str(self.td / "missing")},
                ],
            }
        }
        snap = {
            "targets": [
                {"id": "t-a", "target_dir": str(self.hp1)},
                {"id": "t-b", "target_dir": str(self.hp2)},
                {"id": "t-c", "target_dir": str(self.td / "missing")},
            ]
        }
        return cfg, snap

    def test_homepage_open_gallery_multi_root_and_initial_group(self):
        cfg, snap = self._mock_hp_cfg()
        with mock.patch.object(web_ui.config, "load", return_value=cfg), \
                mock.patch.object(web_ui.homepage_monitor, "refresh_counts", return_value=snap), \
                mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True):
            res = self.ctrl.homepage_open_gallery()
            self.assertTrue(res["ok"])
            self.assertEqual(res["via"], "gallery")
            self.assertEqual(res["count"], 2)
            sess = self.ctrl._ensure_gallery_manager().get_session(res["sid"])
            self.assertEqual(len(sess["roots"]), 2)
            self.assertEqual(sess["title"], "主页日更画廊")
            self.assertEqual(sess["profile"], "douyin")

            # initial_target_id 映射为对应多根分组 @index
            r2 = self.ctrl.homepage_open_gallery(initial_target_id="t-b")
            self.assertEqual(r2["initial_group"], "@1")
            s2 = self.ctrl._ensure_gallery_manager().get_session(r2["sid"])
            self.assertEqual(s2["initial_group"], "@1")
            self.assertIn("group=%401", r2["url"])

            # 显式 initial_group 优先
            r3 = self.ctrl.homepage_open_gallery(initial_target_id="t-b", initial_group="@0")
            self.assertEqual(r3["initial_group"], "@0")

    def test_homepage_open_gallery_passes_friendly_name_and_latest_new(self):
        cfg, snap = self._mock_hp_cfg()
        snap["targets"][0]["current_new_count"] = 7
        snap["targets"][1]["current_new_count"] = 0
        with mock.patch.object(web_ui.config, "load", return_value=cfg), \
                mock.patch.object(web_ui.homepage_monitor, "refresh_counts", return_value=snap), \
                mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True):
            res = self.ctrl.homepage_open_gallery()
            self.assertTrue(res["ok"])
            mgr = self.ctrl._ensure_gallery_manager()
            payload = mgr.scan_session(res["sid"])
            self.assertEqual(payload["totalNew"], 7)
            by_id = {g["id"]: g for g in payload["groups"]}
            self.assertEqual(by_id["@0"]["name"], "甲")
            self.assertEqual(by_id["@0"]["latestNew"], 7)
            self.assertEqual(by_id["@1"]["name"], "乙")
            self.assertEqual(by_id["@1"]["latestNew"], 0)

    def test_homepage_open_gallery_no_valid_dirs_and_route(self):
        cfg, snap = self._mock_hp_cfg()
        cfg["homepage_monitor"]["targets"] = [cfg["homepage_monitor"]["targets"][2]]
        snap["targets"] = [snap["targets"][2]]
        with mock.patch.object(web_ui.config, "load", return_value=cfg), \
                mock.patch.object(web_ui.homepage_monitor, "refresh_counts", return_value=snap), \
                mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True) as m_win:
            res = self.ctrl.homepage_open_gallery()
            self.assertFalse(res["ok"])
            self.assertTrue(res["error"])
            m_win.assert_not_called()

        cfg2, snap2 = self._mock_hp_cfg()
        with mock.patch.object(web_ui.config, "load", return_value=cfg2), \
                mock.patch.object(web_ui.homepage_monitor, "refresh_counts", return_value=snap2), \
                mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True):
            code, _, raw = self.request(
                "POST", "/api/homepage/open-gallery", body={"initial_target_id": "t-a"}, token=self.tok,
            )
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 2)

    def test_standalone_bare_controller_lazy_local_gallery_server(self):
        c = bare_controller()
        c.last_batch = str(self.batch)
        try:
            with mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True):
                res = c.open_folder(mode="gallery")
            self.assertTrue(res["ok"])
            self.assertIn("127.0.0.1", res["url"])
            self.assertIsNotNone(c._gallery_local_srv)
            # 本地临时画廊服务可正常返回 index
            import urllib.parse as up
            q = up.parse_qs(up.urlparse(res["url"]).query)
            sid = q["sid"][0]
            tok = q.get("token", [""])[0]
            port = up.urlparse(res["url"]).port
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", f"/api/gallery/index?sid={sid}&token={up.quote(tok)}")
                r = conn.getresponse()
                self.assertEqual(r.status, 200)
                self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])
            finally:
                conn.close()
        finally:
            if getattr(c, "_gallery_local_srv", None) is not None:
                c._gallery_local_srv.shutdown()
                c._gallery_local_srv.server_close()


class BuildAndStaticSafetyTests(unittest.TestCase):
    def test_build_py_hidden_imports_and_ui_add_data(self):
        build_py = ROOT / "build" / "build.py"
        tree = ast.parse(build_py.read_text(encoding="utf-8"))
        hidden = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in (
                "media_gallery", "uke_viewer",
            ):
                hidden.append(node.value)
        self.assertIn("media_gallery", hidden)
        self.assertIn("uke_viewer", hidden)

        import importlib.util
        spec = importlib.util.spec_from_file_location("dy_build_check", str(build_py))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        args = mod.add_data(str(SRC / "ui"), "ui")
        flat = " ".join(args).replace("\\", "/")
        self.assertIn("src/ui/gallery/index.html", flat)

    def test_homepage_trash_button_and_confirm_modal_static(self):
        app_js = (SRC / "ui" / "app.js").read_text(encoding="utf-8")
        app_css = (SRC / "ui" / "app.css").read_text(encoding="utf-8")
        self.assertIn(".hp-icon-btn.danger", app_css)
        self.assertIn("trash_folder: true", app_js)
        self.assertIn('makeHpIcon("trash")', app_js)
        self.assertIn("人物栏", app_js)
        self.assertIn("回收站", app_js)
        self.assertIn("画廊", app_js)
        self.assertIn("确认清空并移入回收站", app_js)

    def test_homepage_delete_target_trash_folder_and_safety_guards(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dir_a = base / "creator_a"
            dir_b = base / "creator_b"
            shared_parent = base / "shared"
            dir_a.mkdir()
            dir_b.mkdir()
            shared_parent.mkdir()
            (dir_a / "sample.mp4").write_bytes(b"123")

            state = {
                "targets": {
                    "t-a": {"ok": True, "new_count": 1},
                    "t-b": {"ok": True, "new_count": 0},
                }
            }
            cfg = {
                "project_dir": str(base / "proj"),
                "kb_dir": str(base / "kb"),
                "dest": str(base / "out"),
                "homepage_monitor": {
                    "enabled": True,
                    "targets": [
                        {"id": "t-a", "name": "甲", "url": "https://example.com/a", "dest": str(dir_a), "in_place": True},
                        {"id": "t-b", "name": "乙", "url": "https://example.com/b", "dest": str(dir_b), "in_place": True},
                        {"id": "t-s", "name": "共享父", "url": "https://example.com/s", "dest": str(shared_parent), "in_place": False},
                    ],
                },
            }
            saved_cfgs = []

            def fake_save_cfg(new_cfg):
                saved_cfgs.append(json.loads(json.dumps(new_cfg)))
                cfg.clear()
                cfg.update(new_cfg)

            def fake_snap(_cfg=None):
                return {
                    "targets": [
                        {"id": t["id"], "target_dir": t["dest"], "subdir": "", "dest_exists": True}
                        for t in cfg["homepage_monitor"]["targets"]
                    ]
                }

            ctrl = object.__new__(web_ui.DouyinWebController)
            ctrl.lock = threading.Lock()
            ctrl.hp_busy = False
            ctrl.homepage_refresh = lambda: {}
            ctrl._hp_gallery_sids = set()
            mgr = media_gallery.GalleryManager(cache_dir=str(base / "thumbs"))
            ctrl._gallery_mgr = mgr
            sid = mgr.register_roots([str(dir_a), str(dir_b)], title="主页日更画廊", profile="douyin")
            ctrl._hp_gallery_sids.add(sid)

            trashed = []

            def ok_trash(paths):
                trashed.extend(paths)
                return True, ""

            with mock.patch.object(web_ui.config, "load", side_effect=lambda: json.loads(json.dumps(cfg))), \
                    mock.patch.object(web_ui.config, "save", side_effect=fake_save_cfg), \
                    mock.patch.object(web_ui.homepage_monitor, "refresh_counts", side_effect=fake_snap), \
                    mock.patch.object(web_ui.homepage_monitor, "load_state", return_value=state), \
                    mock.patch.object(web_ui.homepage_monitor, "save_state", side_effect=lambda s: None):
                # 1) 共享父目录无专属子目录：拒绝删除且不删配置
                r_shared = ctrl.homepage_delete_target("t-s", trash_folder=True, trasher=ok_trash)
                self.assertFalse(r_shared["ok"])
                self.assertIn("共享父目录", r_shared["error"])
                self.assertEqual(trashed, [])

                # 2) 巡检忙碌时拒绝
                ctrl.hp_busy = True
                r_busy = ctrl.homepage_delete_target("t-a", trash_folder=True, trasher=ok_trash)
                self.assertFalse(r_busy["ok"])
                self.assertEqual(trashed, [])
                ctrl.hp_busy = False

                # 3) trasher 失败时不删配置
                r_fail = ctrl.homepage_delete_target("t-a", trash_folder=True, trasher=lambda ps: (False, "被占用"))
                self.assertFalse(r_fail["ok"])
                self.assertIn("被占用", r_fail["error"])
                self.assertEqual(len(cfg["homepage_monitor"]["targets"]), 3)

                # 4) trash_folder=False 仅删配置不调 trasher
                r_cfg_only = ctrl.homepage_delete_target("t-s", trash_folder=False, trasher=ok_trash)
                self.assertTrue(r_cfg_only["ok"])
                self.assertEqual(trashed, [])
                self.assertEqual(len(cfg["homepage_monitor"]["targets"]), 2)

                # 5) trash_folder=True 正常删除人物栏 + 移入回收站 + 清理 state + 注销画廊会话
                r_ok = ctrl.homepage_delete_target("t-a", trash_folder=True, trasher=ok_trash)
                self.assertTrue(r_ok["ok"])
                self.assertEqual(trashed, [str(dir_a.resolve())])
                self.assertEqual(r_ok["trashed_folder"], str(dir_a.resolve()))
                self.assertNotIn("t-a", state["targets"])
                self.assertEqual([t["id"] for t in cfg["homepage_monitor"]["targets"]], ["t-b"])
                self.assertFalse(mgr.has_session(sid))
                self.assertEqual(ctrl._hp_gallery_sids, set())

    def test_config_uke_dir_backward_compatible(self):
        import config as cfg_mod
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "settings.json"
            p.write_text('{"kb_dir": "K"}', encoding="utf-8")
            data = cfg_mod.load(str(p))
            self.assertEqual(data["uke_dir"], "")
            data["uke_dir"] = str(Path(td) / "uke")
            cfg_mod.save(data, str(p))
            reloaded = cfg_mod.load(str(p))
            self.assertEqual(reloaded["uke_dir"], str(Path(td) / "uke"))
            self.assertEqual(reloaded["kb_dir"], "K")

    def test_no_personal_absolute_drive_paths_in_sources(self):
        import re
        for rel in ("src/uke_viewer.py", "src/web_ui.py", "src/config.py", "src/ui/app.js", "src/ui/index.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"(?<![A-Za-z0-9])[A-Za-z]:[\\\\/]", text),
                f"{rel} 含硬编码盘符路径",
            )

    def test_frontend_dual_entry_markers(self):
        html = (SRC / "ui" / "index.html").read_text(encoding="utf-8")
        js = (SRC / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="btn-open-folder"', html)
        self.assertIn('aria-label="在资源管理器中打开原文件夹"', html)
        self.assertIn('id="btn-hp-gallery"', html)
        self.assertIn("/api/homepage/open-gallery", js)
        self.assertIn('contextmenu', js)
        self.assertIn('mode: "explorer"', js)


if __name__ == "__main__":
    unittest.main()

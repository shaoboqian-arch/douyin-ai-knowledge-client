# -*- coding: utf-8 -*-
"""公开仓净化门禁 tests/verify_public_safe.py 的离线正反例单测。

全部样本在临时目录里合成：假 exe、假便携版 zip、假说明文档。
模拟的个人路径与 wxid 在运行时拼接，避免本文件自身被门禁当成命中。
不读取本机敏感词名单内容，不访问网络。
"""
import importlib.util
import os
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("verify_public_safe", os.path.join(HERE, "verify_public_safe.py"))
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

APP = "抖音收藏整理"
VERSION = "9.9.9"
FAKE_SECRETS = ["synthetic-local-term"]


def fake_user_path():
    return "C:" + "\\" + "Users" + "\\" + "demo_user" + "\\" + "Desktop"


def fake_wxid():
    return "wxid_" + "fake123456"


def allowed_entries():
    return {
        f"{APP}/{APP}.exe": b"MZ fake portable exe, clean",
        f"{APP}/说明.md": "# 说明\n纯合成样本\n".encode("utf-8"),
        f"{APP}/版本.txt": b"9.9.9\n",
    }


class ArtifactCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dist = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write_exe(self, payload=b"MZ fake setup exe, clean"):
        with open(os.path.join(self.dist, f"{APP}-Setup-V{VERSION}.exe"), "wb") as f:
            f.write(payload)

    def write_zip(self, entries):
        with zipfile.ZipFile(os.path.join(self.dist, f"{APP}-V{VERSION}-便携版.zip"), "w") as z:
            for name, data in entries.items():
                z.writestr(name, data)

    def scan(self, require=False):
        problems, _ = gate.scan_artifacts(FAKE_SECRETS, VERSION, dist_dir=self.dist)
        return problems


class TestArtifacts(ArtifactCase):
    def test_clean_sample_passes(self):
        self.write_exe()
        self.write_zip(allowed_entries())
        self.assertEqual(self.scan(), [])

    def test_personal_path_in_setup_exe_is_blocked(self):
        self.write_exe(b"MZ " + fake_user_path().encode("utf-8") + b" end")
        self.write_zip(allowed_entries())
        problems = self.scan()
        self.assertTrue(any("绝对路径" in p for p in problems), problems)

    def test_personal_path_utf16_in_portable_exe_is_blocked(self):
        entries = allowed_entries()
        entries[f"{APP}/{APP}.exe"] = b"MZ" + fake_user_path().encode("utf-16-le")
        self.write_exe()
        self.write_zip(entries)
        problems = self.scan()
        self.assertTrue(any("绝对路径" in p for p in problems), problems)

    def test_synthetic_wxid_is_blocked(self):
        entries = allowed_entries()
        entries[f"{APP}/说明.md"] = ("账号 " + fake_wxid()).encode("utf-8")
        self.write_exe()
        self.write_zip(entries)
        problems = self.scan()
        self.assertTrue(any("wxid" in p for p in problems), problems)

    def test_local_list_term_is_blocked_without_printing_it(self):
        self.write_exe(b"MZ " + FAKE_SECRETS[0].encode("utf-8"))
        self.write_zip(allowed_entries())
        problems = self.scan()
        self.assertTrue(any("名单" in p for p in problems), problems)
        self.assertFalse(any(FAKE_SECRETS[0] in p for p in problems), problems)

    def test_out_of_whitelist_zip_entry_is_blocked(self):
        entries = allowed_entries()
        entries[f"{APP}/data/extra.json"] = b"{}"
        self.write_exe()
        self.write_zip(entries)
        problems = self.scan()
        self.assertTrue(any("非预期文件" in p for p in problems), problems)

    def test_missing_artifacts_still_fail(self):
        problems = self.scan()
        self.assertTrue(any("缺少" in p for p in problems), problems)


class TestPublicCopy(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = gate.ROOT
        gate.ROOT = self.root

    def tearDown(self):
        gate.ROOT = self._old_root
        self._tmp.cleanup()

    def put(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def put_version(self, version=VERSION):
        self.put("src/common.py", f'VERSION = "{version}"   # 合成\n')

    def put_docs(self, version=VERSION):
        self.put("README.md", f"![Version](https://img.shields.io/badge/version-V{version}-blue.svg)\n"
                              f"下载 {APP}-Setup-V{version}.exe\n")
        self.put("dist/README.md", f"# {APP} V{version}\n\ndy_report\n")
        self.put("build/README.template.md", "V{VERSION}\n\ndy_report\n")
        self.put("src/installer.py", "# 合成\n")
        self.put("build/build.py", "dy_report\n《导出报告.md》\n每条收藏约 1 秒\n")
        self.put("docs/工程说明.md", f"# {APP} · V{version}\n\n15/15 PASS\n")

    def test_version_is_read_from_common(self):
        self.put_version()
        self.assertEqual(gate.current_version(), VERSION)

    def test_consistent_copy_passes(self):
        self.put_docs()
        self.assertEqual(gate.scan_public_copy(VERSION), [])

    def test_stale_dist_readme_version_is_blocked(self):
        self.put_docs()
        self.put("dist/README.md", f"# {APP} V9.9.8\n\ndy_report\n")
        problems = gate.scan_public_copy(VERSION)
        self.assertTrue(any("dist/README.md" in p for p in problems), problems)


class TestHookInstaller(unittest.TestCase):
    def test_template_is_versioned_and_has_no_user_path(self):
        root = os.path.dirname(HERE)
        with open(os.path.join(root, "scripts", "hooks", "pre-push"), "rb") as f:
            data = f.read()
        self.assertTrue(data.startswith(b"#!/bin/sh"))
        self.assertNotIn(b"\r\n", data)
        text = data.decode("utf-8")
        self.assertIn("tests/verify_public_safe.py", text)
        self.assertIn("SKIP_PUBLIC_CHECK", text)
        self.assertNotIn("/" + "Users/", text)
        self.assertNotIn("\\" + "Users" + "\\", text)
        self.assertTrue(os.path.isfile(os.path.join(root, "scripts", "install_git_hooks.py")))


class TestMainModes(unittest.TestCase):
    """默认模式（本机）与 --ci 模式（干净克隆）的入口行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = gate.ROOT
        self._old_list = gate.LOCAL_LIST_PATH
        self._old_git = gate.git
        self._old_tracked = gate.tracked_files
        gate.ROOT = self.root
        gate.LOCAL_LIST_PATH = os.path.join(self.root, "tests", "public_safe.local.txt")
        gate.results = []
        self.files = ["README.md", "dist/README.md", "build/README.template.md",
                      "src/installer.py", "build/build.py", "docs/工程说明.md",
                      "src/common.py"]
        gate.tracked_files = lambda: list(self.files)
        gate.git = lambda *args: (
            "abc1234 test@users.noreply.github.com test@users.noreply.github.com"
            if args and args[0] == "log" else ""
        )
        self.put("src/common.py", f'VERSION = "{VERSION}"\n')
        self.put_docs()

    def tearDown(self):
        gate.ROOT = self._old_root
        gate.LOCAL_LIST_PATH = self._old_list
        gate.git = self._old_git
        gate.tracked_files = self._old_tracked
        gate.results = []
        self._tmp.cleanup()

    def put(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def put_docs(self):
        self.put("README.md", f"![Version](https://img.shields.io/badge/version-V{VERSION}-blue.svg)\n"
                              f"下载 {APP}-Setup-V{VERSION}.exe\n")
        self.put("dist/README.md", f"# {APP} V{VERSION}\n\ndy_report\n")
        self.put("build/README.template.md", "V{VERSION}\n\ndy_report\n")
        self.put("src/installer.py", "# 合成\n")
        self.put("build/build.py", "dy_report\n《导出报告.md》\n每条收藏约 1 秒\n")
        self.put("docs/工程说明.md", f"# {APP} · V{VERSION}\n\n15/15 PASS\n")

    def put_local_list(self, terms=("synthetic-local-term",)):
        self.put("tests/public_safe.local.txt", "\n".join(terms) + "\n")

    def put_artifacts(self):
        with open(os.path.join(self.root, "dist", f"{APP}-Setup-V{VERSION}.exe"), "wb") as f:
            f.write(b"MZ clean setup")
        with zipfile.ZipFile(os.path.join(self.root, "dist", f"{APP}-V{VERSION}-便携版.zip"), "w") as z:
            for name, data in allowed_entries().items():
                z.writestr(name, data)

    def run_main(self, argv):
        import contextlib
        import io
        gate.results = []
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = gate.main(argv)
        return rc, buf.getvalue()

    def test_default_mode_passes_all_eleven_checks(self):
        self.put_local_list()
        self.put_artifacts()
        rc, out = self.run_main([])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(gate.results), 11, out)
        self.assertTrue(all(ok for _n, ok in gate.results), out)
        self.assertIn("合计 11 项 · 失败 0", out)

    def test_default_mode_fails_without_local_list(self):
        self.put_artifacts()
        rc, out = self.run_main([])
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL 已配置本机敏感词名单", out)

    def test_default_mode_fails_without_artifacts(self):
        self.put_local_list()
        rc, out = self.run_main([])
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL 安装包与便携版没有夹带本机信息", out)

    def test_ci_mode_passes_without_local_list_and_artifacts(self):
        rc, out = self.run_main(["--ci"])
        self.assertEqual(rc, 0, out)
        self.assertNotIn("FAIL", out)
        self.assertEqual(len(gate.results), 8, out)
        self.assertEqual(out.count("SKIP"), 2, out)
        for name in ("没有非白名单邮箱", "没有带真实用户名的绝对路径", "没有手机号",
                     "构建产物与验证输出未被跟踪", "本机敏感词名单未被跟踪",
                     "所有提交作者都是 GitHub noreply", "所有标签都在当前历史内",
                     "对外材料版本与动作名一致"):
            self.assertTrue(any(n == name and ok for n, ok in gate.results), name)

    def test_ci_mode_still_blocks_private_content(self):
        self.put("notes.md", "mail someone@" + "corp.example.net\n" + fake_user_path() + "\n"
                 + "tel 1" + "3" + "800138000\n")
        self.files.append("notes.md")
        rc, out = self.run_main(["--ci"])
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL 没有非白名单邮箱", out)
        self.assertIn("FAIL 没有带真实用户名的绝对路径", out)
        self.assertIn("FAIL 没有手机号", out)

    def test_ci_mode_blocks_stale_public_copy(self):
        self.put("dist/README.md", f"# {APP} V9.9.8\n\ndy_report\n")
        rc, out = self.run_main(["--ci"])
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL 对外材料版本与动作名一致", out)

    def test_unknown_flag_is_usage_error(self):
        rc, out = self.run_main(["--bogus"])
        self.assertEqual(rc, 2, out)
        self.assertIn("用法", out)


if __name__ == "__main__":
    unittest.main()

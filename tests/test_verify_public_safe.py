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


if __name__ == "__main__":
    unittest.main()

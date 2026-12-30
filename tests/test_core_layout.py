# -*- coding: utf-8 -*-
"""薄门面布局、API 导出兼容、monkeypatch 穿透与 PyInstaller 静态导入守卫。

纯离线：只解析本仓源码与 build/douyin_sync.spec AST，不执行 PyInstaller、不打包、不读真实数据。
"""
from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import engine  # noqa: E402
import homepage_monitor  # noqa: E402

ENGINE_PKG_DIR = SRC / "engine_pkg"
HM_PKG_DIR = SRC / "homepage_monitor_pkg"
SPEC_PATH = ROOT / "build" / "douyin_sync.spec"

ENGINE_SUBMODULES = ("base.py", "locks.py", "status.py", "maintenance.py", "sync_ops.py", "retry_ops.py")
HM_SUBMODULES = ("base.py", "files.py", "runner.py", "ops.py")

# 拆分前 engine.py 内定义的 31 个常量/类/函数（VERSION 由 common 导入并在门面原样导出）
ENGINE_DEFINED_NAMES = (
    "STATE_NAME", "LOG_DIR", "safe_call", "_emit", "_say", "_now", "parse_range",
    "batch_label", "_unique_batch", "_write_state", "read_state", "load_rows",
    "load_concepts", "_atomic_write_text", "_atomic_dump_json",
    "_project_mutex_name", "_mutex_open", "_weekly_lock_check", "lock_status", "ProjectLock",
    "status", "preflight",
    "cleanup_orphans", "_rollback_bad_raw", "_run_rebuild_phase",
    "sync", "_sync_locked", "export_only",
    "retry", "_retry_locked", "transcribe_missing",
)
HM_DEFINED_NAMES = (
    "TIMEOUT_SECS", "MAX_NEW_FILES", "CREATE_NO_WINDOW", "AWEME_RE", "SEC_UID_RE",
    "VIDEO_EXTS", "IMAGE_EXTS", "_FAST_PROBE_SCRIPT",
    "_hidden_popen_kwargs", "_parse_dt", "_extract_sec_uid", "cooldown_hours", "compute_due_info",
    "_incremental_earliest", "_earliest_to_timestamp", "state_path", "load_state", "save_state",
    "_now_str", "_sha256_bytes", "_safe_mark", "_sanitize_mark", "_detect_target_subdir",
    "seed_existing_aweme_ids", "_unique_dest_path", "_move_staged_into_dest",
    "resolve_cookie_path", "resolve_relogin_script", "_read_cookie_nonempty", "_snapshot_files",
    "_count_files", "_atomic_write_bytes", "_recover_backup_if_needed", "_wait_process",
    "refresh_counts", "_parse_legacy_output", "run_target", "_fast_probe_targets",
    "_update_streak", "_run_post_sync_hook", "run_all", "refresh_cookie",
)


def _top_level_from_imports(path: Path, prefix: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").startswith(prefix):
            for alias in node.names:
                names.add(alias.name)
    return names


def _local_module_index() -> dict[str, Path]:
    idx: dict[str, Path] = {}
    for py in SRC.glob("*.py"):
        idx[py.stem] = py
    for pkg in (ENGINE_PKG_DIR, HM_PKG_DIR):
        if pkg.is_dir():
            for py in pkg.glob("*.py"):
                key = f"{pkg.name}" if py.stem == "__init__" else f"{pkg.name}.{py.stem}"
                idx[key] = py
    return idx


class CoreFacadeLayoutTests(unittest.TestCase):
    def test_facades_are_thin_and_marked(self):
        for path, marker in (
            (SRC / "engine.py", "_ENGINE_FACADE"),
            (SRC / "homepage_monitor.py", "_HOMEPAGE_MONITOR_FACADE"),
        ):
            text = path.read_text(encoding="utf-8")
            lines = text.splitlines()
            self.assertLessEqual(len(lines), 300, f"{path.name} 门面膨胀到 {len(lines)} 行")
            self.assertIn(marker, text)
            tree = ast.parse(text)
            for node in tree.body:
                self.assertNotIn(type(node).__name__, ("If", "Try", "FunctionDef", "ClassDef"),
                                 f"{path.name} 顶层出现非薄门面结构 {type(node).__name__}")

    def test_subpackage_modules_exist(self):
        self.assertTrue((ENGINE_PKG_DIR / "__init__.py").is_file())
        self.assertTrue((HM_PKG_DIR / "__init__.py").is_file())
        for name in ENGINE_SUBMODULES:
            self.assertTrue((ENGINE_PKG_DIR / name).is_file(), f"缺少 engine_pkg/{name}")
        for name in HM_SUBMODULES:
            self.assertTrue((HM_PKG_DIR / name).is_file(), f"缺少 homepage_monitor_pkg/{name}")

    def test_top_level_static_from_imports_cover_all_defined_symbols(self):
        eng_static = _top_level_from_imports(SRC / "engine.py", "engine_pkg.")
        hm_static = _top_level_from_imports(SRC / "homepage_monitor.py", "homepage_monitor_pkg.")
        self.assertEqual(set(ENGINE_DEFINED_NAMES) - eng_static, set())
        self.assertEqual(set(HM_DEFINED_NAMES) - hm_static, set())

    def test_no_dynamic_import_hiding_in_facades_or_submodules(self):
        files = [SRC / "engine.py", SRC / "homepage_monitor.py"]
        files += list(ENGINE_PKG_DIR.glob("*.py")) + list(HM_PKG_DIR.glob("*.py"))
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.assertFalse(any(a.name == "importlib" or a.name.startswith("importlib.") for a in node.names),
                                     f"{path.name} 使用 importlib")
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(node.module.startswith("importlib"), f"{path.name} 使用 importlib")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, ("__import__", "import_module", "eval", "exec"),
                                     f"{path.name} 使用动态执行 {node.func.id}")

    def test_public_and_private_symbol_surface_complete(self):
        for name in ENGINE_DEFINED_NAMES + ("VERSION", "dt", "os", "json", "ctypes", "config", "manifest"):
            self.assertTrue(hasattr(engine, name), f"engine 缺少符号 {name}")
        for name in HM_DEFINED_NAMES + ("engine", "config", "detect", "data_dir", "subprocess", "re"):
            self.assertTrue(hasattr(homepage_monitor, name), f"homepage_monitor 缺少符号 {name}")
        self.assertEqual(engine.STATE_NAME, "_整理状态.json")
        self.assertEqual(engine.LOG_DIR, "_日志")
        self.assertTrue(hasattr(homepage_monitor.AWEME_RE, "findall"))

    def test_monkeypatch_private_constant_and_function_pierce(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(engine, "STATE_NAME", "_自定义状态.json"):
            p = engine._write_state(td, {"ok": True})
            self.assertTrue(p.endswith("_自定义状态.json"))
            self.assertTrue((Path(td) / "_自定义状态.json").is_file())

    def test_monkeypatch_read_state_follows_patched_state_name(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(engine, "STATE_NAME", "_自定义状态.json"):
            engine._write_state(td, {"ok": True})
            self.assertEqual(engine.read_state(td), {"ok": True})

    def test_pyinstaller_spec_static_trace_reaches_all_submodules(self):
        spec_tree = ast.parse(SPEC_PATH.read_text(encoding="utf-8"))
        analysis_calls = [n for n in ast.walk(spec_tree)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "Analysis"]
        self.assertEqual(len(analysis_calls), 1, "spec 中应恰有 1 个 Analysis 调用")
        call = analysis_calls[0]
        kw = {k.arg: ast.literal_eval(k.value) for k in call.keywords if k.arg in ("pathex", "hiddenimports")}
        pathex = kw.get("pathex") or []
        hiddenimports = kw.get("hiddenimports") or []
        self.assertIn("homepage_monitor", hiddenimports, "spec hiddenimports 不应丢 homepage_monitor")
        src_abs = str(SRC.resolve())
        self.assertTrue(any(Path(p).resolve() == Path(src_abs) for p in pathex),
                        f"spec pathex 未包含 src：{pathex}")

        idx = _local_module_index()
        entry = ast.literal_eval(call.args[0])[0]  # ['G:/.../src/app.py']
        self.assertEqual(Path(entry).name, "app.py")

        # BFS 模拟 PyInstaller 静态 Import 图（按模块名解析到本仓 src 内的模块）
        queue: list[str] = ["app"]
        queue.extend(h for h in hiddenimports if h in idx)
        seen: set[str] = set()
        while queue:
            mod = queue.pop(0)
            if mod in seen:
                continue
            seen.add(mod)
            # 包的父包也进入图
            if "." in mod:
                queue.append(mod.split(".", 1)[0])
            path = idx.get(mod)
            if path is None or not path.is_file():
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        for cand in _candidate_prefixes(a.name):
                            if cand in idx:
                                queue.append(cand)
                                break
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    base = node.module or ""
                    for cand in _candidate_prefixes(base):
                        if cand in idx:
                            queue.append(cand)
                            break
                    for a in node.names:
                        sub = f"{base}.{a.name}" if base else a.name
                        if sub in idx:
                            queue.append(sub)

        self.assertIn("engine", seen)
        self.assertIn("homepage_monitor", seen)
        expected_pkg_mods = {
            "engine_pkg",
            *(f"engine_pkg.{Path(n).stem}" for n in ENGINE_SUBMODULES),
            "homepage_monitor_pkg",
            *(f"homepage_monitor_pkg.{Path(n).stem}" for n in HM_SUBMODULES),
        }
        missing = sorted(m for m in expected_pkg_mods if m not in seen)
        self.assertEqual(missing, [], "PyInstaller 静态导入图不可达子模块：" + ", ".join(missing))


def _candidate_prefixes(dotted: str) -> list[str]:
    if not dotted:
        return []
    parts = dotted.split(".")
    return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]


if __name__ == "__main__":
    unittest.main()

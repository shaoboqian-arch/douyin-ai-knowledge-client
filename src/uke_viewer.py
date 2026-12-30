# -*- coding: utf-8 -*-
"""UKE 知识中枢轻量桥接模块（纯标准库 + 内置画廊窗口，零硬编码个人路径）。

两种打开方式：
1. 总库纯净视图：open_ui.py --pure --system douyin-fav --title <title>（复用 UKE 常驻服务）；
2. 单目录只读会话：open_ui.py --vault-dir <dir> --title <title> --no-window（独立临时索引），
   读取 stdout 首行 JSON 的 url 后用内置画廊窗口容器拉起应用窗口，并在进程内托管生命周期。
"""
from __future__ import annotations

import atexit
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

import media_gallery

DEFAULT_UKE_TITLE = "抖音收藏资料库"
READY_TIMEOUT_SECS = 30.0
CLOSE_TIMEOUT_SECS = 5.0
_KB_RUN_TIMEOUT_SECS = 90
_VAULT_TEMP_PREFIX = "uke-vault-idx-"

_VAULT_LOCK = threading.RLock()
_VAULT_SESSIONS: dict = {}
_ATEXIT_HOOK_READY = False


def _is_uke_root(path) -> bool:
    if not path or not isinstance(path, (str, os.PathLike)):
        return False
    p = os.fspath(path).strip()
    if not p or not os.path.isdir(p):
        return False
    return (
        os.path.isfile(os.path.join(p, "open_ui.py"))
        and os.path.isfile(os.path.join(p, "src", "uke_hub", "ui_server.py"))
    )


def find_uke_dir(configured: str = "", extra_hints=None) -> str:
    """按优先级探测 UKE 仓库根目录（须同时含 open_ui.py 与 src/uke_hub/ui_server.py）。"""
    raw_candidates = []
    if configured and str(configured).strip():
        raw_candidates.append(str(configured).strip())
    for env_key in ("UKE_HOME", "UKE_REPO_DIR"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            raw_candidates.append(val)
    hints = list(extra_hints or [])
    for hint in hints:
        h = str(hint or "").strip()
        if h:
            raw_candidates.append(h)
            raw_candidates.append(os.path.join(h, "uke-knowledge-hub"))

    # 相对探测：当前项目/仓库同级目录、上级目录、cwd 同级目录下的通用目录名
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cwd = os.path.abspath(os.getcwd())
    bases = [
        os.path.dirname(repo_root),
        repo_root,
        os.path.dirname(os.path.dirname(repo_root)),
        cwd,
        os.path.dirname(cwd),
    ]
    for base in bases:
        if base:
            raw_candidates.append(os.path.join(base, "uke-knowledge-hub"))

    seen = set()
    for cand in raw_candidates:
        try:
            key = os.path.normcase(os.path.realpath(os.path.abspath(cand)))
        except (OSError, ValueError):
            continue
        if key in seen:
            continue
        seen.add(key)
        if _is_uke_root(cand):
            return os.path.realpath(cand)
    return ""


def find_python_for_uke(configured_py: str = "") -> str:
    """未冻结态优先 sys.executable；冻结态优先 configured_py → shutil.which('python')。"""
    if not getattr(sys, "frozen", False):
        if sys.executable:
            return str(sys.executable)
        fallback = str(configured_py or "").strip() or shutil.which("python")
        return str(fallback or "")
    py = str(configured_py or "").strip()
    if py:
        return py
    return shutil.which("python") or ""


def _parse_json_output(stdout_text: str):
    text = (stdout_text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def open_douyin_kb_in_uke(
    uke_dir: str = "",
    python_exe: str = "",
    title: str = DEFAULT_UKE_TITLE,
    date_from: str = "",
    date_to: str = "",
    port=None,
    runner=None,
) -> dict:
    """调用 UKE 单源纯净视图打开抖音收藏总库；失败返回 {'ok': False, 'error': ...}，不抛异常。"""
    try:
        root = find_uke_dir(uke_dir)
        if not root:
            return {"ok": False, "error": "未找到 UKE 知识中枢目录"}
        py = str(python_exe or "").strip() or find_python_for_uke(python_exe)
        if not py:
            return {"ok": False, "error": "未找到可用的 Python 解释器"}
        cmd = [
            py,
            os.path.join(root, "open_ui.py"),
            "--pure",
            "--system",
            "douyin-fav",
            "--title",
            str(title or DEFAULT_UKE_TITLE),
        ]
        if date_from and str(date_from).strip():
            cmd.extend(["--date-from", str(date_from).strip()])
        if date_to and str(date_to).strip():
            cmd.extend(["--date-to", str(date_to).strip()])
        if port is not None and str(port).strip() != "":
            cmd.extend(["--port", str(int(port))])
        kwargs = {
            "cwd": root,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": _KB_RUN_TIMEOUT_SECS,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        res = (runner or subprocess.run)(cmd, **kwargs)
        if isinstance(res, dict):
            if res.get("ok") is False or res.get("ready") is False:
                return {"ok": False, "error": str(res.get("error") or "UKE 未就绪")}
            out = dict(res)
            out["ok"] = True
            return out
        rc = int(getattr(res, "returncode", 1))
        info = _parse_json_output(getattr(res, "stdout", "") or "")
        if rc != 0 or not info or info.get("ready") is False:
            err = (info or {}).get("error") or f"UKE 纯净视图启动失败（退出码 {rc}）"
            return {"ok": False, "error": str(err)}
        out = dict(info)
        out["ok"] = True
        return out
    except Exception as exc:
        return {"ok": False, "error": f"UKE 调用失败：{type(exc).__name__}: {exc}"}


def _temp_vault_dirs() -> set:
    tmp_root = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    out = set()
    for p in glob.glob(os.path.join(tmp_root, _VAULT_TEMP_PREFIX + "*")):
        full = os.path.normcase(os.path.abspath(p))
        if os.path.dirname(full) == tmp_root and os.path.basename(full).startswith(_VAULT_TEMP_PREFIX):
            out.add(full)
    return out


def _safe_close_pipe(stream) -> None:
    if stream is None or getattr(stream, "closed", False):
        return
    try:
        stream.close()
    except Exception:
        pass


def _stop_process(proc) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=CLOSE_TIMEOUT_SECS)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=CLOSE_TIMEOUT_SECS)
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        _safe_close_pipe(getattr(proc, "stdout", None))
        _safe_close_pipe(getattr(proc, "stderr", None))


def _cleanup_session_temp_dirs(sess: dict) -> None:
    for d in list(sess.get("temp_dirs") or []):
        base = os.path.basename(d)
        if base.startswith(_VAULT_TEMP_PREFIX):
            shutil.rmtree(d, ignore_errors=True)


def _close_session_record(sess: dict) -> None:
    _stop_process(sess.get("proc"))
    _cleanup_session_temp_dirs(sess)


def close_all_vault_sessions() -> int:
    """关闭全部托管中的 UKE 单目录会话并清理临时索引（返回关闭数量）。"""
    with _VAULT_LOCK:
        items = list(_VAULT_SESSIONS.values())
        _VAULT_SESSIONS.clear()
    for sess in items:
        _close_session_record(sess)
    return len(items)


def active_vault_sessions() -> list:
    """返回当前仍存活的托管会话快照（供状态诊断与测试核对）。"""
    with _VAULT_LOCK:
        return [dict(v, proc=v["proc"]) for v in _VAULT_SESSIONS.values()]


def _ensure_atexit_hook() -> None:
    global _ATEXIT_HOOK_READY
    with _VAULT_LOCK:
        if not _ATEXIT_HOOK_READY:
            atexit.register(close_all_vault_sessions)
            _ATEXIT_HOOK_READY = True


def _spawn_vault_session(vault_real: str, root: str, py: str, title: str, popen_fn) -> tuple:
    cmd = [
        py,
        os.path.join(root, "open_ui.py"),
        "--vault-dir",
        vault_real,
        "--title",
        str(title or DEFAULT_UKE_TITLE),
        "--no-window",
    ]
    before_tmp = _temp_vault_dirs()
    popen_kwargs = {
        "cwd": root,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    proc = None
    try:
        proc = popen_fn(cmd, **popen_kwargs)
    except Exception as exc:
        return None, {"ok": False, "error": f"启动 UKE 进程失败：{type(exc).__name__}: {exc}"}

    box = {}

    def _read_first_line():
        try:
            box["line"] = proc.stdout.readline()
        except Exception as exc:  # pragma: no cover - 防御分支
            box["err"] = exc

    reader = threading.Thread(target=_read_first_line, daemon=True)
    reader.start()
    reader.join(timeout=READY_TIMEOUT_SECS)
    if reader.is_alive():
        _stop_process(proc)
        return None, {"ok": False, "error": "UKE 单目录服务启动超时"}

    raw_line = box.get("line") or ""
    if isinstance(raw_line, bytes):
        raw_line = raw_line.decode("utf-8", "replace")
    _safe_close_pipe(getattr(proc, "stdout", None))

    info = _parse_json_output(raw_line)
    url = str((info or {}).get("url") or "").strip()
    if not info or not url or info.get("ready") is False:
        err = str((info or {}).get("error") or "UKE 单目录服务返回无效首行 JSON")
        _stop_process(proc)
        return None, {"ok": False, "error": err}

    sess = {
        "vault_dir": vault_real,
        "uke_dir": root,
        "url": url,
        "base_url": str(info.get("baseUrl") or ""),
        "port": info.get("port"),
        "proc": proc,
        "temp_dirs": sorted(_temp_vault_dirs() - before_tmp),
    }
    return sess, None


def open_vault_dir_in_uke(
    vault_dir,
    uke_dir: str = "",
    python_exe: str = "",
    title: str = DEFAULT_UKE_TITLE,
    open_window_fn=None,
    popen_fn=None,
) -> dict:
    """以 UKE 单目录只读会话打开目录，并用内置画廊窗口打开其 URL（同目录去重复用）。"""
    vault_raw = str(vault_dir or "").strip()
    if not vault_raw or not os.path.isdir(vault_raw):
        return {"ok": False, "error": "目录不存在"}
    root = find_uke_dir(uke_dir)
    if not root:
        return {"ok": False, "error": "未找到 UKE 知识中枢目录"}
    py = str(python_exe or "").strip() or find_python_for_uke(python_exe)
    if not py:
        return {"ok": False, "error": "未找到可用的 Python 解释器"}
    vault_real = os.path.realpath(vault_raw)
    key = (os.path.normcase(vault_real), os.path.normcase(root))
    open_win = open_window_fn or media_gallery.open_gallery_window

    with _VAULT_LOCK:
        existing = _VAULT_SESSIONS.get(key)
        if existing is not None and existing["proc"].poll() is None:
            try:
                ok = bool(open_win(existing["url"], title=str(title or DEFAULT_UKE_TITLE)))
            except Exception:
                ok = False
            if ok:
                return {
                    "ok": True,
                    "via": "uke",
                    "reused": True,
                    "url": existing["url"],
                    "pid": getattr(existing["proc"], "pid", 0) or 0,
                    "port": existing.get("port"),
                }
            return {"ok": False, "error": "UKE 窗口拉起失败", "reused": True}
        if existing is not None:
            # 旧会话进程已退出：回收句柄与临时目录后重开
            _VAULT_SESSIONS.pop(key, None)
            _cleanup_session_temp_dirs(existing)

        sess, err = _spawn_vault_session(vault_real, root, py, title, popen_fn or subprocess.Popen)
        if err is not None:
            return err
        try:
            win_ok = bool(open_win(sess["url"], title=str(title or DEFAULT_UKE_TITLE)))
        except Exception:
            win_ok = False
        if not win_ok:
            _close_session_record(sess)
            return {"ok": False, "error": "UKE 画廊窗口拉起失败"}

        _VAULT_SESSIONS[key] = sess
        _ensure_atexit_hook()
        return {
            "ok": True,
            "via": "uke",
            "reused": False,
            "url": sess["url"],
            "pid": getattr(sess["proc"], "pid", 0) or 0,
            "port": sess.get("port"),
        }

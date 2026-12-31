# -*- coding: utf-8 -*-
"""通用内置多媒体 + 文件 + 档案夹画廊引擎（v1，零业务耦合，可跨仓原样复用）。

设计约束：
- 纯标准库为主；Pillow 与 ffmpeg 仅作可选软依赖，缺失时自动降级；
- 不 import 任何宿主业务模块；仅服务绑定 127.0.0.1，支持挂载到任意 BaseHTTPRequestHandler；
- 所有路径访问均经 realpath 沙箱校验，严格限制在注册根目录内；
- 回收站、系统默认程序打开、资源管理器定位均支持依赖注入，便于纯离线单测。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime as dt
import gzip
import hashlib
import html
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
    ".avif", ".heic", ".heif", ".tif", ".tiff",
}
VIDEO_EXTS = {
    ".mp4", ".webm", ".mov", ".m4v", ".mkv",
    ".avi", ".ts", ".flv", ".wmv", ".mpg", ".mpeg",
}
BROWSER_VIDEO_EXTS = {".mp4", ".webm", ".m4v"}
AUDIO_EXTS = {
    ".m4a", ".mp3", ".wav", ".ogg", ".flac",
    ".aac", ".amr", ".opus", ".wma",
}
BROWSER_AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".ogg", ".flac", ".aac", ".opus"}

DOC_EXT_CATEGORY = {
    ".pdf": "pdf",
    ".docx": "word", ".doc": "word",
    ".xlsx": "excel", ".xls": "excel", ".csv": "excel",
    ".pptx": "ppt", ".ppt": "ppt",
    ".md": "markdown", ".markdown": "markdown",
    ".txt": "text", ".log": "text", ".json": "text",
    ".xml": "text", ".yaml": "text", ".yml": "text", ".ini": "text",
    ".html": "html", ".htm": "html",
    ".zip": "archive_zip", ".rar": "archive_zip", ".7z": "archive_zip",
    ".tar": "archive_zip", ".gz": "archive_zip", ".tgz": "archive_zip",
    ".bz2": "archive_zip", ".xz": "archive_zip",
}
PREVIEWABLE_DOC_CATEGORIES = {"pdf", "markdown", "text", "html"}
TEXT_EXTENSIONS = {ext for ext, cat in DOC_EXT_CATEGORY.items() if cat in PREVIEWABLE_DOC_CATEGORIES or ext == ".csv"}

MIME_MAP = {
    ".pdf": "application/pdf",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".yaml": "application/yaml; charset=utf-8",
    ".yml": "application/yaml; charset=utf-8",
    ".ini": "text/plain; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".ts": "video/mp2t",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".amr": "audio/amr",
    ".opus": "audio/ogg",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
    ".rar": "application/vnd.rar",
    ".7z": "application/x-7z-compressed",
}

GZIP_EXTS = {".html", ".htm", ".js", ".mjs", ".css", ".json", ".md", ".txt", ".csv", ".svg"}
MAX_TEXT_BYTES = 512 * 1024
MAX_SCAN_ENTRIES = 50000
BATCH_REPORT_NAME = "导出报告.md"
ROOT_GROUP_ID = "__root__"
ROOT_GROUP_NAME = "根目录 / 未分组"
CONTAINER_DIR_NAMES = {"聊天记录", "chat_records", "chat-packs", "chat_packs", "视频作品", "图文作品", "音频作品"}
IGNORED_DIR_NAMES = {
    ".git", ".hg", ".svn", "__pycache__", "node_modules", "_thumb_cache",
    "data", "_flv原件隔离备份", "_原件隔离备份_扩展", "_原件隔离备份_合集",
}
IGNORED_FILE_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
NUM_SUFFIX_RE = re.compile(r"^(.*?)(\d{1,4})$")
PACK_DIR_RE = re.compile(r"\d{4,}[_-]\d{4}-\d{2}-\d{2}")
HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)

# 内容时间戳解析（抖音标准命名 / Snowflake aweme_id / 紧缩时间戳 / 微信导出日期）
STD_ALBUM_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}\.\d{2}\.\d{2})-(图集|实况)-(.+?)(?:_(\d+))?\.([^.]+)$"
)
STD_VIDEO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}\.\d{2}\.\d{2})-视频-(.+?)\.([^.]+)$"
)
AWEME_PREFIX_RE = re.compile(r"^(\d{18,19})(.*)$")
NUM_NAME_RE = re.compile(r"^(\d+)(?:_\d+)?\.([^.]+)$")
COMPACT_DT14_RE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?!\d)")
COMPACT_DT12_RE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?!\d)")
WX_DATE_RE = re.compile(r"(?:^|[_\s-])(\d{4})-(\d{2})-(\d{2})(?:[_\s-]|$)")
_TS_MIN = dt.datetime(2015, 1, 1).timestamp()
_TS_MAX = dt.datetime(2035, 1, 1).timestamp()


def _valid_ts(ts: float) -> bool:
    return _TS_MIN <= float(ts) <= _TS_MAX


def _snowflake_ts(aweme_id: str):
    if not aweme_id or not aweme_id.isdigit() or len(aweme_id) < 18:
        return None
    try:
        ts = float(int(aweme_id) >> 32)
    except ValueError:
        return None
    return ts if _valid_ts(ts) else None


def _parse_std_dt(text: str):
    try:
        d = dt.datetime.strptime(text.strip(), "%Y-%m-%d %H.%M.%S")
        ts = d.timestamp()
        return ts if _valid_ts(ts) else None
    except ValueError:
        return None


def _parse_compact_dt(text: str):
    m = COMPACT_DT14_RE.search(text or "")
    if m:
        try:
            ts = dt.datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)),
                int(m.group(4)), int(m.group(5)), int(m.group(6)),
            ).timestamp()
            if _valid_ts(ts):
                return ts
        except ValueError:
            pass
    m = COMPACT_DT12_RE.search(text or "")
    if m:
        try:
            ts = dt.datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)),
                int(m.group(4)), int(m.group(5)),
            ).timestamp()
            if _valid_ts(ts):
                return ts
        except ValueError:
            pass
    return None


def _parse_wx_date(text: str, fallback_mtime: float = 0.0):
    m = WX_DATE_RE.search(text or "")
    if not m:
        return None
    try:
        y, mo, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if fallback_mtime and _valid_ts(fallback_mtime):
            lt = time.localtime(fallback_mtime)
            d = dt.datetime(y, mo, day, lt.tm_hour, lt.tm_min, lt.tm_sec)
        else:
            d = dt.datetime(y, mo, day, 0, 0, 0)
        ts = d.timestamp()
        return ts if _valid_ts(ts) else None
    except (ValueError, OSError, OverflowError):
        return None


def _extract_content_ts(name_or_stem: str, fallback_mtime: float, extra_hint: str = "") -> float:
    """优先从抖音/微信规范命名提取内容发布/收藏时间戳，否则回退磁盘 mtime。"""
    for cand in (str(name_or_stem or ""), str(extra_hint or "")):
        if not cand:
            continue
        m_alb = STD_ALBUM_RE.match(cand)
        if m_alb:
            ts = _parse_std_dt(m_alb.group(1))
            if ts is not None:
                return ts
        m_vid = STD_VIDEO_RE.match(cand)
        if m_vid:
            ts = _parse_std_dt(m_vid.group(1))
            if ts is not None:
                return ts
        m_aw = AWEME_PREFIX_RE.match(os.path.basename(cand))
        if m_aw:
            ts = _snowflake_ts(m_aw.group(1))
            if ts is not None:
                return ts
        ts = _parse_compact_dt(cand)
        if ts is not None:
            return ts
    for cand in (str(name_or_stem or ""), str(extra_hint or "")):
        if not cand:
            continue
        ts = _parse_wx_date(cand, fallback_mtime)
        if ts is not None:
            return ts
    return float(fallback_mtime or 0.0)


def _natural_frame_key(stem: str):
    m = re.match(r"^(\d+)$", stem)
    if m:
        return (0, int(m.group(1)), stem)
    m2 = re.search(r"_(\d+)$", stem)
    if m2:
        return (0, int(m2.group(1)), stem)
    nums = re.findall(r"(\d+)", stem)
    if nums:
        return (1, int(nums[-1]), stem)
    return (2, 0, stem.lower())


def _is_douyin_album_subdir(dir_name: str, child_dirs: list, child_files: list) -> bool:
    """判定一个无 index.html 的子目录是否为抖音套图/实况作品目录。"""
    low = (dir_name or "").lower()
    if low in CONTAINER_DIR_NAMES or low in IGNORED_DIR_NAMES:
        return False
    media_files = [
        fn for fn in child_files
        if os.path.splitext(fn)[1].lower() in (IMAGE_EXTS | VIDEO_EXTS)
    ]
    if not media_files:
        return False
    if AWEME_PREFIX_RE.match(dir_name or ""):
        return True
    if child_dirs:
        return False
    num_hits = sum(1 for fn in media_files if NUM_NAME_RE.match(fn))
    return num_hits >= max(1, int(len(media_files) * 0.6))

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
CREATE_NO_WINDOW = 0x08000000

LOOPBACK_IPS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
SHARE_PREFIX = "/api/gallery/raw/"
_THUMB_LOCKS = {}
_THUMB_LOCKS_GUARD = threading.Lock()


class GalleryError(Exception):
    """带 HTTP 状态码的画廊异常。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _norm_cmp(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _is_within(path: str, root: str) -> bool:
    try:
        p = _norm_cmp(path)
        r = _norm_cmp(root)
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False


def _same_path(a: str, b: str) -> bool:
    return _norm_cmp(a) == _norm_cmp(b)


def is_loopback_address(addr: str) -> bool:
    if addr in LOOPBACK_IPS:
        return True
    try:
        return ipaddress.ip_address(str(addr)).is_loopback
    except ValueError:
        return False


def _clean_rel(raw, allow_empty: bool = True) -> str:
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise GalleryError(400, "路径参数类型错误")
    if "\x00" in raw:
        raise GalleryError(403, "路径包含非法空字节")
    if "\\" in raw:
        raise GalleryError(403, "路径包含非法反斜杠分隔符")
    if raw.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", raw):
        raise GalleryError(403, "禁止绝对路径访问")
    parts = []
    for seg in raw.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise GalleryError(403, "禁止目录穿越")
        if ":" in seg:
            raise GalleryError(403, "禁止路径包含盘符或流标识符")
        parts.append(seg)
    clean = "/".join(parts)
    if not clean and not allow_empty:
        raise GalleryError(400, "路径不能为空")
    return clean


def _fmt_mtime(mtime: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))
    except (OSError, OverflowError, ValueError):
        return ""


def _fmt_short_date(mtime: float) -> str:
    try:
        ts = float(mtime or 0.0)
        if ts <= 0:
            return ""
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except (OSError, OverflowError, ValueError):
        return ""


_GROUP_KIND_KEYS = ("album", "image", "photo", "live", "video", "audio", "doc", "chat")


def _empty_kind_counts() -> dict:
    return {k: 0 for k in _GROUP_KIND_KEYS}


def _summarize_group_items(items: list) -> dict:
    """单遍按分组聚合归一化作品统计与最新封面头像路径。"""
    buckets = {}
    ordered = sorted(
        items,
        key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("name") or "")),
        reverse=True,
    )
    for it in ordered:
        gid = it.get("group")
        if not gid:
            continue
        b = buckets.get(gid)
        if b is None:
            b = {
                "workCount": 0,
                "kindCounts": _empty_kind_counts(),
                "size": 0,
                "mtime": 0.0,
                "latestDate": "",
                "avatar": "",
                "_avatarRank": 99,
            }
            buckets[gid] = b
        b["workCount"] += 1
        k = it.get("kind")
        if k in b["kindCounts"]:
            b["kindCounts"][k] += 1
        b["size"] += int(it.get("size") or 0)
        mt = float(it.get("mtime") or 0.0)
        if mt > b["mtime"]:
            b["mtime"] = mt
        # 按时间倒序挑选最佳封面：图/套图/实况 > 有封面的聊天记录 > 视频抽帧
        cand = ""
        rank = 99
        if k in ("image", "album", "live"):
            cand = str(it.get("cover") or it.get("path") or "")
            rank = 1
        elif k == "chat" and it.get("cover"):
            cand = str(it.get("cover") or "")
            rank = 2
        elif k == "video" and it.get("path"):
            cand = str(it.get("path") or "")
            rank = 3
        if cand and rank < b["_avatarRank"]:
            b["avatar"] = cand
            b["_avatarRank"] = rank

    out = {}
    for gid, b in buckets.items():
        b["kindCounts"]["photo"] = b["kindCounts"]["album"] + b["kindCounts"]["image"]
        b["latestDate"] = _fmt_short_date(b["mtime"])
        b.pop("_avatarRank", None)
        out[gid] = b
    return out


def _normalize_group_meta(group_meta, real_roots: list) -> dict:
    """规范化可选分组元信息（仅白名单通用字段：name / alias / latestNew）。"""
    out = {}
    if not group_meta:
        return out

    def _clean_entry(raw):
        if not isinstance(raw, dict):
            return None
        name = str(raw.get("name") or "").strip()
        alias = str(raw.get("alias") or "").strip()
        try:
            latest_new = max(0, int(raw.get("latestNew") or 0))
        except (TypeError, ValueError):
            latest_new = 0
        return {"name": name, "alias": alias, "latestNew": latest_new}

    if isinstance(group_meta, (list, tuple)):
        for idx, raw in enumerate(group_meta):
            if idx >= len(real_roots):
                break
            entry = _clean_entry(raw)
            if entry:
                out[f"@{idx}"] = entry
    elif isinstance(group_meta, dict):
        for k, raw in group_meta.items():
            gid = str(k or "").strip()
            entry = _clean_entry(raw)
            if gid and entry:
                out[gid] = entry
    return out


def _safe_stat(path: str):
    try:
        return os.stat(path)
    except OSError:
        return None


def _guess_mime(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in MIME_MAP:
        return MIME_MAP[ext]
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def _find_edge() -> str:
    which = shutil.which("msedge") or shutil.which("msedge.exe")
    candidates = []
    if which:
        candidates.append(which)
    for env_key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return ""


def open_gallery_window(url: str, title: str = "") -> bool:
    """优先用 Edge 应用模式（可最大化、自由缩放、原生 PDF 与硬解）打开，否则回退系统默认浏览器。"""
    edge = _find_edge()
    if edge:
        try:
            subprocess.Popen(
                [edge, f"--app={url}", "--window-size=1280,840"],
                close_fds=True,
            )
            return True
        except OSError:
            pass
    try:
        return bool(webbrowser.open(url, new=1))
    except Exception:
        return False


def gallery_index_html_path() -> str:
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        cand = os.path.join(meipass, "ui", "gallery", "index.html")
        if os.path.isfile(cand):
            return cand
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "gallery", "index.html")


def _default_open(path: str) -> None:
    if hasattr(os, "startfile"):
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _default_reveal(path: str) -> None:
    if os.name == "nt":
        subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"], close_fds=True)
    else:
        _default_open(os.path.dirname(path))


def _default_trash(paths: list) -> tuple:
    if os.name != "nt":
        raise GalleryError(500, "当前系统不支持回收站接口")
    norm_paths = [os.path.abspath(p) for p in paths]
    p_from = "\0".join(norm_paths) + "\0\0"
    last_err = ""
    for attempt in range(2):
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        op.pFrom = p_from
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not op.fAnyOperationsAborted:
            return True, ""
        last_err = "回收站操作被中止" if op.fAnyOperationsAborted else f"移入回收站失败（错误码 {rc}）"
        if attempt == 0:
            time.sleep(0.2)
    return False, last_err


def _find_ffmpeg() -> str:
    env_bin = os.environ.get("FFMPEG") or ""
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    return shutil.which("ffmpeg") or ""


def _get_thumb_lock(key: str) -> threading.Lock:
    with _THUMB_LOCKS_GUARD:
        lk = _THUMB_LOCKS.get(key)
        if lk is None:
            if len(_THUMB_LOCKS) > 2048:
                _THUMB_LOCKS.clear()
            lk = threading.Lock()
            _THUMB_LOCKS[key] = lk
        return lk


def _dir_walk_stats(path: str, root_real: str) -> dict:
    total_size = 0
    file_count = 0
    direct_count = 0
    max_mtime = 0.0
    covers = []
    cover_fallback = ""
    try:
        with os.scandir(path) as it:
            for entry in it:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        direct_count += 1
                    elif entry.is_file(follow_symlinks=False):
                        direct_count += 1
                except OSError:
                    continue
    except OSError:
        pass
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in IGNORED_DIR_NAMES]
        real_dir = os.path.realpath(dirpath)
        if not _is_within(real_dir, root_real):
            dirnames[:] = []
            continue
        for fn in filenames:
            if fn.startswith(".") or fn.lower() in IGNORED_FILE_NAMES:
                continue
            full = os.path.join(dirpath, fn)
            real_full = os.path.realpath(full)
            if not _is_within(real_full, root_real):
                continue
            st = _safe_stat(real_full)
            if st is None:
                continue
            file_count += 1
            total_size += st.st_size
            if st.st_mtime > max_mtime:
                max_mtime = st.st_mtime
            ext = os.path.splitext(fn)[1].lower()
            if ext in IMAGE_EXTS:
                try:
                    rel_full = os.path.relpath(real_full, root_real).replace(os.sep, "/")
                except ValueError:
                    continue
                if len(covers) < 4 and os.path.dirname(real_full) == path:
                    covers.append(rel_full)
                elif len(covers) < 4 and not rel_full.startswith("@"):
                    covers.append(rel_full)
                if not cover_fallback:
                    cover_fallback = rel_full
    if file_count > MAX_SCAN_ENTRIES:
        pass
    st_dir = _safe_stat(path)
    if st_dir and st_dir.st_mtime > max_mtime:
        max_mtime = st_dir.st_mtime
    # 优先同级图片，补齐剩余封面名额
    if len(covers) < 4:
        covers = list(dict.fromkeys(covers + ([cover_fallback] if cover_fallback else [])))[:4]
    return {
        "size": total_size,
        "fileCount": file_count,
        "itemCount": direct_count,
        "childCount": direct_count,
        "mtime": max_mtime or (st_dir.st_mtime if st_dir else 0.0),
        "covers": covers[:4],
        "cover": covers[0] if covers else (cover_fallback or ""),
    }


class GalleryManager:
    """多根会话管理器：注册根目录、扫描归一化、沙箱解析与回收站操作。"""

    def __init__(self, cache_dir=None, opener=None, revealer=None, trasher=None):
        self._lock = threading.RLock()
        self._sessions = {}
        self._cache_dir = os.path.abspath(cache_dir or os.path.join(tempfile.gettempdir(), "media_gallery_thumbs"))
        self._opener = opener
        self._revealer = revealer
        self._trasher = trasher

    def register_roots(self, roots=None, title: str = "", profile: str = "auto",
                      initial_group: str = "", root=None, group_meta=None) -> str:
        if roots is None:
            roots = root
        if isinstance(roots, (str, os.PathLike)):
            roots = [os.fspath(roots)]
        if not isinstance(roots, (list, tuple)):
            raise GalleryError(400, "根目录必须是路径或路径列表")
        real_roots = []
        raw_meta_aligned = []
        is_meta_seq = isinstance(group_meta, (list, tuple))
        for raw_idx, r in enumerate(roots):
            real = os.path.realpath(os.fspath(r))
            if not os.path.isdir(real):
                raise GalleryError(400, f"目录不存在：{real}")
            if real not in real_roots:
                real_roots.append(real)
                if is_meta_seq:
                    raw_meta_aligned.append(group_meta[raw_idx] if raw_idx < len(group_meta) else None)
        if not real_roots:
            raise GalleryError(400, "至少需要一个有效目录")
        if profile not in ("auto", "wechat", "douyin", "folder"):
            profile = "auto"
        norm_meta = _normalize_group_meta(
            raw_meta_aligned if is_meta_seq else group_meta, real_roots
        )
        sid = secrets.token_urlsafe(18)
        default_title = title or os.path.basename(os.path.normpath(real_roots[0])) or real_roots[0]
        session = {
            "sid": sid,
            "roots": real_roots,
            "title": str(default_title),
            "profile": profile,
            "initial_group": str(initial_group or ""),
            "created_at": time.time(),
            "group_meta": norm_meta,
            "group_stats": {},
            "all_groups_scanned": False,
            "cache": {},
        }
        with self._lock:
            self._sessions[sid] = session
        return sid

    def get_session(self, sid: str):
        with self._lock:
            sess = self._sessions.get(str(sid or ""))
            if not sess:
                return None
            return {k: v for k, v in sess.items() if k != "cache"}

    def has_session(self, sid: str) -> bool:
        with self._lock:
            return bool(sid) and str(sid) in self._sessions

    def unregister(self, sid: str) -> bool:
        with self._lock:
            return self._sessions.pop(str(sid or ""), None) is not None

    def _require_session(self, sid: str) -> dict:
        with self._lock:
            sess = self._sessions.get(str(sid or ""))
            if not sess:
                raise GalleryError(404, "未知或已失效的画廊会话")
            return sess

    def _resolve_in_roots(self, sess: dict, clean: str, allow_root: bool, must_exist: bool):
        roots = sess["roots"]
        targets = []
        m = re.match(r"^@(\d+)(?:/(.*))?$", clean)
        if m:
            idx = int(m.group(1))
            if idx < 0 or idx >= len(roots):
                raise GalleryError(403, "根目录索引越界")
            sub = _clean_rel(m.group(2) or "", allow_empty=True)
            targets.append((idx, roots[idx], sub))
        else:
            for idx, r in enumerate(roots):
                targets.append((idx, r, clean))
        forbidden = False
        for idx, r, sub in targets:
            cand = os.path.realpath(os.path.join(r, *sub.split("/"))) if sub else os.path.realpath(r)
            if not _is_within(cand, r):
                forbidden = True
                continue
            if not allow_root and _same_path(cand, r):
                raise GalleryError(403, "禁止操作会话根目录本身")
            if must_exist and not os.path.exists(cand):
                continue
            return cand, idx
        if forbidden:
            raise GalleryError(403, "路径超出会话根目录沙箱")
        raise GalleryError(404, "文件或目录不存在")

    def resolve_path(self, sid: str, rel_path, allow_root: bool = False, must_exist: bool = True) -> str:
        sess = self._require_session(sid)
        clean = _clean_rel(rel_path, allow_empty=True)
        abs_path, _ = self._resolve_in_roots(sess, clean, allow_root, must_exist)
        return abs_path

    def _rel_of(self, sess: dict, abs_path: str) -> str:
        roots = sess["roots"]
        for idx, r in enumerate(roots):
            if _is_within(abs_path, r):
                rel = os.path.relpath(abs_path, r)
                rel_s = "" if rel == "." else rel.replace(os.sep, "/")
                if len(roots) == 1:
                    return rel_s
                return f"@{idx}/{rel_s}" if rel_s else f"@{idx}"
        raise GalleryError(403, "路径不在会话根目录内")

    def _group_display_name(self, sess: dict, gid: str, fallback: str) -> str:
        meta = (sess.get("group_meta") or {}).get(gid) or {}
        custom = str(meta.get("name") or "").strip()
        return custom if custom else fallback

    def _group_meta_for(self, sess: dict, abs_path: str):
        """返回 (group_id, group_name, is_root_scatter)。"""
        roots = sess["roots"]
        if len(roots) > 1:
            for idx, r in enumerate(roots):
                if _is_within(abs_path, r):
                    gid = f"@{idx}"
                    raw_name = os.path.basename(os.path.normpath(r)) or f"目录 {idx + 1}"
                    return gid, self._group_display_name(sess, gid, raw_name), False
            raw_name = os.path.basename(os.path.normpath(roots[0]))
            return "@0", self._group_display_name(sess, "@0", raw_name), False
        r = roots[0]
        rel = os.path.relpath(abs_path, r)
        if rel == "." or os.sep not in rel:
            return ROOT_GROUP_ID, self._group_display_name(sess, ROOT_GROUP_ID, ROOT_GROUP_NAME), True
        first = rel.split(os.sep)[0]
        return first, self._group_display_name(sess, first, first), False

    def _is_chat_pack(self, dir_abs: str) -> bool:
        index_p = os.path.join(dir_abs, "index.html")
        if not os.path.isfile(index_p):
            return False
        base = os.path.basename(os.path.normpath(dir_abs))
        parent = os.path.basename(os.path.dirname(os.path.normpath(dir_abs)))
        if parent in CONTAINER_DIR_NAMES or PACK_DIR_RE.search(base):
            return True
        try:
            with open(index_p, "rb") as f:
                head = f.read(65536).decode("utf-8", "ignore")
        except OSError:
            return False
        low = head.lower()
        if 'id="msgs"' in low or "class=\"bubble" in low or "class=\"row" in low:
            return True
        if "bubble" in low and "badge" in low:
            return True
        return False

    def _build_pack_item(self, sess: dict, dir_abs: str, group_id: str, group_name: str):
        """把含顶层 index.html 的目录整合为 chat（微信聊天记录）或 doc/html（独立网页包）内容卡片。"""
        root_real = self._primary_root_for(sess, dir_abs)
        rel_dir = self._rel_of(sess, dir_abs)
        dir_name = os.path.basename(os.path.normpath(dir_abs))
        st = _safe_stat(dir_abs) or os.stat_result((0,) * 10)
        index_file = os.path.join(dir_abs, "index.html")
        is_chat = self._is_chat_pack(dir_abs)
        subtype = "chat_pack" if is_chat else "html_bundle"
        total_size = 0
        att_count = 0
        max_mtime = st.st_mtime
        cover = ""
        for dirpath, dirnames, filenames in os.walk(dir_abs, followlinks=False):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in IGNORED_DIR_NAMES]
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                real_full = os.path.realpath(full)
                if not _is_within(real_full, root_real):
                    continue
                stf = _safe_stat(real_full)
                if stf is None:
                    continue
                total_size += stf.st_size
                if stf.st_mtime > max_mtime:
                    max_mtime = stf.st_mtime
                rel_f = self._rel_of(sess, real_full)
                if fn.lower() == "index.html":
                    continue
                att_count += 1
                if not cover and os.path.splitext(fn)[1].lower() in IMAGE_EXTS:
                    cover = rel_f
        title = dir_name
        try:
            with open(index_file, "rb") as f:
                raw_head = f.read(65536)
            txt = raw_head.decode("utf-8", "ignore")
            mt = HTML_TITLE_RE.search(txt)
            if mt and html.unescape(mt.group(1)).strip():
                title = html.unescape(mt.group(1)).strip()[:120]
        except OSError:
            pass
        entry_path = f"{rel_dir}/index.html" if rel_dir else "index.html"
        content_ts = _extract_content_ts(dir_name, max_mtime, extra_hint=title)
        item = {
            "id": ("chat-" if is_chat else "html-") + hashlib.sha1(rel_dir.encode("utf-8", "surrogatepass")).hexdigest()[:12],
            "_watchDir": dir_abs,
            "kind": "chat" if is_chat else "doc",
            "archiveSubtype": subtype,
            "name": dir_name,
            "title": title,
            "path": rel_dir,
            "entry": entry_path,
            "entryPath": entry_path,
            "attachmentCount": att_count,
            "size": total_size,
            "totalSize": total_size,
            "mtime": content_ts,
            "fileMtime": max_mtime,
            "mtimeText": _fmt_mtime(content_ts),
            "cover": cover,
            "group": group_id,
            "groupName": group_name,
            "thumbOnly": False,
            "statusBadge": "",
            "previewable": True,
        }
        if not is_chat:
            item["docCategory"] = "html"
            item["ext"] = "html"
            item["browserPlayable"] = False
        return item

    def _build_album_or_live_from_subdir(self, sess: dict, dir_abs: str, files: list,
                                         group_id: str, group_name: str):
        """把抖音套图/实况子目录聚合成一条 album 或 live 内容卡片。"""
        root_real = self._primary_root_for(sess, dir_abs)
        dir_name = os.path.basename(os.path.normpath(dir_abs))
        rel_dir = self._rel_of(sess, dir_abs)
        grouped = {}
        order = []
        max_mtime = 0.0
        total_size = 0
        any_thumb = False
        for fn in files:
            full = os.path.join(dir_abs, fn)
            real_f = os.path.realpath(full)
            if not _is_within(real_f, root_real):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in (IMAGE_EXTS | VIDEO_EXTS):
                continue
            stf = _safe_stat(real_f)
            if stf is None:
                continue
            stem = os.path.splitext(fn)[0]
            rel_p = self._rel_of(sess, real_f)
            th = "_缩略" in stem or "_缩略图" in rel_p
            any_thumb = any_thumb or th
            total_size += stf.st_size
            max_mtime = max(max_mtime, stf.st_mtime)
            m_num = re.match(r"^(\d+)(?:_\d+)?$", stem)
            fkey = f"n:{int(m_num.group(1))}" if m_num else f"s:{stem.lower()}"
            if fkey not in grouped:
                grouped[fkey] = {"img": None, "vid": None, "sort": _natural_frame_key(stem)}
                order.append(fkey)
            slot = grouped[fkey]
            entry = {"path": rel_p, "name": fn, "size": stf.st_size, "mtime": stf.st_mtime, "thumbOnly": th, "ext": ext.lstrip(".")}
            if ext in IMAGE_EXTS and slot["img"] is None:
                slot["img"] = entry
            elif ext in VIDEO_EXTS and slot["vid"] is None:
                slot["vid"] = entry
        if not grouped:
            return None
        order.sort(key=lambda k: grouped[k]["sort"])
        frame_items = []
        has_img = False
        has_vid = False
        cover = ""
        first_video = ""
        for k in order:
            slot = grouped[k]
            img_e, vid_e = slot["img"], slot["vid"]
            if img_e and vid_e:
                has_img = has_vid = True
                if not cover:
                    cover = img_e["path"]
                if not first_video:
                    first_video = vid_e["path"]
                frame_items.append({
                    "path": img_e["path"], "videoPath": vid_e["path"],
                    "name": img_e["name"], "size": img_e["size"] + vid_e["size"],
                    "mtime": max(img_e["mtime"], vid_e["mtime"]),
                    "thumbOnly": img_e["thumbOnly"], "isLive": True,
                })
            elif img_e:
                has_img = True
                if not cover:
                    cover = img_e["path"]
                frame_items.append(img_e)
            elif vid_e:
                has_vid = True
                if not first_video:
                    first_video = vid_e["path"]
                frame_items.append(vid_e)
        if not frame_items:
            return None
        kind = "live" if (has_vid and has_img) else ("video" if has_vid and not has_img else "album")
        m_aw = AWEME_PREFIX_RE.match(dir_name)
        aweme_id = m_aw.group(1) if m_aw else ""
        raw_title = m_aw.group(2).strip(" -_") if m_aw else dir_name
        title = raw_title or (f"图集 {aweme_id[-6:]}" if aweme_id else dir_name)
        content_ts = _extract_content_ts(dir_name, max_mtime)
        item = {
            "id": ("live-" if kind == "live" else "alb-") + hashlib.sha1(rel_dir.encode("utf-8", "surrogatepass")).hexdigest()[:12],
            "_watchDir": dir_abs,
            "kind": kind,
            "name": f"{title} ({len(frame_items)} 帧)" if len(frame_items) > 1 else title,
            "title": title,
            "path": cover or first_video or rel_dir,
            "cover": cover,
            "items": frame_items,
            "count": len(frame_items),
            "size": total_size,
            "mtime": content_ts,
            "fileMtime": max_mtime,
            "mtimeText": _fmt_mtime(content_ts),
            "group": group_id,
            "groupName": group_name,
            "thumbOnly": any_thumb,
            "statusBadge": "仅缩略" if any_thumb else "",
            "previewable": True,
            "browserPlayable": True,
        }
        if first_video:
            item["videoPath"] = first_video
        if aweme_id:
            item["awemeId"] = aweme_id
        return item

    def _primary_root_for(self, sess: dict, abs_path: str) -> str:
        for r in sess["roots"]:
            if _is_within(abs_path, r):
                return r
        return sess["roots"][0]

    def _scan_directory_items(self, sess: dict, dir_abs: str, recursive: bool,
                              group_id: str, group_name: str, watch=None) -> list:
        root_real = self._primary_root_for(sess, dir_abs)
        is_top_scan = group_id is None
        raw_files = []
        special_items = []
        budget = [0]

        def visit(cur_dir, cur_group_id, cur_group_name, depth):
            if watch is not None and len(watch) < 2000:
                watch.append(cur_dir)
            if budget[0] > MAX_SCAN_ENTRIES:
                return
            try:
                entries = sorted(os.scandir(cur_dir), key=lambda e: e.name.lower())
            except OSError:
                return
            dirs = []
            for ent in entries:
                name = ent.name
                if name.startswith(".") or name.lower() in IGNORED_FILE_NAMES:
                    continue
                budget[0] += 1
                full = ent.path
                try:
                    is_dir = ent.is_dir(follow_symlinks=False)
                    is_file = ent.is_file(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if name.lower() in IGNORED_DIR_NAMES:
                        continue
                    real_d = os.path.realpath(full)
                    if not _is_within(real_d, root_real):
                        continue
                    dirs.append((full, name))
                elif is_file:
                    real_f = os.path.realpath(full)
                    if not _is_within(real_f, root_real):
                        continue
                    if cur_dir == sess["roots"][0] and name == BATCH_REPORT_NAME and sess["profile"] in ("auto", "wechat"):
                        continue
                    if recursive and cur_group_id is not None:
                        gid, gname = cur_group_id, cur_group_name
                    else:
                        gid, gname, _ = self._group_meta_for(sess, full)
                    stf = _safe_stat(real_f)
                    if stf is None:
                        continue
                    raw_files.append((real_f, gid, gname))
            for d_full, d_name in dirs:
                gid = cur_group_id if cur_group_id is not None else d_name
                gname = cur_group_name if cur_group_id is not None else d_name
                # 含 index.html 的复合包：微信聊天记录（chat）或独立网页包（doc/html）
                if os.path.isfile(os.path.join(d_full, "index.html")):
                    special_items.append(self._build_pack_item(sess, d_full, gid, gname))
                    continue
                # 抖音套图 / 实况作品子目录直接聚合为单张内容卡
                try:
                    sub_entries = list(os.scandir(d_full))
                    child_dirs = [e.name for e in sub_entries if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name.lower() not in IGNORED_DIR_NAMES]
                    child_files = [e.name for e in sub_entries if e.is_file(follow_symlinks=False) and not e.name.startswith(".") and e.name.lower() not in IGNORED_FILE_NAMES]
                except OSError:
                    child_dirs, child_files = [], []
                if _is_douyin_album_subdir(d_name, child_dirs, child_files):
                    alb_item = self._build_album_or_live_from_subdir(sess, d_full, sorted(child_files), gid, gname)
                    if alb_item is not None:
                        special_items.append(alb_item)
                        continue
                # 普通子目录全部递归平铺，不生成「档案夹」卡片
                if recursive:
                    visit(d_full, gid, gname, depth + 1)

        if recursive:
            visit(dir_abs, None if is_top_scan else group_id, None if is_top_scan else group_name, 0)
        else:
            visit(dir_abs, group_id, group_name, 0)

        file_items = self._normalize_files(sess, raw_files)
        combined = file_items + special_items
        if watch is not None:
            for it in combined:
                wd = it.pop("_watchDir", None)
                if wd and len(watch) < 2000:
                    watch.append(wd)
        else:
            for it in combined:
                it.pop("_watchDir", None)
        return combined

    def _normalize_files(self, sess: dict, raw_files: list) -> list:
        used = set()
        items = []

        # 0) 抖音标准平铺图集 / 实况聚合（YYYY-MM-DD HH.MM.SS-图集|实况-标题_N.ext）
        std_groups = {}
        for idx, t in enumerate(raw_files):
            p = t[0]
            fname = os.path.basename(p)
            m_alb = STD_ALBUM_RE.match(fname)
            if not m_alb:
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (IMAGE_EXTS | VIDEO_EXTS):
                continue
            dt_str, typ, body, num_s, _ext_s = m_alb.groups()
            gkey = (os.path.dirname(p), dt_str, typ, body)
            std_groups.setdefault(gkey, []).append((idx, t, int(num_s) if num_s else 0, ext, fname))
        for (dpath, dt_str, typ, body), lst in std_groups.items():
            grouped = {}
            order = []
            total_size = 0
            max_mtime = 0.0
            any_thumb = False
            for idx_u, tup, num_i, ext, fname in lst:
                fp, gid, gname = tup
                stf = _safe_stat(fp) or os.stat_result((0,) * 10)
                rp = self._rel_of(sess, fp)
                stem = os.path.splitext(fname)[0]
                th = "_缩略" in stem or "_缩略图" in rp
                any_thumb = any_thumb or th
                total_size += stf.st_size
                max_mtime = max(max_mtime, stf.st_mtime)
                used.add(idx_u)
                fkey = f"n:{num_i}" if num_i else f"s:{stem.lower()}"
                if fkey not in grouped:
                    grouped[fkey] = {"img": None, "vid": None, "sort": (0, num_i, fname) if num_i else _natural_frame_key(stem)}
                    order.append(fkey)
                entry = {"path": rp, "name": fname, "size": stf.st_size, "mtime": stf.st_mtime, "thumbOnly": th, "ext": ext.lstrip(".")}
                if ext in IMAGE_EXTS and grouped[fkey]["img"] is None:
                    grouped[fkey]["img"] = entry
                elif ext in VIDEO_EXTS and grouped[fkey]["vid"] is None:
                    grouped[fkey]["vid"] = entry
            order.sort(key=lambda k: grouped[k]["sort"])
            frames = []
            cover = ""
            first_video = ""
            has_img = has_vid = False
            for k in order:
                im_e, vi_e = grouped[k]["img"], grouped[k]["vid"]
                if im_e and vi_e:
                    has_img = has_vid = True
                    cover = cover or im_e["path"]
                    first_video = first_video or vi_e["path"]
                    frames.append({"path": im_e["path"], "videoPath": vi_e["path"], "name": im_e["name"], "size": im_e["size"] + vi_e["size"], "mtime": max(im_e["mtime"], vi_e["mtime"]), "thumbOnly": im_e["thumbOnly"], "isLive": True})
                elif im_e:
                    has_img = True
                    cover = cover or im_e["path"]
                    frames.append(im_e)
                elif vi_e:
                    has_vid = True
                    first_video = first_video or vi_e["path"]
                    frames.append(vi_e)
            if not frames:
                continue
            kind = "live" if (typ == "实况" or (has_vid and has_img)) else ("video" if has_vid and not has_img else "album")
            content_ts = _parse_std_dt(dt_str) or max_mtime
            gid0, gname0 = lst[0][1][1], lst[0][1][2]
            item = {
                "id": ("live-" if kind == "live" else "alb-") + hashlib.sha1((dpath + ":" + dt_str + ":" + body).encode("utf-8", "surrogatepass")).hexdigest()[:12],
                "kind": kind,
                "name": f"{body} ({len(frames)} 帧)" if len(frames) > 1 else body,
                "title": body,
                "path": cover or first_video,
                "cover": cover,
                "items": frames,
                "count": len(frames),
                "size": total_size,
                "mtime": content_ts,
                "fileMtime": max_mtime,
                "mtimeText": _fmt_mtime(content_ts),
                "group": gid0,
                "groupName": gname0,
                "thumbOnly": any_thumb,
                "statusBadge": "仅缩略" if any_thumb else "",
                "previewable": True,
                "browserPlayable": True,
            }
            if first_video:
                item["videoPath"] = first_video
            items.append(item)

        # 1) 同目录同 stem 的图+短视频配对为 live
        def make_live(img_t, vid_t):
            img_p, gid, gname = img_t[0], img_t[1], img_t[2]
            vid_p = vid_t[0]
            st_i = _safe_stat(img_p) or os.stat_result((0,) * 10)
            st_v = _safe_stat(vid_p) or os.stat_result((0,) * 10)
            rel_i = self._rel_of(sess, img_p)
            rel_v = self._rel_of(sess, vid_p)
            ext_i = os.path.splitext(img_p)[1].lower()
            ext_v = os.path.splitext(vid_p)[1].lower()
            thumb = "_缩略" in os.path.splitext(os.path.basename(img_p))[0] or "_缩略图" in rel_i
            file_mt = max(st_i.st_mtime, st_v.st_mtime)
            content_ts = _extract_content_ts(os.path.basename(img_p), file_mt, extra_hint=os.path.basename(os.path.dirname(img_p)))
            items.append({
                "id": "it-" + hashlib.sha1(("live:" + rel_i).encode("utf-8")).hexdigest()[:12],
                "kind": "live",
                "name": os.path.basename(img_p),
                "title": os.path.splitext(os.path.basename(img_p))[0],
                "path": rel_i,
                "videoPath": rel_v,
                "ext": ext_i.lstrip("."),
                "videoExt": ext_v.lstrip("."),
                "size": st_i.st_size + st_v.st_size,
                "mtime": content_ts,
                "fileMtime": file_mt,
                "mtimeText": _fmt_mtime(content_ts),
                "group": gid,
                "groupName": gname,
                "thumbOnly": thumb,
                "statusBadge": "仅缩略" if thumb else "",
                "browserPlayable": ext_v in BROWSER_VIDEO_EXTS,
                "previewable": True,
            })

        groups_ds = {}
        for idx, t in enumerate(raw_files):
            if idx in used:
                continue
            p = t[0]
            key = (os.path.dirname(p), os.path.splitext(os.path.basename(p))[0].lower())
            groups_ds.setdefault(key, []).append((idx, t))
        for key, lst in groups_ds.items():
            imgs = [(i, t) for i, t in lst if os.path.splitext(t[0])[1].lower() in IMAGE_EXTS]
            vids = [(i, t) for i, t in lst if os.path.splitext(t[0])[1].lower() in (".mp4", ".mov", ".m4v")]
            if imgs and vids:
                ii, ti = imgs[0]
                vi, tv = vids[0]
                used.add(ii)
                used.add(vi)
                make_live(ti, tv)

        # 2) 剩余图片按同目录数字尾缀聚合套图
        remain = [(i, t) for i, t in enumerate(raw_files) if i not in used]
        img_sets = {}
        for i, t in remain:
            p = t[0]
            if os.path.splitext(p)[1].lower() not in IMAGE_EXTS:
                continue
            stem = os.path.splitext(os.path.basename(p))[0]
            m = NUM_SUFFIX_RE.match(stem)
            if m:
                prefix = m.group(1).rstrip("_- ")
                num = int(m.group(2))
                has_sep = stem[len(prefix):].startswith(("_", "-")) or bool(prefix and prefix[-1].isdigit())
                if prefix and (has_sep or len(prefix) >= 2):
                    key = (os.path.dirname(p), prefix.lower(), prefix)
                    img_sets.setdefault(key, []).append((i, t, num, p))
                    continue
            # 纯数字序号图（如 001.jpg、002.jpg）聚合到同目录序号集合
            if m is None and stem.isdigit():
                key = (os.path.dirname(p), "__digits__", os.path.basename(os.path.dirname(p)))
                img_sets.setdefault(key, []).append((i, t, int(stem), p))

        album_used = set()
        for (dpath, _pkey, label), lst in img_sets.items():
            if len(lst) < 2:
                continue
            lst_sorted = sorted(lst, key=lambda x: (x[2], x[3].lower()))
            file_dicts = []
            total_size = 0
            max_mtime = 0.0
            any_thumb = False
            for idx_used, tup, _num, _full in lst_sorted:
                fp, gid, gname = tup
                stf = _safe_stat(fp) or os.stat_result((0,) * 10)
                rp = self._rel_of(sess, fp)
                th = "_缩略" in os.path.splitext(os.path.basename(fp))[0] or "_缩略图" in rp
                any_thumb = any_thumb or th
                total_size += stf.st_size
                max_mtime = max(max_mtime, stf.st_mtime)
                file_dicts.append({
                    "path": rp,
                    "name": os.path.basename(fp),
                    "size": stf.st_size,
                    "mtime": stf.st_mtime,
                    "thumbOnly": th,
                })
                album_used.add(idx_used)
            gid0 = lst_sorted[0][1][1]
            gname0 = lst_sorted[0][1][2]
            display_name = label if label != "__digits__" else (os.path.basename(dpath) or "图集")
            content_ts = _extract_content_ts(display_name, max_mtime, extra_hint=file_dicts[0]["name"])
            items.append({
                "id": "alb-" + hashlib.sha1(("album:" + dpath + label).encode("utf-8")).hexdigest()[:12],
                "kind": "album",
                "name": f"{display_name} ({len(file_dicts)} 张)",
                "title": display_name,
                "path": file_dicts[0]["path"],
                "cover": file_dicts[0]["path"],
                "items": file_dicts,
                "count": len(file_dicts),
                "size": total_size,
                "mtime": content_ts,
                "fileMtime": max_mtime,
                "mtimeText": _fmt_mtime(content_ts),
                "group": gid0,
                "groupName": gname0,
                "thumbOnly": any_thumb,
                "statusBadge": "仅缩略" if any_thumb else "",
                "previewable": True,
            })

        # 3) 其余单图 / 视频 / 音频 / 文档
        for i, (p, gid, gname) in remain:
            if i in album_used or i in used:
                continue
            stf = _safe_stat(p)
            if stf is None:
                continue
            fname = os.path.basename(p)
            stem, dot_ext = os.path.splitext(fname)
            ext = dot_ext.lower()
            rel_p = self._rel_of(sess, p)
            thumb = "_缩略" in stem or "_缩略图" in rel_p
            file_mt = stf.st_mtime
            content_ts = _extract_content_ts(fname, file_mt, extra_hint=os.path.basename(os.path.dirname(p)))
            base = {
                "id": "it-" + hashlib.sha1(rel_p.encode("utf-8", "surrogatepass")).hexdigest()[:12],
                "name": fname,
                "title": stem,
                "path": rel_p,
                "ext": ext.lstrip("."),
                "size": stf.st_size,
                "mtime": content_ts,
                "fileMtime": file_mt,
                "mtimeText": _fmt_mtime(content_ts),
                "group": gid,
                "groupName": gname,
                "thumbOnly": thumb,
                "statusBadge": "仅缩略" if thumb else "",
            }
            if ext in IMAGE_EXTS:
                base.update({"kind": "image", "previewable": True, "browserPlayable": True})
            elif ext in VIDEO_EXTS:
                base.update({"kind": "video", "previewable": True, "browserPlayable": ext in BROWSER_VIDEO_EXTS})
            elif ext in AUDIO_EXTS:
                base.update({"kind": "audio", "previewable": True, "browserPlayable": ext in BROWSER_AUDIO_EXTS})
            else:
                cat = DOC_EXT_CATEGORY.get(ext, "other")
                previewable = cat in PREVIEWABLE_DOC_CATEGORIES or ext == ".csv"
                base.update({
                    "kind": "doc",
                    "docCategory": cat,
                    "previewable": previewable,
                    "browserPlayable": False,
                })
            items.append(base)
        return items

    def _discover_group_skeletons(self, sess: dict) -> list:
        """轻量枚举分组骨架（仅 os.scandir / stat，不做二次全量 os.walk）。"""
        skeletons = []
        if len(sess["roots"]) > 1:
            for idx, r in enumerate(sess["roots"]):
                st = _safe_stat(r)
                raw_name = os.path.basename(os.path.normpath(r)) or sess["title"]
                skeletons.append({
                    "id": f"@{idx}",
                    "rawName": raw_name,
                    "path": f"@{idx}",
                    "dirAbs": r,
                    "dirMtime": st.st_mtime if st else 0.0,
                })
            return skeletons
        r = sess["roots"][0]
        has_root_files = False
        root_mtime = 0.0
        try:
            entries = list(os.scandir(r))
        except OSError:
            entries = []
        for ent in entries:
            if ent.name.startswith(".") or ent.name.lower() in IGNORED_FILE_NAMES:
                continue
            try:
                if ent.is_dir(follow_symlinks=False):
                    if ent.name.lower() in IGNORED_DIR_NAMES:
                        continue
                    real_d = os.path.realpath(ent.path)
                    if not _is_within(real_d, r):
                        continue
                    st = _safe_stat(real_d)
                    skeletons.append({
                        "id": ent.name,
                        "rawName": ent.name,
                        "path": ent.name,
                        "dirAbs": real_d,
                        "dirMtime": st.st_mtime if st else 0.0,
                    })
                elif ent.is_file(follow_symlinks=True):
                    if ent.name == BATCH_REPORT_NAME and sess["profile"] in ("auto", "wechat"):
                        continue
                    real_f = os.path.realpath(ent.path)
                    if not _is_within(real_f, r):
                        continue
                    stf = _safe_stat(real_f)
                    if stf:
                        has_root_files = True
                        root_mtime = max(root_mtime, stf.st_mtime)
            except OSError:
                continue
        if has_root_files:
            skeletons.append({
                "id": ROOT_GROUP_ID,
                "rawName": ROOT_GROUP_NAME,
                "path": "",
                "dirAbs": r,
                "dirMtime": root_mtime,
            })
        return skeletons

    def _build_groups(self, sess: dict) -> list:
        skeletons = self._discover_group_skeletons(sess)
        g_stats = sess.get("group_stats") or {}
        g_meta = sess.get("group_meta") or {}
        groups = []
        for sk in skeletons:
            gid = sk["id"]
            raw_name = sk["rawName"]
            st_info = g_stats.get(gid) or {}
            meta_info = g_meta.get(gid) or {}
            display_name = str(meta_info.get("name") or "").strip() or raw_name
            alias = str(meta_info.get("alias") or "").strip() or raw_name
            try:
                latest_new = max(0, int(meta_info.get("latestNew") or 0))
            except (TypeError, ValueError):
                latest_new = 0
            kc = dict(st_info.get("kindCounts") or _empty_kind_counts())
            work_count = int(st_info.get("workCount") or 0)
            total_size = int(st_info.get("size") or 0)
            eff_mtime = float(st_info.get("mtime") or sk.get("dirMtime") or 0.0)
            avatar = str(st_info.get("avatar") or "")
            groups.append({
                "id": gid,
                "name": display_name,
                "alias": alias,
                "path": sk["path"],
                "count": work_count,
                "workCount": work_count,
                "kindCounts": kc,
                "avatar": avatar,
                "size": total_size,
                "mtime": eff_mtime,
                "mtimeText": _fmt_mtime(eff_mtime),
                "latestDate": _fmt_short_date(eff_mtime),
                "latestNew": latest_new,
            })
        return groups

    def _aggregate_all_stats(self, sess: dict, groups: list, fallback_items: list) -> tuple:
        """计算跨全部分组的汇总 kindCounts 与 allStats。"""
        all_kc = _empty_kind_counts()
        all_size = 0
        all_count = 0
        g_stats = sess.get("group_stats") or {}
        if sess.get("all_groups_scanned") or g_stats:
            for g in groups:
                kc = g.get("kindCounts") or {}
                for k in _GROUP_KIND_KEYS:
                    all_kc[k] += int(kc.get(k) or 0)
                all_count += int(g.get("workCount") or 0)
                all_size += int(g.get("size") or 0)
        else:
            for it in fallback_items:
                k = it.get("kind")
                if k in all_kc:
                    all_kc[k] += 1
                all_count += 1
                all_size += int(it.get("size") or 0)
            all_kc["photo"] = all_kc["album"] + all_kc["image"]
        all_kc["all"] = all_count
        all_stats = {"count": all_count, "size": all_size, "groups": len(groups)}
        return all_kc, all_stats

    def _scan_all_items(self, sess: dict, watch_dirs: list) -> list:
        if len(sess["roots"]) > 1:
            items = []
            for idx, r_dir in enumerate(sess["roots"]):
                gid = f"@{idx}"
                raw_name = os.path.basename(os.path.normpath(r_dir)) or f"目录 {idx + 1}"
                g_name = self._group_display_name(sess, gid, raw_name)
                watch_dirs.append(r_dir)
                items.extend(self._scan_directory_items(sess, r_dir, recursive=True, group_id=gid, group_name=g_name, watch=watch_dirs))
        else:
            items = self._scan_directory_items(sess, sess["roots"][0], recursive=True, group_id=None, group_name="", watch=watch_dirs)
        items.sort(key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("name") or "")), reverse=True)
        return items

    def _compose_scan_payload(self, sess: dict, sid: str, clean_sub: str, grp_key: str,
                              breadcrumbs: list, items: list, groups: list) -> dict:
        crumb_list = [{"name": sess["title"], "path": ""}] + breadcrumbs
        report = None
        active_profile = sess["profile"]
        report_abs = os.path.join(sess["roots"][0], BATCH_REPORT_NAME)
        if sess["profile"] in ("auto", "wechat") and os.path.isfile(report_abs):
            rst = _safe_stat(report_abs)
            report = {
                "name": BATCH_REPORT_NAME,
                "path": BATCH_REPORT_NAME,
                "size": rst.st_size if rst else 0,
                "mtime": rst.st_mtime if rst else 0,
                "mtimeText": _fmt_mtime(rst.st_mtime) if rst else "",
            }
            if sess["profile"] == "auto":
                active_profile = "wechat"

        counts = {"all": len(items), "image": 0, "album": 0, "photo": 0, "live": 0, "video": 0, "audio": 0, "doc": 0, "chat": 0, "archive": 0}
        total_size = 0
        for it in items:
            k = it.get("kind")
            if k in counts:
                counts[k] += 1
            total_size += int(it.get("size") or 0)
        counts["photo"] = counts["image"] + counts["album"]
        counts["archive"] = counts["chat"]

        all_counts, all_stats = self._aggregate_all_stats(sess, groups, items)
        total_new = sum(int(g.get("latestNew") or 0) for g in groups)

        return {
            "ok": True,
            "sid": sid,
            "title": sess["title"],
            "profile": active_profile,
            "requestedProfile": sess["profile"],
            "initialGroup": sess["initial_group"],
            "subpath": clean_sub,
            "group": grp_key if grp_key != "" else "",
            "breadcrumbs": crumb_list,
            "groups": groups,
            "items": items,
            "counts": counts,
            "allCounts": all_counts,
            "allStats": all_stats,
            "totalNew": total_new,
            "report": report,
            "stats": {
                "count": len(items),
                "size": total_size,
                "groups": len(groups),
            },
            "fromCache": False,
            "scannedAt": time.time(),
        }

    @staticmethod
    def _build_watch_entries(watched_dirs: list) -> list:
        dirs_to_watch = list(dict.fromkeys(watched_dirs))[:2000]
        entries = []
        for d in dirs_to_watch:
            st_d = _safe_stat(d)
            entries.append((d, st_d.st_mtime_ns if st_d else -1))
        return entries

    @staticmethod
    def _cache_valid(entry: dict) -> bool:
        for dpath, mt in entry.get("dirs", ()):  # 目录 mtime 感知文件增删
            st = _safe_stat(dpath)
            if st is None or st.st_mtime_ns != mt:
                return False
        return True

    def scan_session(self, sid: str, subpath: str = "", group=None, refresh=False) -> dict:
        sess = self._require_session(sid)
        clean_sub = _clean_rel(subpath, allow_empty=True)
        base_dir = self.resolve_path(sid, clean_sub, allow_root=True, must_exist=True)
        if not os.path.isdir(base_dir):
            raise GalleryError(400, "目标不是目录")

        grp = None if group in (None, "", "all") else str(group)
        if grp == ROOT_GROUP_ID:
            grp_key = ROOT_GROUP_ID
        elif grp is not None:
            # 分组筛选支持顶层目录名或 @N 根索引（@N 本身是根目录，允许 allow_root=True）
            is_index_group = bool(re.match(r"^@\d+$", grp))
            grp_abs = self.resolve_path(sid, grp, allow_root=is_index_group, must_exist=True)
            if not os.path.isdir(grp_abs):
                raise GalleryError(400, "分组目录不存在")
            if is_index_group:
                grp_key = grp
            else:
                grp_key = self._rel_of(sess, grp_abs)
        else:
            grp_key = ""

        if refresh:
            with self._lock:
                sess["cache"].clear()
                sess["group_stats"] = {}
                sess["all_groups_scanned"] = False

        cache_key = (clean_sub, grp_key or "")
        with self._lock:
            hit = sess["cache"].get(cache_key)
            if hit and not refresh and self._cache_valid(hit):
                res = dict(hit["result"])
                res["fromCache"] = True
                return res

        breadcrumbs = []
        if clean_sub:
            acc = []
            for seg in clean_sub.split("/"):
                acc.append(seg)
                prefix = "/".join(acc)
                seg_name = seg if not seg.startswith("@") else self._group_display_name(
                    sess, seg, os.path.basename(self.resolve_path(sid, prefix, allow_root=True))
                )
                breadcrumbs.append({"name": seg_name, "path": prefix})

        watched_dirs = [base_dir]
        all_items_for_cache = None
        all_watched_dirs = None
        if clean_sub:
            items = self._scan_directory_items(sess, base_dir, recursive=False, group_id=None, group_name="", watch=watched_dirs)
            for it in items:
                sample = self.resolve_path(sid, it["path"], allow_root=True, must_exist=False)
                it["group"], it["groupName"] = self._top_group_of(sess, sample)
            items.sort(key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("name") or "")), reverse=True)
        elif not grp_key:
            items = self._scan_all_items(sess, watched_dirs)
            sess["group_stats"] = _summarize_group_items(items)
            sess["all_groups_scanned"] = True
        elif not sess.get("all_groups_scanned"):
            # 首次直接带分组打开时执行一次全量扫描，确保侧栏全部分组都有头像、作品明细与日期，并缓存「全部」视图
            all_watched_dirs = [sess["roots"][0]]
            all_items_for_cache = self._scan_all_items(sess, all_watched_dirs)
            sess["group_stats"] = _summarize_group_items(all_items_for_cache)
            sess["all_groups_scanned"] = True
            items = [it for it in all_items_for_cache if it.get("group") == grp_key]
            watched_dirs = list(all_watched_dirs)
        elif grp_key == ROOT_GROUP_ID:
            r = sess["roots"][0]
            raw = []
            try:
                for ent in os.scandir(r):
                    if ent.is_file(follow_symlinks=True) and not ent.name.startswith("."):
                        if ent.name.lower() in IGNORED_FILE_NAMES or (ent.name == BATCH_REPORT_NAME and sess["profile"] in ("auto", "wechat")):
                            continue
                        stf = _safe_stat(ent.path)
                        if stf:
                            raw.append((os.path.realpath(ent.path), ROOT_GROUP_ID, self._group_display_name(sess, ROOT_GROUP_ID, ROOT_GROUP_NAME)))
            except OSError:
                pass
            items = self._normalize_files(sess, raw)
            items.sort(key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("name") or "")), reverse=True)
            grp_summary = _summarize_group_items(items)
            if ROOT_GROUP_ID in grp_summary:
                sess["group_stats"][ROOT_GROUP_ID] = grp_summary[ROOT_GROUP_ID]
            else:
                sess["group_stats"].pop(ROOT_GROUP_ID, None)
        else:
            is_index_group = bool(re.match(r"^@\d+$", grp_key))
            g_abs = self.resolve_path(sid, grp_key, allow_root=is_index_group, must_exist=True)
            raw_gname = os.path.basename(os.path.normpath(g_abs)) if is_index_group else (os.path.basename(grp_key) or grp_key)
            g_name = self._group_display_name(sess, grp_key, raw_gname)
            items = self._scan_directory_items(sess, g_abs, recursive=True, group_id=grp_key, group_name=g_name, watch=watched_dirs)
            items.sort(key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("name") or "")), reverse=True)
            grp_summary = _summarize_group_items(items)
            if grp_key in grp_summary:
                sess["group_stats"][grp_key] = grp_summary[grp_key]
            else:
                sess["group_stats"].pop(grp_key, None)

        groups = self._build_groups(sess)
        payload = self._compose_scan_payload(sess, sid, clean_sub, grp_key, breadcrumbs, items, groups)
        watch_entries = self._build_watch_entries(watched_dirs)
        with self._lock:
            if all_items_for_cache is not None and all_watched_dirs is not None:
                all_payload = self._compose_scan_payload(sess, sid, "", "", [], all_items_for_cache, groups)
                sess["cache"][("", "")] = {"dirs": self._build_watch_entries(all_watched_dirs), "result": all_payload}
            sess["cache"][cache_key] = {"dirs": watch_entries, "result": payload}
        return dict(payload)

    def _top_group_of(self, sess: dict, abs_path: str):
        r = self._primary_root_for(sess, abs_path)
        if len(sess["roots"]) > 1:
            idx = sess["roots"].index(r)
            gid = f"@{idx}"
            raw_name = os.path.basename(os.path.normpath(r)) or f"目录 {idx + 1}"
            return gid, self._group_display_name(sess, gid, raw_name)
        rel = os.path.relpath(abs_path, r)
        if rel == "." or os.sep not in rel:
            return ROOT_GROUP_ID, self._group_display_name(sess, ROOT_GROUP_ID, ROOT_GROUP_NAME)
        first = rel.split(os.sep)[0]
        return first, self._group_display_name(sess, first, first)

    def _invalidate_session(self, sid: str) -> None:
        with self._lock:
            sess = self._sessions.get(sid)
            if sess:
                sess["cache"].clear()
                sess["group_stats"] = {}
                sess["all_groups_scanned"] = False

    def read_text(self, sid: str, rel_path, limit: int = MAX_TEXT_BYTES) -> dict:
        clean = _clean_rel(rel_path, allow_empty=False)
        abs_p = self.resolve_path(sid, clean, allow_root=False, must_exist=True)
        if not os.path.isfile(abs_p):
            raise GalleryError(400, "目标不是文件")
        limit = max(1024, min(int(limit or MAX_TEXT_BYTES), 4 * 1024 * 1024))
        with open(abs_p, "rb") as f:
            raw = f.read(limit + 1)
        truncated = len(raw) > limit
        if truncated:
            raw = raw[:limit]
        encoding = "utf-8"
        text = None
        if raw.startswith(b"\xef\xbb\xbf"):
            text = raw.decode("utf-8-sig", "replace")
            encoding = "utf-8-sig"
        elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16", "replace")
            encoding = "utf-16"
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gbk", "replace")
                encoding = "gbk"
        st = _safe_stat(abs_p) or os.stat_result((0,) * 10)
        return {
            "ok": True,
            "path": clean,
            "name": os.path.basename(abs_p),
            "content": text,
            "encoding": encoding,
            "size": st.st_size,
            "truncated": truncated,
            "limit": limit,
            "mtime": st.st_mtime,
            "mtimeText": _fmt_mtime(st.st_mtime),
        }

    def open_native(self, sid: str, rel_path) -> dict:
        clean = _clean_rel(rel_path, allow_empty=True)
        abs_p = self.resolve_path(sid, clean, allow_root=True, must_exist=True)
        opener = self._opener or _default_open
        try:
            opener(abs_p)
        except OSError as e:
            raise GalleryError(500, f"系统打开失败：{e}") from e
        return {"ok": True, "path": clean}

    def reveal(self, sid: str, rel_path) -> dict:
        clean = _clean_rel(rel_path, allow_empty=False)
        abs_p = self.resolve_path(sid, clean, allow_root=False, must_exist=True)
        revealer = self._revealer or _default_reveal
        try:
            revealer(abs_p)
        except OSError as e:
            raise GalleryError(500, f"定位文件失败：{e}") from e
        return {"ok": True, "path": clean}

    def trash_items(self, sid: str, paths) -> dict:
        if not isinstance(paths, list) or not paths:
            raise GalleryError(400, "请提供要移入回收站的路径列表")
        sess = self._require_session(sid)
        resolved = []
        seen = set()
        for raw in paths:
            clean = _clean_rel(raw, allow_empty=True)
            abs_p = self.resolve_path(sid, clean, allow_root=False, must_exist=True)
            if _same_path(abs_p, os.path.dirname(abs_p)) or abs_p in sess["roots"]:
                raise GalleryError(403, "禁止删除会话根目录")
            key = _norm_cmp(abs_p)
            if key not in seen:
                seen.add(key)
                resolved.append(abs_p)
        trasher = self._trasher or _default_trash
        try:
            out = trasher(resolved)
        except OSError as e:
            raise GalleryError(500, f"回收站操作异常：{e}") from e
        if isinstance(out, tuple):
            ok, msg = (bool(out[0]), out[1] if len(out) > 1 else "")
        elif isinstance(out, dict):
            ok, msg = bool(out.get("ok")), str(out.get("error") or "")
        else:
            ok, msg = bool(out), ""
        self._invalidate_session(sid)
        if not ok:
            raise GalleryError(500, msg or "移入回收站未完成")
        return {"ok": True, "trashed": len(resolved)}

    def thumb_file(self, sid: str, rel_path, width: int = 360):
        """返回 (图片绝对路径, MIME)；视频抽帧不可用时返回 None 由上层回 404。"""
        clean = _clean_rel(rel_path, allow_empty=False)
        abs_p = self.resolve_path(sid, clean, allow_root=False, must_exist=True)
        if not os.path.isfile(abs_p):
            raise GalleryError(404, "文件不存在")
        try:
            w = int(width)
        except (TypeError, ValueError):
            w = 360
        w = max(96, min(w, 960))
        for bucket in (120, 180, 240, 360, 480, 720, 960):
            if w <= bucket:
                w = bucket
                break
        ext = os.path.splitext(abs_p)[1].lower()
        st = _safe_stat(abs_p)
        if st is None:
            raise GalleryError(404, "文件不存在")
        key_raw = f"{_norm_cmp(abs_p)}|{st.st_mtime_ns}|{st.st_size}|{w}"
        key_hash = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()
        cache_path = os.path.join(self._cache_dir, f"{key_hash}.jpg")

        if ext in IMAGE_EXTS:
            try:
                from PIL import Image, ImageOps
            except Exception:
                return abs_p, _guess_mime(abs_p)
            if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
                return cache_path, "image/jpeg"
            lk = _get_thumb_lock(cache_path)
            with lk:
                if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
                    return cache_path, "image/jpeg"
                os.makedirs(self._cache_dir, exist_ok=True)
                tmp = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp.jpg"
                try:
                    with Image.open(abs_p) as im:
                        im = ImageOps.exif_transpose(im)
                        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                            rgba = im.convert("RGBA")
                            bg = Image.new("RGB", rgba.size, (18, 18, 22))
                            bg.paste(rgba, mask=rgba.split()[-1])
                            im = bg
                        elif im.mode != "RGB":
                            im = im.convert("RGB")
                        im.thumbnail((w, w * 2), Image.Resampling.LANCZOS)
                        im.save(tmp, format="JPEG", quality=76, optimize=True)
                    if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                        os.replace(tmp, cache_path)
                        return cache_path, "image/jpeg"
                except Exception:
                    return abs_p, _guess_mime(abs_p)
                finally:
                    if os.path.isfile(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                return abs_p, _guess_mime(abs_p)

        if ext in VIDEO_EXTS:
            if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
                return cache_path, "image/jpeg"
            ffmpeg = _find_ffmpeg()
            if not ffmpeg:
                return None
            os.makedirs(self._cache_dir, exist_ok=True)
            tmp = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp.jpg"
            cflags = CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                for ss in ("0.5", "0"):
                    try:
                        subprocess.run(
                            [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", ss,
                             "-i", abs_p, "-frames:v", "1", "-vf", f"scale={w}:-2",
                             "-q:v", "6", "-y", tmp],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=12, creationflags=cflags,
                        )
                    except Exception:
                        pass
                    if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                        os.replace(tmp, cache_path)
                        return cache_path, "image/jpeg"
            finally:
                if os.path.isfile(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
        return None


# ── HTTP 路由与流式响应（可挂载到任意 BaseHTTPRequestHandler） ──────────────────

def _send_json(handler, code: int, obj, head_only: bool = False) -> None:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if not head_only and handler.command != "HEAD":
        try:
            handler.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass


def serve_gallery_html(handler, token: str = "", head_only: bool = False) -> None:
    html_path = gallery_index_html_path()
    if not os.path.isfile(html_path):
        _send_json(handler, 404, {"ok": False, "error": "画廊页面资产缺失"}, head_only=head_only)
        return
    with open(html_path, "rb") as f:
        data = f.read()
    if token:
        inject = f"<script>window.__GALLERY_TOKEN__={json.dumps(token)};</script>".encode("utf-8")
        if b"</head>" in data:
            data = data.replace(b"</head>", inject + b"</head>", 1)
        else:
            data = inject + data
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if not head_only and handler.command != "HEAD":
        try:
            handler.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass


def serve_file_stream(handler, fpath: str, head_only: bool = False,
                      cache_control: str = "private, max-age=3600") -> None:
    try:
        st = os.stat(fpath)
    except OSError:
        _send_json(handler, 404, {"ok": False, "error": "文件不存在"}, head_only=head_only)
        return
    file_size = st.st_size
    ext = os.path.splitext(fpath)[1].lower()
    ctype = _guess_mime(fpath)
    etag = f'W/"{st.st_mtime_ns}-{file_size}"'
    range_hdr = (handler.headers.get("Range") or "").strip()
    inm = (handler.headers.get("If-None-Match") or "").strip()

    if not range_hdr and inm and inm == etag:
        handler.send_response(304)
        handler.send_header("ETag", etag)
        handler.send_header("Cache-Control", cache_control)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return

    accept_enc = (handler.headers.get("Accept-Encoding") or "").lower()
    if not range_hdr and ext in GZIP_EXTS and file_size > 1024 and "gzip" in accept_enc:
        try:
            with open(fpath, "rb") as f:
                raw = f.read()
            gz_bytes = gzip.compress(raw, compresslevel=6)
        except OSError:
            gz_bytes = None
        if gz_bytes is not None:
            handler.send_response(200)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Encoding", "gzip")
            handler.send_header("Vary", "Accept-Encoding")
            handler.send_header("ETag", etag)
            handler.send_header("Cache-Control", cache_control)
            handler.send_header("Content-Length", str(len(gz_bytes)))
            handler.end_headers()
            if not head_only and handler.command != "HEAD":
                try:
                    handler.wfile.write(gz_bytes)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
            return

    start, end, status = 0, max(0, file_size - 1), 200
    if range_hdr:
        m = RANGE_RE.match(range_hdr)
        if not m or file_size <= 0:
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{file_size}")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        s_str, e_str = m.groups()
        if s_str == "" and e_str == "":
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{file_size}")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        if s_str == "":
            suffix = int(e_str)
            if suffix <= 0:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{file_size}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(s_str)
            end = int(e_str) if e_str else file_size - 1
        if start >= file_size or end < start or start > end:
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{file_size}")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        end = min(end, file_size - 1)
        if end < start:
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{file_size}")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        status = 206

    length = (end - start + 1) if file_size > 0 else 0
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("ETag", etag)
    handler.send_header("Cache-Control", cache_control)
    handler.send_header("Content-Length", str(length))
    if status == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
    handler.end_headers()
    if head_only or handler.command == "HEAD" or length == 0:
        return
    try:
        with open(fpath, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(262144, remaining))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return


def _query_dict(raw_query: str) -> dict:
    return {k: v[0] for k, v in urllib.parse.parse_qs(raw_query, keep_blank_values=True).items()}


def _header_token_ok(handler, token: str) -> bool:
    if not token:
        return False
    got = handler.headers.get("X-Auth-Token") or ""
    if got and secrets.compare_digest(got, token):
        return True
    qtok = _query_dict(urllib.parse.urlparse(handler.path).query).get("token") or ""
    return bool(qtok) and secrets.compare_digest(qtok, token)


def gallery_request_authorized(handler, manager: GalleryManager, token: str,
                               sid_hint: str = "") -> bool:
    client_ip = (getattr(handler, "client_address", None) or ("127.0.0.1",))[0]
    if not is_loopback_address(client_ip):
        return False
    if _header_token_ok(handler, token):
        return True
    sid = sid_hint
    if not sid:
        sid = _query_dict(urllib.parse.urlparse(handler.path).query).get("sid") or ""
    return bool(sid) and manager.has_session(sid)


def is_gallery_path(path: str) -> bool:
    return path in ("/gallery", "/gallery/", "/gallery/index.html") or path.startswith("/api/gallery/")


def dispatch_gallery_get(handler, manager: GalleryManager, token: str = "",
                         check_auth=None) -> bool:
    """处理画廊 GET/HEAD 路由；命中返回 True，未命中返回 False。"""
    parsed = urllib.parse.urlparse(handler.path)
    path = parsed.path
    qs = _query_dict(parsed.query)
    head_only = (handler.command == "HEAD")

    if path in ("/gallery", "/gallery/", "/gallery/index.html"):
        serve_gallery_html(handler, token=token, head_only=head_only)
        return True
    if not path.startswith("/api/gallery/"):
        return False

    def authed(sid_hint=""):
        if check_auth is not None:
            return check_auth(sid_hint)
        return gallery_request_authorized(handler, manager, token, sid_hint)

    try:
        if path == "/api/gallery/index":
            if not authed(qs.get("sid") or ""):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"}, head_only)
                return True
            payload = manager.scan_session(
                qs.get("sid") or "",
                subpath=qs.get("subpath") or "",
                group=qs.get("group") or None,
                refresh=qs.get("refresh") in ("1", "true", "yes"),
            )
            _send_json(handler, 200, payload, head_only)
            return True

        if path == "/api/gallery/file":
            if not authed(qs.get("sid") or ""):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"}, head_only)
                return True
            sid = qs.get("sid") or ""
            manager._require_session(sid)
            fpath = manager.resolve_path(sid, qs.get("path") or "", allow_root=False, must_exist=True)
            if not os.path.isfile(fpath):
                _send_json(handler, 404, {"ok": False, "error": "目标不是文件"}, head_only)
                return True
            serve_file_stream(handler, fpath, head_only=head_only)
            return True

        if path.startswith(SHARE_PREFIX):
            rest_enc = handler.path.split("?", 1)[0].split("#", 1)[0][len(SHARE_PREFIX):]
            slash_idx = rest_enc.find("/")
            if slash_idx <= 0:
                _send_json(handler, 403, {"ok": False, "error": "缺少资源路径"}, head_only)
                return True
            sid = urllib.parse.unquote(rest_enc[:slash_idx])
            rel_raw = urllib.parse.unquote(rest_enc[slash_idx + 1:])
            if not authed(sid):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"}, head_only)
                return True
            manager._require_session(sid)
            fpath = manager.resolve_path(sid, rel_raw, allow_root=False, must_exist=True)
            if os.path.isdir(fpath):
                idx_file = os.path.join(fpath, "index.html")
                if os.path.isfile(idx_file):
                    fpath = idx_file
                else:
                    _send_json(handler, 404, {"ok": False, "error": "不是文件"}, head_only)
                    return True
            serve_file_stream(handler, fpath, head_only=head_only)
            return True

        if path == "/api/gallery/thumb":
            if not authed(qs.get("sid") or ""):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"}, head_only)
                return True
            out = manager.thumb_file(qs.get("sid") or "", qs.get("path") or "", qs.get("w") or "360")
            if not out:
                _send_json(handler, 404, {"ok": False, "error": "缩略图不可用"}, head_only)
                return True
            tpath, tctype = out
            st = _safe_stat(tpath)
            if st is None:
                _send_json(handler, 404, {"ok": False, "error": "文件不存在"}, head_only)
                return True
            # 缩略图缓存文件可直接按文件流发送（图片原图回退同样支持 304）
            serve_file_stream(handler, tpath, head_only=head_only, cache_control="private, max-age=3600")
            return True

        if path == "/api/gallery/text":
            if not authed(qs.get("sid") or ""):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"}, head_only)
                return True
            res = manager.read_text(qs.get("sid") or "", qs.get("path") or "")
            _send_json(handler, 200, res, head_only)
            return True

        _send_json(handler, 404, {"ok": False, "error": "not found"}, head_only)
        return True
    except GalleryError as e:
        _send_json(handler, e.status, {"ok": False, "error": e.message}, head_only)
        return True
    except Exception as e:
        _send_json(handler, 500, {"ok": False, "error": f"内部错误：{type(e).__name__}"}, head_only)
        return True


def dispatch_gallery_post(handler, data: dict, manager: GalleryManager, token: str = "",
                          check_auth=None) -> bool:
    path = urllib.parse.urlparse(handler.path).path
    if not path.startswith("/api/gallery/"):
        return False
    data = data if isinstance(data, dict) else {}
    body_token = str(data.get("token") or "")

    def authed(sid_hint=""):
        client_ip = (getattr(handler, "client_address", None) or ("127.0.0.1",))[0]
        if not is_loopback_address(client_ip):
            return False
        if check_auth is not None and check_auth(sid_hint):
            return True
        if token:
            got_hdr = handler.headers.get("X-Auth-Token") or ""
            if got_hdr and secrets.compare_digest(got_hdr, token):
                return True
            if body_token and secrets.compare_digest(body_token, token):
                return True
        return bool(sid_hint) and manager.has_session(sid_hint)

    try:
        if path in ("/api/gallery/open-native", "/api/gallery/reveal"):
            sid = str(data.get("sid") or "")
            if not authed(sid):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"})
                return True
            rel = data.get("path") or ""
            res = manager.open_native(sid, rel) if path.endswith("open-native") else manager.reveal(sid, rel)
            _send_json(handler, 200, res)
            return True

        if path == "/api/gallery/trash":
            sid = str(data.get("sid") or "")
            if not authed(sid):
                _send_json(handler, 403, {"ok": False, "error": "unauthorized"})
                return True
            res = manager.trash_items(sid, data.get("paths"))
            _send_json(handler, 200, res)
            return True

        _send_json(handler, 404, {"ok": False, "error": "not found"})
        return True
    except GalleryError as e:
        _send_json(handler, e.status, {"ok": False, "error": e.message})
        return True
    except Exception as e:
        _send_json(handler, 500, {"ok": False, "error": f"内部错误：{type(e).__name__}"})
        return True


def create_gallery_server(manager: GalleryManager = None, token: str = None, port: int = 0):
    """创建独立的 127.0.0.1 画廊 HTTP 服务（返回 (server, port, token)）。"""
    mgr = manager or GalleryManager()
    tok = token if token is not None else secrets.token_urlsafe(24)

    class GalleryHTTPServer(ThreadingHTTPServer):
        daemon_threads = True

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_GET(self):
            if not dispatch_gallery_get(self, mgr, token=tok):
                _send_json(self, 404, {"ok": False, "error": "not found"})

        def do_HEAD(self):
            if not dispatch_gallery_get(self, mgr, token=tok):
                _send_json(self, 404, {"ok": False, "error": "not found"}, head_only=True)

        def do_POST(self):
            if not urllib.parse.urlparse(self.path).path.startswith("/api/gallery/"):
                _send_json(self, 404, {"ok": False, "error": "not found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                n = 0
            raw = self.rfile.read(min(max(n, 0), 4 * 1024 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8")) if raw else {}
            except (ValueError, UnicodeDecodeError):
                data = {}
            if not dispatch_gallery_post(self, data, mgr, token=tok):
                _send_json(self, 404, {"ok": False, "error": "not found"})

    srv = GalleryHTTPServer(("127.0.0.1", int(port)), Handler)
    return srv, srv.server_address[1], tok


def build_gallery_url(port: int, sid: str, token: str = "", group: str = "") -> str:
    qs = {"sid": sid}
    if token:
        qs["token"] = token
    if group:
        qs["group"] = group
    return f"http://127.0.0.1:{int(port)}/gallery/?" + urllib.parse.urlencode(qs)


__all__ = [
    "GalleryError", "GalleryManager", "MAX_TEXT_BYTES", "ROOT_GROUP_ID",
    "create_gallery_server", "build_gallery_url", "open_gallery_window",
    "gallery_index_html_path", "is_gallery_path", "dispatch_gallery_get",
    "dispatch_gallery_post", "is_loopback_address",
]

# -*- coding: utf-8 -*-
"""多目标主页日更薄封装运行器（独立 Cookie，不混入收藏知识库）。

设计原则：
- 不在源码中写死任何个人路径、账号昵称或目标 URL；
- 不复制、不记录、不上传任何 Cookie 内容；
- 运行前备份 `Volume/settings.json` 原始字节与 SHA256，结束后在 `finally`
  中原子恢复并二次校验哈希；
- 与收藏同步及每周增量共用 `engine.ProjectLock(project_dir, kind="client")`。

实现已拆分到 ``homepage_monitor_pkg/``；本文件静态 re-export 全部原有符号并通过门面动态回查支持 monkeypatch。"""
from __future__ import annotations

_HOMEPAGE_MONITOR_FACADE = True

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import config
import detect
import engine
from common import data_dir

from homepage_monitor_pkg.base import (  # noqa: F401
    TIMEOUT_SECS,
    MAX_NEW_FILES,
    CREATE_NO_WINDOW,
    AWEME_RE,
    SEC_UID_RE,
    VIDEO_EXTS,
    IMAGE_EXTS,
    _FAST_PROBE_SCRIPT,
    _hidden_popen_kwargs,
    _parse_dt,
    _extract_sec_uid,
    cooldown_hours,
    compute_due_info,
    _incremental_earliest,
    _earliest_to_timestamp,
    _now_str,
    _sha256_bytes,
    _safe_mark,
    _sanitize_mark,
    _parse_legacy_output,
    _update_streak,
)
from homepage_monitor_pkg.files import (  # noqa: F401
    state_path,
    load_state,
    save_state,
    _detect_target_subdir,
    seed_existing_aweme_ids,
    _unique_dest_path,
    _move_staged_into_dest,
    resolve_cookie_path,
    resolve_relogin_script,
    _read_cookie_nonempty,
    _snapshot_files,
    _count_files,
    _atomic_write_bytes,
    _recover_backup_if_needed,
)
from homepage_monitor_pkg.runner import (  # noqa: F401
    _wait_process,
    run_target,
    _fast_probe_targets,
)
from homepage_monitor_pkg.ops import (  # noqa: F401
    refresh_counts,
    _run_post_sync_hook,
    run_all,
    refresh_cookie,
)

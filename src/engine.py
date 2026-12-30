# -*- coding: utf-8 -*-
"""整理引擎：状态 / 预检 / 整批整理 / 只导出 / 续跑。

设计口径与 wx V0.4.3 相同：
  · 主界面一次操作 = 一个带时间戳的批次目录，绝不覆盖已有文件
  · 引擎把每一步做成事件（phase / stage / page / item / gap），界面只负责渲染
  · 关键门禁在引擎里，不依赖界面：账号不符、条数骤降都在这里中止

实现已拆分到 ``engine_pkg/``；本文件静态 re-export 全部原有符号并通过门面动态回查支持 monkeypatch。"""

_ENGINE_FACADE = True

import datetime as dt
import ctypes
import hashlib
import json
import os
import shutil
import threading
import time
import traceback
import config
import detect
import kbreport
import manifest
import pipeline
import subcat
from common import VERSION

from engine_pkg.base import (  # noqa: F401
    STATE_NAME,
    LOG_DIR,
    safe_call,
    _emit,
    _say,
    _now,
    parse_range,
    batch_label,
    _unique_batch,
    _write_state,
    read_state,
    load_rows,
    load_concepts,
    _atomic_write_text,
    _atomic_dump_json,
)
from engine_pkg.locks import (  # noqa: F401
    _project_mutex_name,
    _mutex_open,
    _weekly_lock_check,
    lock_status,
    ProjectLock,
)
from engine_pkg.status import (  # noqa: F401
    status,
    preflight,
)
from engine_pkg.maintenance import (  # noqa: F401
    cleanup_orphans,
    _rollback_bad_raw,
    _run_rebuild_phase,
)
from engine_pkg.sync_ops import (  # noqa: F401
    sync,
    _sync_locked,
    export_only,
)
from engine_pkg.retry_ops import (  # noqa: F401
    retry,
    _retry_locked,
    transcribe_missing,
)

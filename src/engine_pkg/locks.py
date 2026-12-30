# -*- coding: utf-8 -*-
"""项目互斥体命名、跨进程锁检查与 ProjectLock 上下文锁。"""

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
import sys


from engine_pkg.base import _facade


def _project_mutex_name(project, kind):
    """互斥体名：Local\\douyin-fav-sync.<kind>.<哈希>（哈希 = 规范化项目路径 sha256 前 12 位）。"""
    try:
        path = os.path.abspath(os.path.normpath(str(project or "").strip()))
    except (OSError, ValueError):
        return ""
    if not path or not str(project or "").strip():
        return ""
    h = hashlib.sha256(os.path.normcase(path).encode("utf-8", "replace")).hexdigest()[:12]
    return f"Local\\douyin-fav-sync.{kind}.{h}"


def _mutex_open(name):
    """互斥体对象是否存在（= 对方是否持锁）。只查存在，不等待、不取所有权。"""
    if not name or os.name != "nt":
        return False
    k32 = ctypes.windll.kernel32
    for access in (0x1F0001, 0x00100001):   # MUTEX_ALL_ACCESS → SYNCHRONIZE|MUTEX_QUERY_STATE
        handle = k32.OpenMutexW(access, False, name)
        if handle:
            k32.CloseHandle(handle)
            return True
    return False


def _weekly_lock_check(project):
    if _facade()._mutex_open(_facade()._project_mutex_name(project, "weekly")):
        return ("检测到每周增量任务正在运行（项目互斥体活跃）；两条编排并发写"
                "同一知识库会互相覆盖，本轮中止，等它结束后再试。")
    return ""


def lock_status(project):
    """只读检查项目当前被哪一类互斥体占用（weekly / client / ""）。"""
    if _facade()._mutex_open(_facade()._project_mutex_name(project, "weekly")):
        return "weekly"
    if _facade()._mutex_open(_facade()._project_mutex_name(project, "client")):
        return "client"
    return ""


class ProjectLock:
    """项目写锁：同一项目同一时刻只允许一条编排动它。

    · `acquire()` 返回 `""` = 拿到；否则返回人话原因，调用方直接中止并原样提示。
    · `release()` 幂等；调用方用 `try/finally` 包住整段编排，异常路径也不会漏放。
    · 跨进程判定必须检查 `CreateMutexW` 后的 `ERROR_ALREADY_EXISTS (183)`，
      否则不同进程会双双拿到同一互斥体。
    · 同进程重复 acquire 同一项目立即被挡（系统互斥体对同线程是同名递归成功，
      不能靠它判重入，另用进程内集合记账）。
    """

    _held = set()

    def __init__(self, project, kind="client"):
        self.project = project
        self.kind = kind
        self.name = _facade()._project_mutex_name(project, kind)
        self.handle = None
        self._owned = False

    def acquire(self):
        if os.name != "nt":
            return ""
        if not self.name:
            return ("项目路径无法规范化，拿不到项目锁；为避免两条编排并发写同一知识库，本轮中止。")
        if self.kind == "client":
            weekly_msg = _facade()._weekly_lock_check(self.project)
            if weekly_msg:
                return weekly_msg
        if self.name in _facade().ProjectLock._held:
            return ("本程序已在跑另一轮整理（同一项目）；两条编排并发写同一知识库会互相覆盖，"
                    "本轮中止，等它结束后再试。")
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ctypes.set_last_error(0)
        handle = k32.CreateMutexW(None, False, self.name)
        err = ctypes.get_last_error()
        if not handle:
            return f"无法创建项目互斥体（err={err}）；为避免并发覆盖同一知识库，本轮中止。"
        if err == 183:  # ERROR_ALREADY_EXISTS
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass
            return ("检测到另一进程正在操作同一项目（项目互斥体活跃）；为避免并发写同一知识库"
                    "或覆盖配置，本轮中止，等它结束后再试。")
        self.handle = handle
        self._owned = True
        _facade().ProjectLock._held.add(self.name)
        return ""

    def release(self):
        if not self._owned:
            return
        self._owned = False
        _facade().ProjectLock._held.discard(self.name)
        handle, self.handle = self.handle, None
        if not handle:
            return
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False

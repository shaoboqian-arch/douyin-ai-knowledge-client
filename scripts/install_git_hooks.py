# -*- coding: utf-8 -*-
"""一行安装 pre-push 净化门禁钩子（新克隆仓库执行一次即可）。

用法：
    python scripts/install_git_hooks.py            # 安装 / 更新 .git/hooks/pre-push
    python scripts/install_git_hooks.py --check    # 只检查是否已安装且与版本化模板一致

钩子模板随仓库版本化保存在 scripts/hooks/pre-push；本脚本把它复制到
git 实际使用的钩子目录（支持 core.hooksPath 与 worktree）。
若目标位置已有内容不同的 pre-push，会先备份为 pre-push.bak-<时间戳> 再覆盖。
"""
import argparse
import os
import shutil
import stat
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(ROOT, "scripts", "hooks", "pre-push")


def git(*args):
    r = subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "git 命令失败")
    return r.stdout.strip()


def hooks_dir():
    path = git("rev-parse", "--git-path", "hooks")
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def same(a, b):
    if not os.path.isfile(a) or not os.path.isfile(b):
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read().replace(b"\r\n", b"\n") == fb.read().replace(b"\r\n", b"\n")


def main():
    ap = argparse.ArgumentParser(description="安装 pre-push 净化门禁钩子")
    ap.add_argument("--check", action="store_true", help="只检查，不写入")
    args = ap.parse_args()

    if not os.path.isfile(TEMPLATE):
        print("FAIL 找不到钩子模板 scripts/hooks/pre-push")
        return 1
    try:
        target_dir = hooks_dir()
    except (RuntimeError, OSError) as exc:
        print(f"FAIL 无法定位 git 钩子目录：{exc}")
        return 1
    target = os.path.join(target_dir, "pre-push")

    if same(TEMPLATE, target):
        print("PASS pre-push 钩子已安装，且与 scripts/hooks/pre-push 一致")
        return 0
    if args.check:
        print("FAIL pre-push 钩子未安装或与 scripts/hooks/pre-push 不一致，请运行 python scripts/install_git_hooks.py")
        return 1

    os.makedirs(target_dir, exist_ok=True)
    if os.path.exists(target):
        backup = target + ".bak-" + time.strftime("%Y%m%d%H%M%S")
        shutil.copy2(target, backup)
        print("提示 原有 pre-push 与模板不同，已备份为 " + os.path.basename(backup))
    with open(TEMPLATE, "rb") as f:
        data = f.read().replace(b"\r\n", b"\n")
    with open(target, "wb") as f:
        f.write(data)
    mode = os.stat(target).st_mode
    os.chmod(target, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if not same(TEMPLATE, target):
        print("FAIL 写入后校验不一致")
        return 1
    print("PASS 已安装 pre-push 钩子：推送前自动运行 tests/verify_public_safe.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())

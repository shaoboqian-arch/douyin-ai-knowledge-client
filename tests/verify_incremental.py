# -*- coding: utf-8 -*-
"""离线单测：验证 #16-2 V0.2.5 快速增量透传、回退全量、Web UI 与 MCP schema。"""
import json
import os
import shutil
import sys
import tempfile
import threading
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import common  # noqa: E402
import config  # noqa: E402
import engine  # noqa: E402
import mcp_server  # noqa: E402
import web_ui  # noqa: E402

SEC = "SEC_UID_PLACEHOLDER_INC_0001"
MOCK_EXTRACT = f'''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
Path("last_args.json").write_text(json.dumps(args), encoding="utf-8")
is_inc = "--incremental" in args
raw_path = Path("output/favorites_raw.json")
raw_path.parent.mkdir(parents=True, exist_ok=True)
existing = []
if raw_path.is_file():
    try:
        existing = json.loads(raw_path.read_text(encoding="utf-8"))
    except Exception:
        existing = []
if is_inc:
    new_item = {{"aweme_id": "9000000000000000002", "desc": "增量新条", "create_time": 1766640000, "author": {{"nickname": "作者A"}}}}
    merged = [new_item] + [x for x in existing if x.get("aweme_id") != new_item["aweme_id"]]
    print("[collect] 增量早停: 连续 2 页均已存在，停止翻页")
    print(f"[collect] 增量合并完成: 本轮抓取 1 条，新增 1 条")
else:
    merged = [
        {{"aweme_id": "9000000000000000001", "desc": "旧条1", "create_time": 1766630000, "author": {{"nickname": "作者A"}}}},
    ]
raw_path.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
print("[self-profile] 账号: 测试号  sec_uid: {SEC}")
print(f"[collect] 第 1 页完成, 累计 {{len(merged)}} 条")
print(f"[collect] 共获取 {{len(merged)}} 条收藏")
print(f"DONE rows={{len(merged)}}")
'''

MOCK_DIFF = '''import json
from pathlib import Path
raw = json.loads(Path("output/favorites_raw.json").read_text(encoding="utf-8"))
print(f"发现新增 0 条")
'''

MOCK_TABLES = '''import json
from pathlib import Path
raw = json.loads(Path("output/favorites_raw.json").read_text(encoding="utf-8"))
rows = []
for it in raw:
    rows.append({
        "作品ID": it["aweme_id"],
        "标题/文案": it.get("desc", ""),
        "类型": "视频",
        "AI相关": "是",
        "AI类别": "AI效率办公",
        "核心内容归纳": "测试",
        "内容介绍": "测试介绍",
        "作者": "作者A",
        "发布时间": "2026-12-25 10:00:00",
        "点赞数": 10,
        "时长": "00:30",
        "作品链接": f"https://www.douyin.com/video/{it['aweme_id']}",
    })
Path("work").mkdir(parents=True, exist_ok=True)
Path("work/rows_merged.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
print(f"TABLES rows={len(rows)}")
'''

MOCK_OK = 'print("OK")\n'


def _make_project(base: str, with_baseline: bool) -> str:
    proj = os.path.join(base, "proj")
    kb = os.path.join(base, "kb")
    for sub in ("output", "work", "Volume", ".venv/Scripts"):
        os.makedirs(os.path.join(proj, sub), exist_ok=True)
    os.makedirs(os.path.join(kb, "01_AI笔记"), exist_ok=True)
    with open(os.path.join(kb, "00_入口.md"), "w", encoding="utf-8") as f:
        f.write("# 入口\n")
    with open(os.path.join(proj, "Volume", "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"cookie": "test=1"}, f)
    with open(os.path.join(proj, "extract_favorites.py"), "w", encoding="utf-8") as f:
        f.write(MOCK_EXTRACT)
    with open(os.path.join(proj, "weekly_prepare.py"), "w", encoding="utf-8") as f:
        f.write(MOCK_DIFF)
    with open(os.path.join(proj, "make_tables.py"), "w", encoding="utf-8") as f:
        f.write(MOCK_TABLES)
    for name in ("gen_obsidian.py", "audit_obsidian.py"):
        with open(os.path.join(proj, name), "w", encoding="utf-8") as f:
            f.write(MOCK_OK)
    if with_baseline:
        old_raw = [{"aweme_id": "9000000000000000001", "desc": "旧条1", "create_time": 1766630000, "author": {"nickname": "作者A"}}]
        with open(os.path.join(proj, "output", "favorites_raw.json"), "w", encoding="utf-8") as f:
            json.dump(old_raw, f, ensure_ascii=False)
        old_rows = [{"作品ID": "9000000000000000001", "标题/文案": "旧条1", "类型": "视频", "AI相关": "是"}]
        with open(os.path.join(proj, "work", "rows_merged.json"), "w", encoding="utf-8") as f:
            json.dump(old_rows, f, ensure_ascii=False)
    return proj


def main():
    assert common.VERSION == "0.2.6", f"expected VERSION 0.2.6, got {common.VERSION}"
    tmp = tempfile.mkdtemp(prefix="dy_inc_test_")
    old_cfg_env = os.environ.get("DYSYNC_CONFIG")
    old_prefs_env = os.environ.get("DYSYNC_PREFS")
    try:
        cfg_file = os.path.join(tmp, "config.json")
        prefs_file = os.path.join(tmp, "prefs.json")
        os.environ["DYSYNC_CONFIG"] = cfg_file
        os.environ["DYSYNC_PREFS"] = prefs_file

        # 1) 有基线：增量采集透传 --incremental，保留旧条并新增
        proj1 = _make_project(os.path.join(tmp, "c1"), with_baseline=True)
        kb1 = os.path.join(tmp, "c1", "kb")
        config.save({
            "project_dir": proj1,
            "python": sys.executable,
            "kb_dir": kb1,
            "kb_enabled": True,
            "expect_sec_uid": SEC,
            "expect_nickname": "测试号",
        })
        r1 = engine.sync(os.path.join(tmp, "out1"), project_dir=proj1, incremental=True, skip_if_unchanged=False)
        assert r1["ok"], f"incremental sync failed: {r1}"
        args1 = json.load(open(os.path.join(proj1, "last_args.json"), encoding="utf-8"))
        assert "--incremental" in args1, f"expected --incremental in {args1}"
        assert r1["state"]["collect"]["collect_mode"] == "incremental"
        assert r1["collect_total"] == 2
        rep_text = json.dumps(r1["report"], ensure_ascii=False)
        assert "快速增量" in rep_text, f"expected 快速增量 in report: {rep_text}"

        # 2) 无基线：自动回退全量，不传 --incremental
        proj2 = _make_project(os.path.join(tmp, "c2"), with_baseline=False)
        kb2 = os.path.join(tmp, "c2", "kb")
        config.save({
            "project_dir": proj2,
            "python": sys.executable,
            "kb_dir": kb2,
            "kb_enabled": True,
            "expect_sec_uid": SEC,
            "expect_nickname": "测试号",
        })
        r2 = engine.sync(os.path.join(tmp, "out2"), project_dir=proj2, incremental=True, skip_if_unchanged=False)
        assert r2["ok"], f"fallback full sync failed: {r2}"
        args2 = json.load(open(os.path.join(proj2, "last_args.json"), encoding="utf-8"))
        assert "--incremental" not in args2, f"unexpected --incremental without baseline: {args2}"
        assert r2["state"]["collect"]["collect_mode"] == "full"

        # 3) Web UI 暴露快速增量按钮与 /api/sync incremental 字段
        srv, port, tok, _ctrl = web_ui.create_server()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            html = urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=5).read().decode("utf-8")
            assert 'id="btn-inc-sync"' in html and "快速增量" in html, "btn-inc-sync missing from index.html"
            assert 'id="report-mask"' in html and 'id="report-rows"' in html, "report modal missing from index.html"
            app_js = open(os.path.join(ROOT, "src", "ui", "app.js"), encoding="utf-8").read()
            assert "JSON.stringify(r)" not in app_js, "report modal must not dump raw JSON"
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/sync",
                data=json.dumps({"dest": "", "incremental": True}).encode("utf-8"),
                headers={"X-Auth-Token": tok, "Content-Type": "application/json"},
                method="POST",
            )
            resp = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))
            assert resp.get("ok") is False, "empty dest should fail cleanly"
        finally:
            srv.shutdown()
            srv.server_close()

        # 4) MCP dy_sync schema 包含 incremental 布尔参数
        dy_sync = next((x for x in mcp_server.TOOLS if x["name"] == "dy_sync"), None)
        assert dy_sync is not None
        props = dy_sync["inputSchema"]["properties"]
        assert "incremental" in props and props["incremental"].get("type") == "boolean"

        print("PASS verify_incremental (all checks ok)")
    finally:
        if old_cfg_env is None:
            os.environ.pop("DYSYNC_CONFIG", None)
        else:
            os.environ["DYSYNC_CONFIG"] = old_cfg_env
        if old_prefs_env is None:
            os.environ.pop("DYSYNC_PREFS", None)
        else:
            os.environ["DYSYNC_PREFS"] = old_prefs_env
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""清单交付 / 入库报告 / 子类目规则的离线单测。

全部使用合成数据与 tempfile 临时目录，不读真实抖音收藏、知识库或配置。
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import kbreport  # noqa: E402
import manifest  # noqa: E402
import subcat  # noqa: E402


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def row(**kw):
    base = {
        "标题/文案": "示例标题", "类型": "视频", "作者": "作者甲",
        "发布时间": "2026-11-09 10:00:00", "点赞数": 100, "作品ID": "2001",
        "作品链接": "https://www.douyin.com/video/2001", "收藏夹": "AI",
        "AI相关": "是", "AI类别": "AI效率办公", "核心内容归纳": "一句话归纳",
        "内容介绍": "这是一段介绍。", "概念": "",
    }
    base.update(kw)
    return base


class ManifestRuleTests(unittest.TestCase):
    def test_transcript_state(self):
        self.assertEqual(manifest.transcript_state(None), "missing")
        self.assertEqual(manifest.transcript_state(""), "missing")
        self.assertEqual(manifest.transcript_state("   "), "missing")
        self.assertEqual(manifest.transcript_state("[下载失败]"), "missing")
        self.assertEqual(manifest.transcript_state("[无有效语音]"), "no_speech")
        self.assertEqual(manifest.transcript_state("太短"), "no_speech")
        self.assertEqual(manifest.transcript_state("只有标点，没有字！"), "no_speech")
        self.assertEqual(manifest.transcript_state("这是一段足够长的有效转写文本内容示例"),
                         "valid")

    def test_gap_reasons(self):
        self.assertEqual(manifest.gap_reasons({"AI相关": "待定"}, "视频", ["c"]),
                         ["AI 判定未完成"])
        self.assertEqual(manifest.gap_reasons({"AI相关": ""}, "视频", ["c"]),
                         ["AI 判定未完成"])
        self.assertEqual(manifest.gap_reasons({"AI相关": "否"}, "视频", []), [])

        r = {"AI相关": "是", "内容介绍": "", "核心内容归纳": ""}
        self.assertEqual(manifest.gap_reasons(r, "视频", [], ""),
                         ["语音转写", "百字介绍", "概念标引"])
        self.assertEqual(manifest.gap_reasons(r, "图集", [], ""),
                         ["内容归纳", "概念标引"])
        r2 = {"AI相关": "是", "内容介绍": "", "核心内容归纳": "已有归纳"}
        self.assertEqual(manifest.gap_reasons(r2, "图集", ["概念甲"], ""), [])
        self.assertEqual(manifest.gap_reasons(r2, "视频", ["概念甲"], "[无有效语音]"), [])
        r3 = {"AI相关": "是", "内容介绍": "有介绍", "核心内容归纳": ""}
        self.assertEqual(manifest.gap_reasons(r3, "视频", ["概念甲"], "[无有效语音]"), [])
        self.assertEqual(manifest.gap_reasons(r3, "视频", ["概念甲"],
                                              "这是一段足够长的有效转写文本内容示例"), [])
        self.assertEqual(manifest.gap_reasons(r3, "视频", [], "短"), ["概念标引"])

    def test_clean_name_and_dates(self):
        self.assertEqual(manifest.clean_name('a/b:c*?"<>|d'), "a_b_c______d")
        self.assertEqual(manifest.clean_name("  多   空白  "), "多 空白")
        self.assertEqual(manifest.clean_name("CON"), "_CON")
        self.assertEqual(manifest.clean_name("lpt9.txt"), "_lpt9.txt")
        self.assertEqual(manifest.clean_name(""), "未命名")
        self.assertEqual(manifest.clean_name("   "), "未命名")
        self.assertEqual(manifest.clean_name("ＡＢＣ"), "ABC")
        self.assertEqual(manifest.clean_name("x" * 100, limit=48), "x" * 48)
        self.assertEqual(manifest.clean_name("a\u200b\u0001b"), "ab")

        self.assertEqual(manifest.parse_date("2026-11-09 10:00:00"), "2026-11-09")
        self.assertEqual(manifest.parse_date("2026-11-09"), "2026-11-09")
        self.assertEqual(manifest.parse_date("2026/11/09"), "")
        self.assertEqual(manifest.parse_date(None), "")

    def test_in_range(self):
        r = {"发布时间": "2026-11-09 10:00:00"}
        self.assertTrue(manifest.in_range(r))
        self.assertTrue(manifest.in_range(r, "2026-11-09", "2026-11-09"))
        self.assertFalse(manifest.in_range(r, "2026-11-10", ""))
        self.assertFalse(manifest.in_range(r, "", "2026-11-08"))
        self.assertFalse(manifest.in_range({"发布时间": ""}, "2026-01-01", ""))
        self.assertTrue(manifest.in_range({"发布时间": ""}))

    def test_group_folder_frontmatter_and_unique_path(self):
        self.assertEqual(manifest._group_of({"AI相关": "是"}), "ai")
        self.assertEqual(manifest._group_of({"AI相关": "否"}), "other")
        self.assertEqual(manifest._group_of({"AI相关": "待定"}), "pending")
        self.assertEqual(manifest._group_of({}), "pending")

        ai_row = {"AI相关": "是", "AI类别": "AI效率办公"}
        self.assertEqual(manifest._folder_of(ai_row, "提示词与模板"),
                         os.path.join("01_AI笔记", "AI效率办公", "提示词与模板"))
        self.assertEqual(manifest._folder_of({"AI相关": "是", "AI类别": "未知类"}, ""),
                         os.path.join("01_AI笔记", "其他AI相关"))
        self.assertEqual(manifest._folder_of({"AI相关": "待定"}, "x"), "03_待判定")
        self.assertEqual(manifest._folder_of({"AI相关": "否"}, "美食"),
                         os.path.join("02_其他收藏", "美食"))
        self.assertEqual(manifest._folder_of({"AI相关": "否"}, ""), "02_其他收藏")

        fm = manifest._frontmatter(
            row(**{"标题/文案": '带"引号"\n和换行', "点赞数": "10"}), ["概念甲", "概念乙"],
            sub="提示词与模板", sub_hint="提示词、模板")
        self.assertIn('标题: "带\\"引号\\" 和换行"', fm)
        self.assertIn('子类别: "提示词与模板"', fm)
        self.assertIn('子类别依据: "提示词、模板"', fm)
        self.assertIn('概念: ["概念甲", "概念乙"]', fm)
        self.assertIn(f'发布日期: "{manifest.parse_date("2026-11-09 10:00:00")}"', fm)

        used = set()
        first = manifest._unique_path(os.path.join("d", "A.md"), used)
        second = manifest._unique_path(os.path.join("d", "a.md"), used)
        third = manifest._unique_path(os.path.join("d", "a.md"), used)
        self.assertEqual(first, os.path.join("d", "A.md"))
        self.assertTrue(second.endswith("a~2.md"))
        self.assertTrue(third.endswith("a~3.md"))

    def test_build_writes_batch_and_read_report_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "transcripts")
            os.makedirs(tdir)
            with open(os.path.join(tdir, "2001.txt"), "w", encoding="utf-8") as f:
                f.write("这是一段足够长的有效转写文本内容示例，用来验证转写就绪判定。")
            rows = [
                row(**{"作品ID": "2001", "标题/文案": "Claude Skills 怎么用",
                       "类型": "视频", "AI相关": "是", "AI类别": "AI效率办公"}),
                row(**{"作品ID": "2002", "标题/文案": "AI 图集：提示词模板",
                       "类型": "图集", "AI相关": "是", "AI类别": "AI绘画与图像",
                       "内容介绍": "", "核心内容归纳": ""}),
                row(**{"作品ID": "2003", "标题/文案": "美食探店火锅", "类型": "视频",
                       "AI相关": "否", "AI类别": "", "内容介绍": "", "核心内容归纳": "",
                       "发布时间": "2026-11-05 09:00:00"}),
                row(**{"作品ID": "2004", "标题/文案": "待判定的一条", "类型": "视频",
                       "AI相关": "待定", "AI类别": "", "发布时间": "2026-10-01 08:00:00"}),
                row(**{"作品ID": "2005", "标题/文案": "范围外的一条", "类型": "视频",
                       "AI相关": "是", "发布时间": "2026-01-01 00:00:00"}),
                row(**{"作品ID": "2006", "标题/文案": "Claude Skills 怎么用", "类型": "视频",
                       "AI相关": "是", "AI类别": "AI效率办公",
                       "发布时间": "2026-11-09 10:00:00"}),
            ]
            concepts = {"2001": ["提示词工程", "Skill"]}
            plan, items, gaps = [], [], []
            batch = os.path.join(td, "batch")
            res = manifest.build(
                rows, batch, frm="2026-10-01", to="2026-11-30",
                transcripts_dir=tdir, concepts_map=concepts,
                on_plan=plan.append, on_item=items.append, on_gap=gaps.append)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["total"], 5)
            self.assertEqual(res["stats"]["video"]["total"], 4)
            self.assertEqual(res["stats"]["video"]["ok"], 2)
            self.assertEqual(res["stats"]["video"]["gap"], 2)
            self.assertEqual(res["stats"]["album"]["total"], 1)
            self.assertEqual(res["stats"]["album"]["gap"], 1)
            self.assertEqual(res["stats"]["ai"]["total"], 3)
            self.assertEqual(res["stats"]["ai"]["ok"], 1)
            self.assertEqual(res["stats"]["ai"]["gap"], 2)
            self.assertEqual(plan, [5])
            self.assertEqual(len(items), 5)
            self.assertEqual(len(gaps), 3)
            self.assertEqual({g["作品ID"] for g in gaps}, {"2002", "2004", "2006"})
            self.assertEqual(res["files"], 5)

            note1 = os.path.join(batch, "01_AI笔记", "AI效率办公", "Skill 与 Agent 用法",
                                 "003_2026-11-09_视频_作者甲_Claude Skills 怎么用.md")
            self.assertTrue(os.path.isfile(note1), note1)
            text = read_text(note1)
            self.assertIn('子类别: "Skill 与 Agent 用法"', text)
            self.assertIn("## 语音转写（节选）", text)
            self.assertIn("## 概念", text)
            self.assertIn("## 内容介绍", text)
            self.assertIn('概念: ["提示词工程", "Skill"]', text)
            self.assertTrue(os.path.isdir(os.path.join(batch, "03_待判定")))
            other_dir = os.path.join(batch, "02_其他收藏", "美食")
            self.assertTrue(os.path.isdir(other_dir), other_dir)
            self.assertTrue(os.path.isfile(os.path.join(batch, manifest.REPORT_NAME)))

            rep = manifest.read_report(batch)
            self.assertEqual(rep["title"], "导出报告")
            self.assertEqual(rep["meta"]["本批条目"], "5")
            self.assertIn("2026-10-01 ~ 2026-11-30", rep["meta"]["发布时间范围"])
            self.assertEqual(rep["counts"]["视频"], {"total": 4, "ok": 2, "gap": 2})
            self.assertEqual(rep["counts"]["图集"], {"total": 1, "ok": 0, "gap": 1})
            self.assertEqual(rep["counts"]["其中 · AI 笔记"], {"total": 3, "ok": 1, "gap": 2})
            self.assertEqual(len(rep["items"]), 5)
            by_id = {it["作品ID"]: it for it in rep["items"]}
            self.assertEqual(by_id["2001"]["AI相关"], "是")
            self.assertEqual(by_id["2001"]["AI类别"], "AI效率办公")
            self.assertEqual(by_id["2003"]["AI相关"], "否")
            self.assertEqual(by_id["2004"]["AI相关"], "待定")
            self.assertEqual(len(rep["gaps"]), 3)
            gap_ids = {g["作品ID"] for g in rep["gaps"]}
            self.assertEqual(gap_ids, {"2002", "2004", "2006"})
            self.assertEqual(rep["subs"].get("美食"), 1)

    def test_build_refuses_foreign_non_empty_dir_and_allows_process_files(self):
        with tempfile.TemporaryDirectory() as td:
            batch = os.path.join(td, "batch")
            os.makedirs(batch)
            with open(os.path.join(batch, "user.txt"), "w", encoding="utf-8") as f:
                f.write("user data")
            res = manifest.build([row()], batch)
            self.assertFalse(res["ok"])
            self.assertIn("拒绝覆盖", res["error"])
            self.assertEqual(read_text(os.path.join(batch, "user.txt")), "user data")

            batch2 = os.path.join(td, "batch2")
            os.makedirs(os.path.join(batch2, "_日志"))
            with open(os.path.join(batch2, "_整理状态.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            res2 = manifest.build([row()], batch2)
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["total"], 1)

    def test_read_report_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(OSError):
                manifest.read_report(td)

    def test_matches_filters_and_filtered_build(self):
        rows = [
            row(**{"作品ID": "3001", "标题/文案": "宇宙探索与 AI 工具",
                   "AI相关": "是", "AI类别": "AI效率办公",
                   "发布时间": "2026-11-10 12:00:00", "内容介绍": "聊到太阳系"}),
            row(**{"作品ID": "3002", "标题/文案": "普通编程教程",
                   "AI相关": "是", "AI类别": "AI编程与开发",
                   "发布时间": "2026-11-12 12:00:00", "内容介绍": "讲解 Python"}),
            row(**{"作品ID": "3003", "标题/文案": "星空宇宙摄影",
                   "AI相关": "否", "AI类别": "",
                   "发布时间": "2026-11-15 12:00:00", "内容介绍": ""}),
            row(**{"作品ID": "3004", "标题/文案": "更早的宇宙视频",
                   "AI相关": "是", "AI类别": "AI效率办公",
                   "发布时间": "2026-09-01 12:00:00", "内容介绍": "宇宙"}),
        ]
        concepts = {"3002": ["宇宙架构"]}
        # 单侧起始日期 + 多选类别 + 关键词 AND 匹配（含转写/概念）
        self.assertTrue(manifest.matches_filters(
            rows[0], frm="2026-11-01", to="", categories=["ai:AI效率办公"], keyword="宇宙 太阳系"))
        self.assertFalse(manifest.matches_filters(
            rows[0], frm="2026-11-01", to="", categories=["ai:AI效率办公"], keyword="宇宙 火星"))
        self.assertTrue(manifest.matches_filters(
            rows[1], frm="2026-11-01", to="", categories=["ai:AI编程与开发"],
            keyword="宇宙", concepts=concepts["3002"]))
        self.assertFalse(manifest.matches_filters(
            rows[3], frm="2026-11-01", to="", categories=["ai:AI效率办公"], keyword="宇宙"))

        with tempfile.TemporaryDirectory() as td:
            batch = os.path.join(td, "batch")
            res = manifest.build(
                rows, batch, frm="2026-11-01", to="",
                concepts_map=concepts,
                categories=["ai:AI效率办公", "ai:AI编程与开发"],
                keyword="宇宙",
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["total"], 2)
            rep_md = read_text(os.path.join(batch, manifest.REPORT_NAME))
            self.assertIn("**筛选条件**：", rep_md)
            self.assertIn("类别：AI效率办公、AI编程与开发", rep_md)
            self.assertIn("关键词：宇宙", rep_md)
            self.assertIn("2026-11-01 ~ 最新", rep_md)


class KbReportTests(unittest.TestCase):
    def test_ids_and_pairs(self):
        self.assertEqual(kbreport.ids_of([
            {"作品ID": "1"}, {"aweme_id": 2}, {"id": "3"}, {"作品ID": ""}, {},
        ]), {"1", "2", "3"})
        self.assertEqual(kbreport.ids_of(None), set())
        pairs = kbreport.count_pairs({
            "a": ["甲", "乙", "甲"], "b": ["乙", "丙"], "c": [],
            "d": [" ", "甲"],
        })
        self.assertEqual(pairs, 2)

    def test_snapshot_and_stats(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "output"))
            os.makedirs(os.path.join(td, "work", "transcripts"))
            with open(os.path.join(td, "output", "favorites_raw.json"), "w", encoding="utf-8") as f:
                json.dump([{"aweme_id": "1"}, {"aweme_id": "2"}], f)
            with open(os.path.join(td, "work", "rows_merged.json"), "w", encoding="utf-8") as f:
                json.dump([row(**{"作品ID": "10"})], f)
            snap = kbreport.snapshot(td)
            self.assertEqual(snap["raw_ids"], {"1", "2"})
            self.assertEqual(snap["old_ids"], {"10"})
            self.assertEqual(len(snap["prev_rows"]), 1)
            with open(os.path.join(td, "work", "prev_rows_merged.json"), "w", encoding="utf-8") as f:
                json.dump([{"作品ID": "9"}, {"作品ID": "8"}], f)
            snap2 = kbreport.snapshot(td)
            self.assertEqual(snap2["old_ids"], {"9", "8"})

            kb = os.path.join(td, "kb")
            os.makedirs(os.path.join(kb, "01_AI笔记", "AI效率办公"))
            os.makedirs(os.path.join(kb, "05_概念"))
            for rel in ("01_AI笔记/AI效率办公/a.md", "01_AI笔记/b.md", "05_概念/概念甲.md"):
                with open(os.path.join(kb, rel), "w", encoding="utf-8") as f:
                    f.write("# x")
            with open(os.path.join(td, "work", "concepts_merged.json"), "w", encoding="utf-8") as f:
                json.dump({"10": ["甲", "乙"]}, f, ensure_ascii=False)
            with open(os.path.join(td, "work", "top20.json"), "w", encoding="utf-8") as f:
                json.dump([1, 2, 3], f)
            stats = kbreport.snapshot_stats(td, kb)
            self.assertEqual(stats, {"total": 1, "ai": 1, "notes": 2, "concepts": 1,
                                     "pairs": 1, "top20": 3})
            self.assertEqual(kbreport.snapshot_stats(td, "", rows=[], concepts_map={}),
                             {"total": 0, "ai": 0, "notes": 0, "concepts": 0,
                              "pairs": 0, "top20": 3})
        self.assertEqual(kbreport._format_cleanup_detail(
            {"merged_ai": 2, "transcripts": 1, "intros_100": 0}), "AI判定 2、转写稿 1")
        self.assertEqual(kbreport._format_cleanup_detail(None), "")

    def test_build_reports_identity_new_and_gaps(self):
        with tempfile.TemporaryDirectory() as td:
            project = os.path.join(td, "proj")
            kb = os.path.join(td, "kb")
            os.makedirs(os.path.join(project, "work", "transcripts"))
            os.makedirs(os.path.join(kb, "01_AI笔记"))
            os.makedirs(os.path.join(kb, "05_概念"))
            with open(os.path.join(kb, "01_AI笔记", "a.md"), "w", encoding="utf-8") as f:
                f.write("# a")
            with open(os.path.join(kb, "05_概念", "甲.md"), "w", encoding="utf-8") as f:
                f.write("# 甲")
            with open(os.path.join(project, "work", "top20.json"), "w", encoding="utf-8") as f:
                json.dump([{"id": 1}], f)
            with open(os.path.join(project, "work", "transcripts", "2001.txt"), "w",
                      encoding="utf-8") as f:
                f.write("转写稿")

            rows = [
                row(**{"作品ID": "2001", "AI相关": "是", "AI类别": "AI效率办公",
                       "内容介绍": "有介绍", "类型": "视频"}),
                row(**{"作品ID": "2002", "AI相关": "是", "AI类别": "AI绘画与图像",
                       "内容介绍": "", "类型": "图集"}),
                row(**{"作品ID": "2003", "AI相关": "否", "AI类别": ""}),
                row(**{"作品ID": "2004", "AI相关": "待定", "AI类别": ""}),
            ]
            concepts = {"2001": ["甲"], "2002": []}
            collect = {"account": {"nickname": "测试账号", "matched": True},
                       "total": 4, "collect_mode": "incremental",
                       "scope": {"from": "2026-10-01", "to": "2026-11-30"}}
            ids = {"new": ["2001", "2002", "2003", "2004", "2999"],
                   "removed": ["1901", "1902"], "old": ["1000"]}
            cleanup = {"merged_ai": 2, "transcripts": 1, "intros_100": 0}
            rep = kbreport.build(project, kb, {}, collect, ids, rows,
                                 prev_rows=[], concepts_map=concepts,
                                 audit_rc=0, audit_lines=["全部检查通过"],
                                 cleanup=cleanup, intro_audit_rc=0)
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["mode"], "sync")
            rows_by_label = {r["环节"]: r for r in rep["rows"]}
            self.assertEqual(rows_by_label["身份校验"]["状态"], "ok")
            self.assertIn("快速增量，遇已存早停", rows_by_label["身份校验"]["结果"])
            new_row = rows_by_label["新增收藏"]
            self.assertEqual(new_row["状态"], "warn")
            self.assertIn("5 条", new_row["结果"])
            self.assertIn("2 条 AI 相关（AI效率办公 1、AI绘画与图像 1）", new_row["结果"])
            self.assertIn("1 条非 AI", new_row["结果"])
            self.assertIn("1 条待判定", new_row["结果"])
            self.assertIn("1 条未进 rows_merged", new_row["结果"])
            self.assertIn("已真实清洗 3 项", rows_by_label["取消收藏"]["结果"])
            self.assertIn("2 条", rows_by_label["取消收藏"]["结果"])
            self.assertIn("1/1 就绪", rows_by_label["视频转写"]["结果"])
            # 2001 有介绍、2002 无介绍 → 1/2
            self.assertIn("1/2 完成", rows_by_label["百字介绍"]["结果"])
            self.assertEqual(rows_by_label["百字介绍"]["状态"], "warn")
            self.assertIn("1/2 完成", rows_by_label["概念标引"]["结果"])
            self.assertIn("新增 1 个概念「甲」", rows_by_label["概念标引"]["结果"])
            self.assertEqual(rows_by_label["重建交付物"]["状态"], "ok")
            self.assertIn("Excel（4 / AI 2 / TOP20 1）", rows_by_label["重建交付物"]["结果"])
            self.assertIn("Obsidian（1 笔记 + 1 概念 + 0 共现）",
                          rows_by_label["重建交付物"]["结果"])
            self.assertEqual(rows_by_label["audit 体检"]["状态"], "ok")
            self.assertIn("全部检查通过", rows_by_label["audit 体检"]["结果"])
            m = rep["metrics"]
            self.assertEqual((m["total"], m["ai"], m["pending"], m["new"]), (4, 2, 1, 5))
            self.assertEqual((m["new_ai"], m["new_other"], m["new_pending"]), (2, 1, 1))
            self.assertEqual((m["removed"], m["transcripts_ok"], m["transcripts_need"]), (2, 1, 1))
            self.assertEqual((m["intros_ok"], m["concepts_ok"], m["top20"]), (1, 1, 1))
            self.assertEqual(m["cleanup"], cleanup)

    def test_build_retry_and_failure_states(self):
        with tempfile.TemporaryDirectory() as td:
            collect = {"account": {"nickname": "测试账号", "matched": False},
                       "total": 2}
            ids = {"new": ["1"], "removed": [], "old": []}
            rows = [row(**{"作品ID": "1", "AI相关": "是", "内容介绍": "", "类型": "视频"})]
            rep = kbreport.build(td, "", {}, collect, ids, rows, [], {},
                                 audit_rc=1, audit_lines=["发现 3 个问题", "其它"],
                                 kb_enabled=False, mode="retry", intro_audit_rc=2)
            by = {r["环节"]: r for r in rep["rows"]}
            self.assertEqual(by["身份校验"]["状态"], "warn")
            self.assertIn("未复核", by["身份校验"]["结果"])
            self.assertIn("续跑，不重新采集", by["身份校验"]["结果"])
            self.assertEqual(by["取消收藏"]["状态"], "skip")
            self.assertIn("未执行清洗", by["取消收藏"]["结果"])
            self.assertEqual(by["视频转写"]["状态"], "warn")
            self.assertIn("0/1 就绪，缺 1 条", by["视频转写"]["结果"])
            self.assertEqual(by["重建交付物"]["状态"], "skip")
            self.assertIn("Obsidian 未启用", by["重建交付物"]["结果"])
            self.assertEqual(by["audit 体检"]["状态"], "warn")
            self.assertIn("介绍质量门未通过（exit 2）", by["audit 体检"]["结果"])
            self.assertIn("知识库未启用", by["audit 体检"]["结果"])

            collect2 = {"account": {"nickname": "测试账号", "matched": True}, "total": 2}
            rep2 = kbreport.build(td, "", {}, collect2, {"new": [], "removed": [], "old": []},
                                  [], [], [], audit_rc=0, kb_enabled=False)
            by2 = {r["环节"]: r for r in rep2["rows"]}
            self.assertEqual(by2["身份校验"]["状态"], "ok")
            self.assertIn("sec_uid 匹配", by2["身份校验"]["结果"])
            self.assertEqual(by2["新增收藏"]["结果"], "0 条（本轮无新增）")
            self.assertEqual(by2["视频转写"]["状态"], "skip")
            self.assertEqual(by2["百字介绍"]["结果"], "0 条需要介绍")
            self.assertEqual(by2["概念标引"]["结果"], "0 条需要标引")
            self.assertEqual(by2["audit 体检"]["结果"], "未启用（跳过知识库体检）")

            rep3 = kbreport.build(td, "", {}, collect2, {"new": [], "removed": [], "old": []},
                                  [], [], [], audit_rc=0,
                                  audit_lines=["检查完成", "发现 2 个问题"], kb_enabled=True)
            by3 = {r["环节"]: r for r in rep3["rows"]}
            self.assertEqual(by3["重建交付物"]["状态"], "warn")
            self.assertEqual(by3["audit 体检"]["结果"], "发现 2 个问题")

            rep4 = kbreport.build(td, "", {}, collect2, {"new": [], "removed": [], "old": []},
                                  [], [], [], audit_rc=1, audit_lines=["发现问题 A"],
                                  kb_enabled=True)
            self.assertIn("未通过（exit 1）：发现问题 A",
                          {r["环节"]: r for r in rep4["rows"]}["audit 体检"]["结果"])

    def test_render_write_load_and_audit_parse(self):
        report = {
            "version": "9.9.9", "generated_at": "2026-11-09 10:00:00",
            "scope": {"from": "2026-10-01", "to": "2026-11-30"},
            "account": {"nickname": "测试账号"},
            "rows": [
                {"环节": "身份校验", "结果": "通过 | 含竖线", "状态": "ok"},
                {"环节": "体检", "结果": "需\n处理", "状态": "warn"},
                {"环节": "取消收藏", "结果": "无", "状态": "skip"},
            ],
        }
        md = kbreport.render_md(report)
        self.assertIn("# 入库报告", md)
        self.assertIn("- 发布时间范围：2026-10-01 ~ 2026-11-30", md)
        self.assertIn("- 客户端：V9.9.9", md)
        self.assertIn("| 身份校验 | ✅ 通过 \\| 含竖线 |", md)
        self.assertIn("| 体检 | ⚠️ 需 处理 |", md)
        self.assertIn("| 取消收藏 | ➖ 无 |", md)
        sec = kbreport.render_section(report)
        self.assertTrue(sec.startswith("## 入库结果"))
        self.assertIn("- ✅ **身份校验**：通过 | 含竖线", sec)
        self.assertIn("- ⚠️ **体检**", sec)
        self.assertIn("- ➖ **取消收藏**：无", sec)

        with tempfile.TemporaryDirectory() as td:
            md_path = kbreport.write(td, report)
            self.assertTrue(md_path.endswith("_入库报告.md"))
            self.assertTrue(os.path.isfile(os.path.join(td, "_入库报告.json")))
            loaded = kbreport.load(td)
            self.assertEqual(loaded["account"]["nickname"], "测试账号")
            self.assertEqual(kbreport.load(os.path.join(td, "missing")), {})
            # 追加模式写进已有文件（换一个临时目录，避免重复写已设为隐藏的报告 json）
            td2 = os.path.join(td, "append")
            os.makedirs(td2)
            target = os.path.join(td, "_导出报告.md")
            with open(target, "w", encoding="utf-8") as f:
                f.write("# 导出报告\n")
            out = kbreport.write(td2, report, append_to=target)
            self.assertEqual(out, target)
            appended = read_text(target)
            self.assertIn("# 导出报告", appended)
            self.assertIn("## 入库结果", appended)
            self.assertTrue(os.path.isfile(os.path.join(td2, "_入库报告.json")))

        self.assertEqual(kbreport.parse_audit_fail(["检查完成", "发现 3 个问题"]), 3)
        self.assertIsNone(kbreport.parse_audit_fail(["全部检查通过"]))
        self.assertIsNone(kbreport.parse_audit_fail(None))


class SubcatTests(unittest.TestCase):
    def test_upstream_label_is_respected(self):
        res = subcat.classify({"子类别": "上游给的类", "标题/文案": "怎么用"})
        self.assertEqual(res, {"子类别": "上游给的类", "依据": "上游标注", "置信度": "高"})

    def test_ai_rules_order(self):
        cases = [
            ("Claude Skills 怎么用", "Skill 与 Agent 用法"),
            ("MCP 智能体插件合集", "Skill 类"),
            ("GitHub 开源资源合集", "开源项目与免费资源"),
            ("提示词模板三连", "提示词与模板"),
            ("手把手保姆级教程", "教程与实操"),
            ("横向测评对比推荐", "工具测评与选型"),
            ("OpenAI 发布会最新消息", "行业资讯与观点"),
            ("底层原理科普", "原理与科普"),
            ("副业变现赚钱", "变现与商业"),
            ("今天天气不错", "其他AI相关"),
        ]
        for title, expected in cases:
            res = subcat.classify({"AI相关": "是", "标题/文案": title})
            self.assertEqual(res["子类别"], expected, title)
            self.assertIn(res["置信度"], ("高", "中", "低"))
            self.assertTrue(res["依据"])

        fallback = subcat.classify({"AI相关": "是", "标题/文案": "今天天气不错"})
        self.assertEqual(fallback["置信度"], "低")
        self.assertIn("兜底", fallback["依据"])
        strong = subcat.classify({"AI相关": "是", "标题/文案": "提示词模板"})
        self.assertEqual(strong["置信度"], "高")
        mid = subcat.classify({"AI相关": "是", "标题/文案": "手把手"})
        self.assertEqual(mid["置信度"], "中")

    def test_non_ai_rules_and_transcript_input(self):
        cases = [
            ("美食探店火锅", "美食"),
            ("旅行攻略自驾", "旅行与城市"),
            ("健身增肌训练", "健身运动"),
            ("手机开箱测评", "数码与工具"),
            ("科普冷知识", "知识科普"),
            ("嗯嗯好的", "其他"),
        ]
        for title, expected in cases:
            res = subcat.classify({"AI相关": "否", "标题/文案": title})
            self.assertEqual(res["子类别"], expected, title)

        # 转写文本参与判定（标题本身没有关键词）
        res = subcat.classify({"AI相关": "是", "标题/文案": "无名"},
                              "这期讲开源项目与免费资源的使用经验")
        self.assertEqual(res["子类别"], "开源项目与免费资源")
        # 转写只取前 800 字
        res2 = subcat.classify({"AI相关": "是", "标题/文案": "无名"},
                               "甲" * 801 + "提示词")
        self.assertEqual(res2["子类别"], "其他AI相关")

    def test_hits_and_result_helpers(self):
        hits = subcat._hits(subcat.PROMPT_RX, "提示词提示词模板prompt", limit=2)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0], "提示词")
        r = subcat._result("类", [])
        self.assertEqual(r["依据"], "未命中具体规则，落到兜底")
        self.assertEqual(r["置信度"], "低")
        r2 = subcat._result("类", ["a", "b"])
        self.assertEqual((r2["依据"], r2["置信度"]), ("a、b", "高"))
        self.assertEqual(len(subcat.AI_SUBS), 10)
        self.assertEqual(subcat.NON_AI_SUBS[-1], "其他")


if __name__ == "__main__":
    unittest.main()

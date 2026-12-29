<div align="center">

# 抖音收藏整理

**把抖音收藏整理成可检索的知识库与一批可带走的交付文件**

采集 · 账号硬校验 · 增量对比 · 两级分类 · Excel/CSV · Obsidian · 体检 · 入库报告

![Version](https://img.shields.io/badge/version-V0.2.8-19c8b9.svg)
![Platform](https://img.shields.io/badge/platform-Windows-brightgreen.svg)
![Python](https://img.shields.io/badge/Python-3.12-3776ab.svg)
![GUI](https://img.shields.io/badge/GUI-WebView2%20%2B%20Tkinter-19c8b9.svg)

[下载安装](#下载安装) · [操作说明](#操作说明) · [工程说明](docs/工程说明.md) · [问题反馈](https://github.com/shaoboqian-arch/douyin-ai-knowledge-client/issues)

</div>

---

## 项目简介

抖音收藏整理是一款 Windows 桌面客户端。选好交付目录和发布时间范围，点一次按钮，即可完成
「采集收藏 → 对比新增 → 重建 Excel/CSV → 重建 Obsidian 知识库 → 体检 → 写出交付批次」。

界面常驻只有两块：「导出设置」（交付目录 + 作品发布日期）和状态行；顶栏放「⚠️ 全仓同步」与「刷新数据」，
日期右侧是只写本地批次的「导出文件夹」。每轮新建带时间戳的批次目录，**绝不覆盖已有文件**。

它不是一个独立的采集器：采集与重建调用你本机已有的抖音项目（TikTokDownloader 二次开发版）
及其 `.venv`，客户端只负责编排、门禁与交付。**Cookie 不复制、不上传**，仍留在原项目里。

## V0.2.8 本版变更

修复设置页展开「高级 · MCP 接入」时的垂直截断问题：

- **滚动容器约束**：`.shell` 收敛为 `height: 100vh; overflow: hidden;`，`.view` 增加 `flex: 0 1 auto; min-height: 0; overflow-y: auto;` 与 `.view[hidden] { display: none; }`，主视图仍自适应收缩，设置页超长平滑滚动不裁切
- **展开体验与回归门禁**：`syncHeight()` 软上限 `760 → 860`，展开 MCP 时自动滚动至设置页底部确保代码框与按钮立即可见，`verify_web_ui.py` 新增滚动容器 CSS 回归断言

## V0.2.7 本版变更

同步最新设计语言规范（《用量统计面板 · 设计语言拆解》`v3.3 · build.7` / 《高维 UI 设计体系》`v2.7.3`）：

- **任务流辅助状态色**：`design-tokens.css` 增补 `--task-pending` / `--task-done: #57d98f` / `--task-fail`，`.phase-pill.is-done` 切至新版完成绿
- **键盘焦点收敛与清理**：统一 `:focus-visible` 轮廓（鼠标点击不留焦点环），并新增 `hideSurface()` 在关闭弹窗、日历、入库报告、待加工清单、主页日更弹窗及切页时清理残留焦点
- **圆角尺度对齐**：`.brand-icon` `7px → 8px`（字色统一 `var(--text-1)`）、`.gap-item` `9px → 10px`、`.report-kpi` `11px → 10px`

## V0.2.6 本版变更

整合收藏增量加速、界面精简重构与主页日更预检提速：

- **收藏「快速增量」遇已存早停（`#16-1` + `#16-2`）**：日常增量同步透传 `--incremental`（遇已存连续 2 页即早停并合并本地旧库，无新增跳过收藏夹全量重拉，耗时从十几分钟压至 **5~10 秒**）；无基线自动回退全仓；MCP `dy_sync` 新增可选布尔参数 `incremental`
- **重做液态玻璃「入库报告」弹窗**：修复原版误把中文键对象输出为原始 JSON 的问题，升级为模式徽标 + 4 格 KPI 指标卡 + 状态圆点结构化环节列表 + 一键复制 Markdown 表格
- **顶栏三段净化与全页炭灰玻璃统一**：顶栏仅保留左品牌、中两大功能页切换、右 `设置 | 最小化 / 关闭`；业务操作按钮归位各功能页 `.page-toolbar`，取消「快速增量」突兀浅白主按钮，统一深炭灰玻璃 + 6px 绿色微光指示点
- **主页日更预检提速与防误报**：`_FAST_PROBE_SCRIPT` 下沉 `earliest_ts` 时间过滤消灭置顶/旧作品误报空跑；并发从 `Semaphore(3)` 提至 `Semaphore(6)`、单目标超时 10s；支持 `HP_PROBE_PROGRESS` 实时进度与 `cancel` 秒级取消；`in_place` 模式移除双遍冗余全盘 `os.walk`；合并秒跳过目标写盘并修复巡检中途 `last_summary` 残留旧值；支持可选收尾钩子 `post_sync_hook`

> 更早版本变更（V0.1.4–V0.2.5）已收拢至 [CHANGELOG.md](CHANGELOG.md)。

## 主要功能

### 🚀 三个动作，职责分明

- **⚠️ 全仓同步**（顶栏薄荷主色）：必做的一次全收藏扫描 → 对比 → 重建 → 导出；每条收藏约 1 秒，采集按页显示进度
- **刷新数据**（顶栏全仓同步右侧）：只读重读本机项目与知识库最新结果，刷新顶部计数、范围内条数与待加工清单，**不联网采集、不生成文件夹**
- **导出文件夹**（日期右侧，浏览下方）：按所选作品发布日期用项目已有数据写出新批次文件夹，不联网、不重新采集；还没有整理结果时按钮禁用，悬停会说明先做一次全仓同步
- 日期下方实时显示「范围内 N 条」；范围 0 条时全仓同步会二次确认，导出文件夹直接提示
- 出现待加工时，列表右侧有「补加工」：可复制待办清单或 AI 补齐指令、打开 work 目录，补齐后点「刷新数据」核对状态，或点「导出文件夹」写出新批次

### 🛡️ 硬门禁

- **账号**：采集日志里的 `sec_uid` 必须等于你「采用」的账号，不符或核对不到立即中止
- 不通过时**不重建交付物**，批次里只留日志与状态，避免用错数据覆盖知识库

### 🧭 两级分类

一级沿用客户端化之前的 7 个 AI 类别，不重算；二级新增子类别：

- **AI 相关**：开源项目与免费资源 · Skill 类 · Skill 与 Agent 用法 · 提示词与模板 ·
  教程与实操 · 工具测评与选型 · 行业资讯与观点 · 原理与科普 · 变现与商业
- **非 AI**：知识科普 · 影视与动漫 · 娱乐与游戏 · 音乐与才艺 · 美食 · 旅行与城市 ·
  健身运动 · 数码与工具 · 手工与创作 · 职场与财经 · 情感与成长 · 健康与养生 · 生活记录

判定是确定性规则（标题 + 话题 + 归纳 + 介绍 + 转写节选），不调用模型；命中词写进每条笔记
frontmatter 的「子类别依据」，可逐条复核。上游若已写「子类别」，一律优先采用。

### 🗂️ 批次交付

```
export-<范围>-<时间戳>/
├─ 01_AI笔记/<AI类别>/<子类别>/<序号>_<发布日>_<类型>_<作者>_<标题>.md
├─ 02_其他收藏/<子类别>/
├─ 03_待判定/
├─ _导出报告.md       一份文档：计数 / 子类别分布 / 待加工 / 全量明细 / 入库结果
└─ _整理状态.json     程序内部状态（隐藏，用于续跑，不含 Cookie）
```

### 📚 Obsidian 知识库对接（可选）

- 自动检测 Obsidian 安装位置与已打开的库（读 `%APPDATA%\obsidian\obsidian.json`）
- 设置里可开关「整理后重建 Obsidian 知识库」；没装 Obsidian 时开关禁用，
  Excel 与批次交付照常可用
- 开启后仍调用原项目的 `gen_obsidian.py` → `audit_obsidian.py`，笔记、概念、图谱与体检口径不变
- 设置页直接显示库现状：收藏 / AI / 概念 / 共现；「打开知识库」用 `obsidian://` 唤起

### 📊 入库结果（并入《导出报告》）

全仓同步会在 `_导出报告.md` 末尾追加「入库结果」一节；界面「入库报告」按同一份数据渲染：

报告按完整层级组织：`子类别分布` 是「AI 笔记 → AI 类别 → 子类别」的树，`明细` 用同样的层级分节，
不再是一张宽表格。

| 环节 | 口径 |
|---|---|
| 身份校验 | 账号 + `sec_uid` 匹配 |
| 新增收藏 | `raw` 与上一版快照的作品 ID 差集，AI/非 AI/待判定拆分 |
| 取消收藏 | 差集反方向，档案是否同步清洗 |
| 视频转写 | 新 AI 视频的转写稿就绪数 |
| 百字介绍 | 新 AI 条目的介绍就绪数 |
| 概念标引 | 就绪数 + 本轮新增概念 |
| 重建交付物 | Excel（总/AI/TOP20）+ Obsidian（笔记/概念/共现） |
| audit 体检 | `audit_obsidian.py` 结论 |

### 🔁 断点续跑

采集成功但重建/导出失败（例如知识库体检不通过）时，点「续跑」只重跑重建与导出，
**不重新采集**；结果写成新批次，旧批次保留为证据。

### 🔑 本机初始化

自动发现项目目录、`.venv` 解释器与知识库目录；从 `probe_account.py` 读出当前 Cookie 的账号，
确认后写入设置。三项就绪后，标题右侧才出现薄荷主色的「⚠️ 全仓同步」；没有整理结果时「导出文件夹」禁用，
首页常驻「先做一次全仓同步」的提示。

### 📅 主页日更跟踪

- 顶栏「收藏整理 / 主页日更」随时切换视图，支持多创作者主页并发管理（粘贴分享口令自动提取链接）
- 支持独立启用开关、自定义保存路径与「原路径直接新增」（自动归类新作品至 `视频作品/`、`图文作品/`）
- 提供 `auto / daily / 3d / weekly / manual` 分级冷却周期、按日期增量拉取与单进程隐藏预检，无新增秒级跳过
- 派生子进程全程启用 `CREATE_NO_WINDOW` 无黑窗闪烁；每次巡检前双备份 `Volume/settings.json` 并在结束时原子还原与 SHA-256 核验

### 🔌 可选 MCP

同一套能力可通过 MCP stdio 调用：`dy_status` / `dy_preflight` / `dy_export` / `dy_sync` /
`dy_retry` / `dy_report`。设置页可复制配置、合并写入并测试握手。

## 界面

![主界面](docs/images/main-window.png)

![入库报告](docs/images/report.png)

## 技术栈

| 层级 | 技术选型 |
|:---:|:---|
| 界面外壳 | WinForms + WebView2 透明宿主（`GlassHost.exe`）+ HTML/CSS/JS 前端（Win11 DWM Acrylic 液态玻璃，缺失 Runtime 或 `USE_TK_UI=1` 时自动回退 Tkinter） |
| 核心引擎 | Python 3.12（收藏整理、主页日更、两级分类、入库报告、CLI、MCP） |
| 打包 | PyInstaller 单文件 exe + built-in `csc.exe` 编译宿主 |
| 编排 | 子进程流式读日志 + 事件驱动进度 + `CREATE_NO_WINDOW` 静默执行 |
| 协议 | 本地 MCP stdio（可选） |

## 下载安装

当前版本 **V0.2.8**。前往 [Releases](https://github.com/shaoboqian-arch/douyin-ai-knowledge-client/releases/latest) 下载：

| 安装包 | 说明 |
|:---|:---|
| `*-Setup-V0.2.8.exe` | 创建快捷方式与卸载项，默认装到 `%LOCALAPPDATA%\抖音收藏整理`，不需要管理员权限 |
| `*-V0.2.8-portable.zip` | 解压后双击即用，不写注册表 |

**前置条件**

1. 本机已有可运行的抖音采集项目：含 `extract_favorites.py`、`.venv`、`Volume/settings.json`（已登录 Cookie）
2. 该项目已产出 `work/rows_merged.json` 与一个 Obsidian 知识库目录（含 `00_入口.md`）；没有知识库时可关掉重建
3. Windows，无需管理员权限

## 操作说明

### 基本使用

1. 双击打开「抖音收藏整理」
2. 首次运行点主按钮「初始化本机环境」：项目目录 → 校验账号并采用 → 知识库（可跳过）
3. 在「导出设置」里选导出目录、作品发布日期（**留空 = 全部**，起止都含当天）
4. 点右上角「⚠️ 全仓同步」：全量采集后重建知识库，再导出所选范围；只想用现有数据按日期出批次时点日期右侧的「导出文件夹」；仅核对本机最新加工状态时点「刷新数据」
5. 完成后点「打开文件夹」进入批次目录；点「入库报告」看本轮结果；待加工条目见《导出报告》的待加工一节，
   界面「补加工」可复制清单或 AI 补齐指令、打开 `work`，补齐后点「刷新数据」核对或点「导出文件夹」写出新批次

### 命令行（可选）

```bat
抖音收藏整理.exe --cli --status
抖音收藏整理.exe --cli --preflight --from 2026-10-01 --to 2026-11-17
抖音收藏整理.exe --cli --export --dest "D:\交付" --from 2026-10-01 --to 2026-11-17
抖音收藏整理.exe --cli --sync --dest "D:\交付"
抖音收藏整理.exe --cli --report --batch "D:\交付\export-示例范围-示例批次"
抖音收藏整理.exe --cli --homepage-check --due-only
```

### MCP 接入

把这一键合并进 `~/.workbuddy/mcp.json` 已有的 `mcpServers`（不要整份覆盖），`command` 换成本机 exe 路径：

```json
{
  "mcpServers": {
    "douyin-fav-sync": {
      "type": "stdio",
      "command": "<安装目录>\\抖音收藏整理.exe",
      "args": ["--mcp"],
      "description": "抖音收藏采集与知识库整理"
    }
  }
}
```

保存后到连接器管理 → 自定义连接器 → 对服务点「信任」；调用 `dy_status` 返回 `ready: true` 即接通。

## 使用边界

- **与每周增量编排互斥**：两者写同一套项目与知识库文件，任一方运行时持有项目互斥体，
  另一方自动让路（同步开始时检测，撞锁即中止并提示等对方结束）

- 只读本机项目数据；不访问其它服务、不上传任何内容
- 采集用时随收藏数等比（每条收藏约 1 秒），期间可点「停止」中止；已采集的原始数据保留，但不生成交付
- **不做 AI 判定 / 转写 / 百字介绍 / 概念标引**：这四项属外部加工，客户端只统计缺口
- 账号不符或核对不到时一定中止：宁可这一轮没有交付，也不让错账号的数据进知识库
- Cookie 始终在抖音项目的 `Volume/settings.json` 里，客户端设置文件中没有它

## 开发指南

```bash
python build/build.py          # 构建 dist/Setup + 便携 zip
python tests/run_all.py 轮次名   # 15 步全量复检
```

版本号唯一真源是 `src/common.py` 的 `VERSION`。发版前必须 15/15 PASS，且
`tests/verify_public_safe.py` 通过（本机敏感词名单 `tests/public_safe.local.txt` 不进 Git，
参考 `tests/public_safe.local.example.txt`）。

工程细节、版本记录与复检口径见 [docs/工程说明.md](docs/工程说明.md)。

## 项目结构

```
douyin-ai-knowledge-client/
├── host/      WinForms + WebView2 原生液态玻璃宿主源码与依赖库（GlassHost.cs / lib/）
├── src/       web_ui.py / ui/ 前端、homepage_monitor.py、编排、两级分类、交付、入库报告、MCP、安装器、Tkinter 兜底
├── build/     构建脚本、图标、隔离依赖
├── tests/     15 步复检 + 主页日更与 Web UI 专项验证
├── docs/      工程说明与界面截图
└── dist/      构建产物（exe / zip 不进 Git，走 Releases）
```

## 许可证

本仓库暂未选定许可证，选定后补上。

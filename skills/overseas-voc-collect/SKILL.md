---
name: overseas-voc-collect
description: 采集 Reddit、GitHub Issue、YouTube 评论和 NVIDIA Developer Forum 的公开产品反馈，通过弹窗配置并导出 Excel，保存可回查的原始响应及与 social-voc-analysis 兼容的本地采集包。用于海外产品舆情取数及按关键词补采。
---

# 海外四平台产品反馈采集

先确定研究对象、问题、时间窗口、平台、关键词、社区或论坛分类、主帖与评论需求及数量上限。已有对话明确的范围直接沿用。产品未在 NVIDIA 论坛有相应分类时移除该来源，不把示例分类当作通用入口。

## 用弹窗卡片配置并采集

与仓库 guaikei-collect 保持相同交互：使用本地浏览器弹窗勾选平台、时间、采集深度和数量，点击一次“确认”后自动执行。配置文件用于后台保存及预填，用户无需编辑 JSON。

使用 Python 3.11 或更高版本。先阅读 [安装及运行](references/setup.md) 检查依赖和凭据。NVIDIA 分类和 Reddit 社区需要按研究对象填写，不能把示例当作通用搜索范围。凭据仅通过环境变量提供，表单不索取密钥。

1. 用户要求采集时，运行 `python scripts/start.py NEW_RUN_DIR` 打开真实配置弹窗，保持调用运行。已有范围可用 `--prefill CONFIG.json` 预填，可用 `--limit 5` 在同一弹窗流程中先试采。弹窗默认近一周北京时间窗口，各平台参数在卡片里填写。
2. 用户点“确认”后服务端再次检查配置、运行条件和新目录，关闭弹窗并自动采集，在应答成功前将 confirmed-config.json 和已配置状态落盘，再自动采集，保存 manifest、items、raw 并导出 Excel。取消或超时结束，不采集。只有用户要求看外观时，打开 `assets/configure.html` 静态预览，静态页不会采集。
3. 读取 manifest 的平台状态、warnings、error 和实际数量，运行 `python scripts/collect.py validate RUN_DIR`。部分失败或截断返回码为 2，保留已取得内容并说明覆盖，不反复同样查询凑数。试采通过后用新目录正式采集，数量含义见 [平台限制](references/platform-limits.md)。
4. 无可用浏览器时，在聊天中收齐同样字段，由 AI 生成配置并调用 `collect.py preflight` 与 `collect.py run`。用户无需自行编辑文件。用户已明确提交范围并要求执行时，直接沿用授权和填写结果，不重复确认。

弹窗中的主帖评论开关适用于论坛、Reddit、GitHub；YouTube 提供视频下评论，另设回复开关。上限按平台含义分别显示，不能沿用怪客的并发数和 5000 条参数。运行时保留原文和独立记录，不做相关性或情绪判断，不调用 LLM 或翻译服务。

## 验收与交付

优先交付本轮 `采集结果.xlsx`。工作簿包含采集概览、主帖、评论与回复、任务记录，保留平台、作品与评论 ID、原文、日期、链接及原始引用。聊天中只返回工作簿路径、范围和缺口摘要，不回传整份配置或大批原始响应。YouTube 未获取视频正文、独立作者主页未采集等状态应明确说明。

运行 `python scripts/collect.py report RUN_DIR` 可从本地 JSONL 和 manifest 重新生成 Excel、summary.json、tasks.jsonl，无需联网。既有运行目录不再启动采集，以免覆盖旧档案。任务记录的粒度是平台批次，不冒充怪客 MCP 的任务回执或逐 HTTP 请求台账。

## 本地交接

输出格式见 [数据及交接](references/data-contract.md)。`manifest.json` 的 collection_mode=offline 表示接收方按已有本地材料分析，真实取得方式另以 acquisition_method=public_api 记录；这不是把在线采集伪装成离线，也不会修改接收方在线权限。

把完整运行目录交给现有 `social-voc-analysis`，明确使用其离线导入流程。若它位于同一仓库，可从仓库根目录运行：

```bash
python skills/social-voc-analysis/scripts/prepare_analysis.py /absolute/path/to/RUN_DIR
```

它仅生成 pending_coding 快照，后续相关性复核、编码、分析和报告按原分析 skill 执行。该分析 skill 的现有在线路径仍使用其自己的 guaikei MCP。详见 [数据及交接](references/data-contract.md)，不要修改分析 skill 的通道限制来处理已取得的本地包。

## 引用和隐私

原始响应保留公开账号信息，输出目录应按实际共享范围保管。传递数据时只提供获准共享的材料，不发送 API Key、Token 或登录状态。原文引用回到 raw_ref，规范化快照与平台响应的区别见数据说明。接收方没有本 skill 或网络权限时，可直接分析已经存在的本地采集包。

## 验证及历史来源

运行 `python -m unittest discover -s tests -v` 执行无网络回归测试。与真实平台的联通性、账户额度和完整性需要有凭据的小规模试采核验。代码复用范围与改动见 [历史来源](references/origin.md)。

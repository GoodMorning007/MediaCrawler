# 历史来源与迁移范围

collectors.py 基于用户提供的 DGX Spark 项目 user_voice_pipeline/dgx_voice.py 中四个采集类、公共请求客户端及文本解析函数改写。原脚本通过 NVIDIA Forum Discourse JSON、Arctic Shift、PyGithub 和 YouTube Data API v3 取数。项目研究和旧统计数字未固化进通用运行规则。

迁移保留原有接口路线、论坛缺失帖补取、Reddit 选帖和时间切片、GitHub Issue/评论以及 YouTube 评论/回复逻辑。移除了原 DGX 专用证据分层、语义清洗和翻译；通用采集输出不带预判相关性或情绪。

主要改动为通用研究对象/配置、统一半开时间窗及导出时检查、扫描老论坛主题、补 YouTube 搜索翻页和回复上限、平台截断/失败报告、即时记录快照、原始响应节点回链、指标来源映射、独立运行目录、现有分析包兼容适配及离线测试。Retry-After 等待取消原有 30 秒封顶。

原始平台数据和任何真实凭据没有放入交付。现有仓库的 prepare_analysis.py 和 validate_analysis.py 仅在临时测试目录用作兼容性验证，不复制进本 skill。放入 Fork 时遵循目标仓库的许可证和署名安排。

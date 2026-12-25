# 数据与现有分析 skill 的交接

## 运行目录

- `manifest.json` 保存 run_id、研究问题、UTC/带时区窗口及 `[start,end)` 规则、配置、各来源状态/错误/警告/数量、总记录对账。
- `采集结果.xlsx` 为优先面向用户交付的可筛选工作簿，包含采集概览、主帖、评论与回复和平台任务记录。长文本在 Excel 中按容量截断，完整原文在 JSONL。
- `summary.json` 保存平台主帖、评论和回复数量及缺口；`tasks.jsonl` 保存平台批次状态，不代表逐请求或远端异步任务。
- `items.jsonl` 保存本轮可用候选，每行一个平台来源单元。`items.csv` 是便于打开查看的副本；精确字符串、类型和原文以 JSONL 为准。
- `selection-ledger.jsonl` 逐条说明捕获记录是否导出，以及日期未知、超出窗口、空文本、缺少原始响应引用等原因。
- `raw/{platform}/{time}/` 保存实际平台响应，`raw/normalized/` 保存从平台响应解析的快照。

manifest.collection_mode=offline 表示交给现有分析 skill 时使用本地材料流程，acquisition_method=public_api 明确记录本包通过网络取得。analysis skill 不需要在线调用新渠道，不修改其现有 MCP 限制。

## 每条记录

必备 platform/content_id/unit_id/unit_type/text_kind/text/title/author_id/author_name/parent_unit_id/url/published_at/collected_at/metrics/raw_ref。类型为 note/comment/reply，文本为 full_text；title 与正文分开。content_id 是主题、Issue、Reddit 帖或 YouTube 视频身份；unit_id 保留实际帖子或评论 ID。GitHub 的 content_id 使用官方全局 Issue ID，与评论 parent 一致。

`raw_ref` 指向 `raw/normalized/某记录.json` 的 `/text_original`。这个字符串是解析后的完整纯文本，可能已经做 HTML 转纯文本、空白整理及引用块移除，不声称它就是接口原字节。`record_ref` 指向整个规范化快照，其中 `provider_ref` 再指向平台响应的具体记录节点。HTML 等原始内容仍能通过该链路查到。该做法使现有导入器能直接验证 text 是保存字符串中的连续内容，同时明确解析层与平台响应层。

`raw_field.metrics` 给出规范化快照的指标指针，metrics 各项为 raw/value 对象。raw_time 和 time_source 指向保存快照的 ISO created_at；更早的原始数值时间戳可在 provider_ref 查看。profile=overseas-voc-v1，provenance_layer=normalized_collector_record，正文附 SHA256。

平台响应中找不到该记录 ID 时，保留快照并记入 ledger，不导出成正式候选。缺少发布时间同样保留原始资料但不混入有严格时间窗的 items。导出候选不代表确认其真实使用经历或与研究问题相关，仍需下游逐行复核。

## 导入与验证

在当前仓库根目录执行：

```bash
python skills/overseas-voc-collect/scripts/collect.py validate RUN_DIR
python skills/social-voc-analysis/scripts/prepare_analysis.py RUN_DIR
```

原导入器创建 `analysis.json` 的 pending_coding 快照，不覆盖已有文件。随后按分析 skill 确认相关性、编码和统计。不要直接把 items 条数当作有效体验声量或独立用户数。

`validate` 检查原文引用、平台响应引用、身份重复、发布时间窗口、采集时间及导出数对账。仓库现有 prepare_analysis.py/validate_analysis.py 另外检查分析快照字段、原文、指标映射和已存在父子关系。两者都不证明语义分类正确或平台已取全。

原生 raw 响应与规范化快照都要随运行目录迁移；不要只发送 CSV。合并不同轮次时先按来源身份明确选择快照，保留旧原件和选择依据，再交给已有导入器。当前采集器不自动跨轮合并或改写分析结果。

## 继续打标

向 voc-excel-tagger 提供采集结果.xlsx 和本轮字典，在其原有弹窗内选工作表及原文列。主帖与评论都要分析时分别选“主帖”和“评论与回复”，原文列为“原文”。不要把采集概览或任务记录作为用户反馈。YouTube 只有评论与回复，主帖表不会补造视频正文。

# 用户旅程与阶段净评价

需要比较任务各阶段的评价、定位障碍并绘制旅程矩阵时使用。它是本 Skill 的可选离线分析模块，适用产品、服务及软件等场景；不固定阶段数、产品或模型。跨来源的阶段净评价不能称为同一用户的情绪变化。真正的情绪仍按 [journey-method.md](journey-method.md) 要求保留明确情绪原声。

## 在分析阶段中使用

本方法与 [词语与词云](keyword-method.md)、[场景与旅程](journey-method.md) 同属 `social-voc-analysis` 的选配分析方法。安装并调用原分析 Skill 即可，不增加采集环节或独立 Skill，也不要求每次先开配置卡片。

默认沿用本轮已经选定的数据、研究问题、样本资格、统计范围和编码结果。在现有规范流程中优先使用当前 `opinions.json` 与关联来源快照；用户明确分析历史 Excel/CSV 时才使用对应表格。已经明确的文件、字段、阶段与计数单位直接沿用，不让用户重复选择或填写。信息不足但可从表头、已有字典、研究计划和对话可靠确定时由 AI 补齐并记录；只有不同选择会实质改变含义的歧义才在对话中确认。

研究中先决定是否需要该方法，再完成相应编码和统计，最后把阶段净评价、旅程矩阵与原声回链放进同一份正式报告。结果可以按用户要求另存附件，不把“生成一个独立报告”设为固定的新增环节。

所有脚本使用 Python 3.9+ 标准库，无新在线服务、API Key 或模型 SDK。语义判断由当前 AI 完成，脚本只读取、校验、聚合和出图；保持原 Skill 的外部调用边界。输出继续使用本地 HTML 与原有 `report-bindings-v1` 数字绑定，可另附 Excel、CSV、SVG；已有本机 Chrome/Chromium 时可选 PNG。

## 1. 沿用本轮范围并记录口径

从已确定的研究对象、任务场景和材料提取本轮设置。已有阶段定义时沿用；没有时根据任务与原声建立候选阶段，说明定义和相邻边界。角色或路径不同则拆开分析，不按孤立关键词给整批材料自动分阶段。

AI 将实际采用的设置保存为本轮 `journey-config.json`；这是供脚本复算的内部记录，不是要求用户手填的新配置。可参考 [配置结构](../assets/journey-config.example.json)，示例名称与阶段必须换成本轮真实内容，`submitted_via=analysis_context` 表示沿用分析上下文，不能伪装成用户点过弹窗。文件名不要求固定为 `confirmed-config.json`；该名称只是历史兼容与输入归档字段。

记录以下口径，已明确的直接沿用：

- 数据快照、选定范围和文字性质。规范观点使用稳定观点 ID 和关联原文；Excel/CSV 使用明确的明细工作表、记录 ID 和原文字段，不从旧汇总表取数。原文、翻译与摘要分开，不混作逐字原声。
- 阶段名称、定义、边界和顺序。默认主阶段互斥统计，或沿用已明确的多阶段覆盖口径；主阶段模式不把次阶段重复加总。
- 计数单位。每条去重记录权重为 1（默认）；已有可信合并声量时可加权。权重须明确、有限、大于零，缺失不能自动补 1，声量也不等于独立用户数。
- 待复核与缺失处理。默认不纳入待复核记录，用户已明确纳入时沿用并披露；小样本按有效评价的去重记录数判断，默认少于 5 条仅供参考，可按本轮方法调整。未知单列，空分母不填 0。

Excel/CSV 可映射本次数据的任意列名。相同编号且内容和标签完全相同只计一次；编号冲突停止核对。未知阶段、未知评价保留未知，未定义的新阶段名或无法识别的标签不能自动塞入“其他”。

规范 `opinions.json` 先通过仓库既有观点校验，映射 `id/quote/journey_stage/polarity/source_key`；按去重观点计数，不把来源权重重复复制到同源每个观点。只有 `evidence_role=experience` 纳入阶段评价，供给声明和背景保留为排除材料。同源多观点不等于多个用户。原分析与来源 ID 不改变，当前范围外的材料须在本轮资格或编码中明确排除。

### 可选：用卡片调整设置

仅在用户希望通过卡片选表或修改阶段时使用 `scripts/start_journey.py`。它沿用仓库已有卡片样式，属于辅助入口，不是词云或本模块的前置条件。正常分析不启动它，无浏览器也可以完成本地分析。

```text
python scripts/start_journey.py --source /本机/反馈.xlsx --prefill /本轮/journey-config.json --output /本轮/dialog-config.json
```

一旦用户选用该入口，等待实际点击“开始分析”后才使用其新设置；取消、超时结束此次卡片操作，不能伪造确认或把取消当作继续授权。`--no-browser` 只是交由宿主打开本机页面。浏览器添加文件支持 XLSX/CSV；规范观点需由宿主用 `--source` 带入本机路径，以保留关联来源文件。

## 2. 沿用标签，或由当前 AI 补齐

已有阶段和评价标签可直接分析；报告注明“沿用既有标签，本轮未重新语义打标”。只有结构/算术验证通过不能声称已完成新一轮原文阅读、人工复核或情绪判断。

缺标签或需要重做时：

```text
python scripts/journey_evaluation.py prepare --config /本轮/journey-config.json --output /本轮/journey-coding.json
```

此命令只生成全部 `pending` 的逐条清单。当前 AI 逐条阅读所选全文，再编辑 `assignments`：

- `id` 不变，覆盖每个去重记录；`status` 为 `coded`、`unknown` 或 `excluded`，不得遗留 pending。
- `stage_ids` 只用确认的阶段 ID；`primary` 最多一个，`multi` 可多个。缺阶段证据不强填完整旅程。
- `polarity` 为 positive/negative/neutral/mixed/unknown，针对本条实际评价的具体对象；一条反馈涉及不同阶段的相反评价时，先拆成可回链的观点，再统计，不能把整条混合评价复制为各阶段的情绪。
- `basis` 是本条所选文字的连续子串，`rationale` 解释语义判断，`needs_review` 为真实的布尔值。重点复核和随机抽查均需真实执行后才记为已做。
- 行为、触点、痛点、优势由 AI 归纳到 `stage_notes`，每项为 `{"text":"研究者归纳","record_ids":["实际记录ID"]}`。只用该阶段已纳入的记录，缺证据留空。程序不根据阶段名称编造行为或痛点。

清单携带配置与源文件字节 SHA256；输入、范围或配置改变后重新确认并准备新一轮，不能复用旧编码凑结果。

## 3. 聚合和绘图

```text
python scripts/journey_evaluation.py analyze --config /本轮/journey-config.json --output /本轮/journey-report
```

使用补充语义编码时加 `--coding /本轮/journey-coding.json`。需要 PNG 且本机已有浏览器时加 `--png-browser /本机/Chrome可执行文件`。默认 SVG 可直接放入报告或 PPT。脚本读取 AI 从分析上下文保存的配置，直接执行，不依赖卡片回执。输出目录须全新，保留历史版本。

沿用既有标签而只补充旅程矩阵时，当前 AI 根据已纳入的阶段成员提炼摘要，另存 `journey-notes.json`，再加 `--notes /本轮/journey-notes.json`；它与 `--coding` 二选一，不把“沿用标签”伪装成新一轮全量语义打标。结构为：

```json
{
  "schema_version": "journey-stage-notes-v1",
  "config_sha256": "本轮确认配置实际字节的SHA256",
  "source_sha256": "输入数据实际字节的SHA256",
  "notes": {
    "实际阶段ID": {
      "actions": [{"text": "有证据的行为归纳", "record_ids": ["该阶段真实成员ID"]}],
      "touchpoints": [], "frictions": [], "strengths": []
    }
  }
}
```

例中哈希、阶段和记录必须换为本轮真实值。归纳是研究者解释，不冒充引语；脚本检查成员关联，不证明归纳语义正确。

净评价（百分数）为 `100 × (positive_weight - negative_weight) / known_polarity_weight`。正向、中性、混合、负向均计入已知评价分母；未知单列、不当中性。无已知评价时为 `null`，图上断开并写“无数据”，不能填 0。阶段之间只用直线示意顺序，不平滑制造中间观测；纵轴固定 -100% 至 100%。图中保留有效记录数、有效声量及小样本标记，多阶段时提醒各阶段不能加总。

| 输出 | 用途 |
|---|---|
| `report.html` | 与仓库原报告一致的本地 HTML；阶段分布、旅程矩阵、原文详情与方法；可从阶段到成员记录 |
| `journey-detail.xlsx` | 阶段汇总、打标明细、统计口径三表；编号和以等号开头的文字均为字面文本 |
| `journey-summary.csv` | 阶段数量、权重、未知项和净评价；不是单独的原文库 |
| `journey-chart.svg` / 可选 PNG | PPT 可用曲线；不把评价命名为真实情绪或满意度 |
| `journey-records.jsonl` | 全文、来源行/观点索引、阶段、评价、权重、理由和状态的逐条快照 |
| `facts.json`、`report-bindings.json` | 所有统计的统一事实及原仓库 `report-bindings-v1` 数字绑定 |
| `journey-evaluation.json`、`journey-config.json`、`input/` | 新增 `journey-evaluation-v1` 契约、输入/配置/编码快照与哈希；不覆盖 `journey-map-v1` |

Excel 单元格过长时保留提示，全文以 JSONL 为准。旅程矩阵没有已核对的 `stage_notes` 时显示“尚未提炼”，而非生成貌似真实的痛点和优势。报告中的归纳和所选文字分开显示。

## 4. 校验和接入正式研究报告

```text
python scripts/journey_evaluation.py validate /本轮/journey-report
python scripts/validate_report_bindings.py /本轮/journey-report
```

校验重新读取冻结明细和编码，核对逐条成员、去重、分母、未知、加权和净评价，再检查图、CSV、Excel、HTML 的版本哈希与静态数字。任一输入或输出变动均不能沿用旧验收。复制整个目录仍可离线复算，不依赖原机路径。

本模块可独立处理历史 Excel；这只是本地统计交付，不会自动创建已全量审阅的 `analysis.json`、`opinions.json` 或研究完成声明。正式研究仍遵循原有研究计划、资格、覆盖、观点、定量及质量验收要求。

在已有规范研究中，将模块目录放在研究 run 内，例如 `journey-report/`；`module_plan` 选择 `module="journey_evaluation"` 并关联真实 question_ids，`required_artifacts` 列实际相对文件。另设 `journey_evaluation_plan: {"run_dir":"journey-report"}`。统一 `validate_run.py` 会检查子目录的新增契约；直接导入规范观点时还核对是否仍为当前 `opinions.json`。子报告使用自身的 bindings，不覆盖主报告的 facts 或 bindings。默认把所需曲线、旅程矩阵和解释组织进原报告的分析章节，与词云等视图共用阅读流程；按原报告绑定规范把实际使用的事实文件、指标和原声加入主报告绑定。辅助子报告供单独查看和复算，可作为附件链接，不要求用户额外阅读一份报告；不能因子图已通过就免验主报告。

若选原 `journey` 模块，继续交付原契约的 `journey-map.json` 并走原校验器；不能将本模块的净评价强塞进它的 `emotions` 或 `observed_proxy`。两模块可以同时使用，但各自的数据含义和完成标准独立。

## 验证示例

历史 Agent 构建案例的最终明细是 133 条记录、150 条加权声音。按主阶段、纳入待复核记录时，六阶段有效声量为 36、44、4、27、37、2，净评价四舍五入为 -3%、23%、0%、67%、38%、0%。这是算术回归基准，不是跨产品默认阶段或可外推结论。

测试只在设置 `JOURNEY_REAL_WORKBOOK` 时读取本机案例，仓库不包含这份 Excel、原文或用户链接。其他自动测试使用明确的模拟材料。方法验证不等于重新确认历史阶段标签语义正确。

本次自动回归、历史复算与实际浏览器检查结果见 [验证记录](journey-validation.md)。

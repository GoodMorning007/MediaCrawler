"""Render one frozen journey evaluation into the repository's local report bundle."""
import csv
import html
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from journey_evaluation import dump, sha
from journey_tables import write_xlsx


def esc(value):
    return html.escape(str(value), quote=True)


def format_number(value):
    return f"{value:g}"


def chart(facts, metric):
    stages = facts["stages"]
    width = max(1100, len(stages) * 190 + 100)
    left, top, bottom = 70, 65, 315
    plot = width - left - 45
    x = lambda i: left + plot * (i + .5) / len(stages)
    y = lambda v: top + (100 - v) / 200 * (bottom - top)
    content = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="465" viewBox="0 0 {width} 465" role="img" aria-labelledby="chart-title chart-desc">',
               '<title id="chart-title">用户旅程各阶段净评价</title><desc id="chart-desc">净评价等于正向减负向，再除以有效评价声量。横轴是任务阶段，不是时间或同一用户的情绪变化。无数据处断开。</desc>',
               '<rect width="100%" height="100%" fill="white"/>',
               '<style>text{font-family:"Microsoft YaHei","PingFang SC",sans-serif;font-size:16px;fill:#26354b}.value{font-size:22px;font-weight:700}.muted{fill:#526277;font-size:14px}</style>',
               '<text x="24" y="28" style="font-size:22px;font-weight:700">用户旅程各阶段净评价</text>']
    for value in (-100, -50, 0, 50, 100):
        content.append(f'<line x1="{left}" y1="{y(value)}" x2="{width - 40}" y2="{y(value)}" stroke="{"#9aa9bf" if value == 0 else "#e5eaf2"}" stroke-dasharray="4 4"/><text x="14" y="{y(value)+5}" class="muted">{value}%</text>')
    previous = None
    for i, s in enumerate(stages):
        value = s["net_percent"]
        if value is not None:
            point = (x(i), y(value))
            if previous:
                content.append(f'<line x1="{previous[0]}" y1="{previous[1]}" x2="{point[0]}" y2="{point[1]}" stroke="#6555a5" stroke-width="3"/>')
            content.append(f'<a href="#stage-{esc(s["id"])}"><circle cx="{point[0]}" cy="{point[1]}" r="7" fill="#6555a5"/><text x="{point[0]}" y="{point[1]-16}" text-anchor="middle" class="value">{metric(i,"net_percent",svg=True)}</text></a>')
            previous = point
        else:
            previous = None
            content.append(f'<text x="{x(i)}" y="{y(0)-16}" text-anchor="middle" class="muted">无数据</text>')
        # Wrap long labels without shrinking the font.
        label = s["label"]
        for j in range(0, len(label), 12):
            content.append(f'<text x="{x(i)}" y="{345+j//12*21}" text-anchor="middle">{esc(label[j:j+12])}</text>')
        content.append(f'<text x="{x(i)}" y="392" text-anchor="middle" class="muted">{metric(i,"valid_record_count",svg=True)} 条有效记录</text>')
        content.append(f'<text x="{x(i)}" y="414" text-anchor="middle" class="muted">有效声量 {metric(i,"denominator",svg=True)}{" · 仅供参考" if s["small_sample"] else ""}</text>')
    content.append('<text x="24" y="450" class="muted">净评价＝（正向声量－负向声量）÷有效评价总声量；不同阶段来自不同反馈，非同一用户连续情绪。</text></svg>')
    return "".join(content)


def render(run, facts, records, config):
    run = Path(run)
    metrics = {}
    def metric(i, key, svg=False):
        value = facts["stages"][i][key]
        if value is None:
            return "—"
        mid = f"S{i+1}-{key}"
        percent = key.endswith("percent")
        whole = isinstance(value, (int, float)) and float(value).is_integer()
        metrics[mid] = {"id": mid, "source": {"file": "facts.json", "pointer": f"/stages/{i}/{key}"},
                        "format": "percent" if percent else "number", **({"decimals": 0} if percent or whole else {})}
        text = f"{value:.0f}%" if percent else (f"{value:.0f}" if whole else str(value))
        tag = "tspan" if svg else "span"
        return f'<{tag} data-metric-id="{mid}">{esc(text)}</{tag}>'
    svg = chart(facts, metric)
    (run / "journey-chart.svg").write_text(svg, encoding="utf-8")
    # The SVG carries its own bound labels. A standalone .svg is not an HTML report;
    # the same SVG is embedded in report.html, where the existing checker reads it.
    head = ["阶段ID", "阶段", "去重记录数", "有效评价记录数", "总声量", "有效评价声量", "正向声量", "中性声量", "混合声量", "负向声量", "未知声量", "净评价%", "小样本"]
    summary = [head]
    for s in facts["stages"]:
        summary.append([s["id"], s["label"], s["record_count"], s["valid_record_count"], s["total_weight"], s["denominator"], s["positive"], s["neutral"], s["mixed"], s["negative"], s["unknown"], s["net_percent"], "仅供参考" if s["small_sample"] else ""])
    def csv_safe(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value
    with (run / "journey-summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerows([[csv_safe(v) for v in r] for r in summary])
    detail = [["记录ID", "来源键", "源行/观点索引", "阶段ID", "评价", "权重", "待复核", "资格", "排除理由", "判定理由", "打标依据", "所选文本", "来源链接", "标签来源"]]
    for r in records:
        detail.append([r["id"], r["source_key"], r["source_row"], ";".join(r["stage_ids"]), r["polarity"], r["weight"], r["needs_review"], r["status"], r["exclusion_reason"], r["rationale"], r.get("basis", ""), r["text"], r["url"], r["label_origin"]])
    mode = "按已有合并声量加权" if facts["weight_mode"] == "column" else "每条去重记录权重为1"
    review = "包含待复核记录" if facts["include_review"] else "排除待复核记录"
    assignment = "多阶段归属：一条记录可以进入多个阶段，各阶段不可加总" if facts["assignment_mode"] == "multi" else "按主阶段互斥统计"
    rules = [["项目", "本轮口径"], ["范围", config.get("scope", "用户选择的数据范围")], ["计数", mode], ["复核", review], ["阶段", assignment],
             ["分母", "已纳入且有阶段和已知评价的声量；未知评价单列，不当作中性"], ["净评价", "100×(正向声量－负向声量)/有效评价声量；无分母为null而非0"],
             ["中性与混合", "分别保留；均计入有效评价分母"], ["小样本", "按有效评价的去重记录数判断；少于" + str(config.get("small_sample_threshold", 5)) + "条标记仅供参考"],
             ["输入版本", sha(run / config["source"]["path"])], ["原始输入", config["source"]["path"]], ["来源性质", config.get("text_kind", "provided_text")],
             ["解释", "跨来源、跨用户反馈的阶段评价分布，不是同一个用户的连续情绪变化；本轮未重新核验原有标签。"]]
    write_xlsx(run / "journey-detail.xlsx", {"阶段汇总": summary, "打标明细": detail, "统计口径": rules})
    # Report matches the original skill: local HTML, clear hierarchy, details and
    # source links, with metrics bound to the exact frozen facts.json.
    out = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>用户旅程与阶段评价</title><style>',
           'body{margin:0;background:#f6f8fc;color:#1a2639;font:16px/1.75 "Microsoft YaHei","微软雅黑","PingFang SC",sans-serif}main{max-width:1200px;margin:auto;padding:32px 24px;box-sizing:border-box;min-width:0;overflow-wrap:anywhere}h1{font-size:32px;line-height:1.4}h2{font-size:24px;margin-top:36px}h3{font-size:19px}a{color:#244ec7;overflow-wrap:anywhere}p{max-width:78ch}.muted,small{color:#526277}section{scroll-margin-top:20px}.scroll{overflow-x:auto;background:white}svg{display:block;max-width:none}table{width:100%;border-collapse:collapse;background:white}th,td{border-bottom:1px solid #dce3ee;padding:12px;text-align:left;vertical-align:top;min-width:90px}th{background:#edf1f7}blockquote{white-space:pre-wrap;margin:12px 0;border-left:3px solid #6555a5;padding:8px 16px;overflow-wrap:anywhere}details{border-top:1px solid #dce3ee;padding:12px 0}summary{cursor:pointer}nav{display:flex;flex-wrap:wrap;gap:16px}a:focus-visible,summary:focus-visible{outline:2px solid #244ec7;outline-offset:3px}@media(max-width:650px){main{padding:20px 16px}h1{font-size:26px}}@media print{body{background:white}main{padding:0}.scroll{overflow:visible}svg{width:100%;height:auto}#records{display:none}nav{display:none}}</style></head><body><main>',
           '<h1>用户旅程与阶段评价</h1>', f'<p>{esc(config.get("scope", "本次选定反馈"))}</p>',
           f'<p class="muted">{esc(mode)} · {esc(review)} · {esc(assignment)}</p>',
           '<nav aria-label="报告内容"><a href="#curve">阶段分布</a><a href="#matrix">旅程矩阵</a><a href="#records">逐条依据</a><a href="#method">原声与方法</a><a href="journey-detail.xlsx">下载统计与明细 Excel</a></nav>',
           '<section id="curve"><h2>各阶段的评价差异</h2><p>阶段顺序用于组织反馈；连线不表示同一批用户的前后变化。未知评价不进入净评价分母，小样本阶段仅供参考。</p><div class="scroll">', svg, '</div><div class="scroll"><table><thead><tr><th>阶段</th><th>正向</th><th>中性</th><th>混合</th><th>负向</th><th>未知</th><th>净评价</th></tr></thead><tbody>']
    for i, s in enumerate(facts["stages"]):
        out.append(f'<tr><th><a href="#stage-{esc(s["id"])}">{esc(s["label"])}</a></th>')
        for key in ("positive", "neutral", "mixed", "negative", "unknown", "net_percent"):
            out.append('<td>' + metric(i, key) + '</td>')
        out.append('</tr>')
    out.append('</tbody></table></div></section><section id="matrix"><h2>按阶段回看行为与问题</h2><div class="scroll"><table><thead><tr><th>内容</th>')
    for s in facts["stages"]:
        out.append(f'<th id="stage-{esc(s["id"])}">{esc(s["label"])}</th>')
    out.append('</tr></thead><tbody>')
    for key, title in (("definition", "阶段定义"), ("actions", "行为"), ("touchpoints", "触点"), ("frictions", "痛点"), ("strengths", "优势")):
        out.append('<tr><th>' + title + '</th>')
        for s in facts["stages"]:
            if key == "definition":
                text = esc(s["definition"])
            else:
                text = '<br>'.join(esc(n["text"]) + ' ' + ' '.join(f'<a href="#record-{esc(rid)}">依据 {esc(rid)}</a>' for rid in n["record_ids"]) for n in s["notes"].get(key, [])) or '尚未提炼'
            out.append('<td>' + text + '</td>')
        out.append('</tr>')
    out.append('<tr><th>阶段反馈</th>')
    for s in facts["stages"]:
        out.append('<td><details><summary>查看阶段反馈（' + str(len(s['member_ids'])) + '条）</summary>' + (' · '.join(f'<a href="#record-{esc(rid)}">{esc(rid)}</a>' for rid in s["member_ids"]) or '无已纳入记录') + '</details></td>')
    out.append('</tr></tbody></table></div></section><section id="records"><h2>逐条依据</h2><p class="muted">表格导入的内容标为“所选文本”，其原文/翻译性质沿用本轮配置；此步骤不补做来源真实性核验。</p>')
    for r in records:
        link = r["url"] if urlsplit(r["url"]).scheme in {"http", "https"} else ""
        out.append(f'<details id="record-{esc(r["id"])}"><summary>{esc(r["id"])} · {esc(" / ".join(r["stage_ids"]) or "阶段未知")} · {esc(r["polarity"])}{" · 待复核" if r["needs_review"] else ""}</summary><p>{esc(r["rationale"])}</p><blockquote>{esc(r["text"])}</blockquote><small>来源键 {esc(r["source_key"])} · 行/索引 {esc(r["source_row"])}</small>')
        if link:
            out.append(f' · <a href="{esc(link)}" rel="noreferrer">查看来源</a>')
        out.append('</details>')
    out.append('</section><section id="method"><h2>原声与方法</h2><dl>')
    for label, text in rules[1:]:
        out.append(f'<dt><strong>{esc(label)}</strong></dt><dd>{esc(text)}</dd>')
    out.append('</dl><p>未知阶段记录：' + ', '.join(esc(x) for x in facts["unknown_stage_ids"]) + '；排除记录：' + ', '.join(esc(x) for x in facts["excluded_ids"]) + '</p><p><a href="journey-chart.svg">下载矢量曲线 SVG</a> · <a href="journey-summary.csv">下载阶段统计 CSV</a> · <a href="journey-records.jsonl">完整逐条快照</a> · <a href="journey-evaluation.json">输入与版本记录</a></p></section></main></body></html>')
    out.insert(-1, '<script>function showEvidence(){const id=decodeURIComponent(location.hash.slice(1));const el=document.getElementById(id);if(el&&el.tagName==="DETAILS"){el.open=true;el.scrollIntoView();}}addEventListener("hashchange",showEvidence);showEvidence();</script>')
    (run / "report.html").write_text(''.join(out), encoding="utf-8")
    dump(run / "report-bindings.json", {"schema_version": "report-bindings-v1", "source_hashes": {"facts.json": sha(run / "facts.json")},
                                        "reports": [{"path": "report.html", "metrics": list(metrics.values()), "findings": [], "quotes": []}]})


def export_png(run, browser):
    """Optional local Chromium render; no remote resources or installed packages."""
    run = Path(run)
    width = max(1100, len(json.loads((run / "facts.json").read_text(encoding="utf-8"))["stages"]) * 190 + 100)
    with tempfile.TemporaryDirectory(prefix="journey-chrome-") as profile:
        result = subprocess.run([str(browser), "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                                 "--hide-scrollbars", "--user-data-dir=" + profile, f"--window-size={width},465", "--force-device-scale-factor=2",
                                 "--screenshot=" + str(run / "journey-chart.png"), (run / "journey-chart.svg").as_uri()], capture_output=True, timeout=60)
    if result.returncode or not (run / "journey-chart.png").exists():
        raise ValueError("本机浏览器 PNG 导出失败；请检查浏览器路径。")

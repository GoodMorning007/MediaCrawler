"""List, export and validate bundled reference dictionaries; no semantic labeling."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "资源"
FIELDS = [
    ("level1_code", "一级编码"), ("level1", "一级维度"), ("level1_definition", "一级定义"),
    ("level2_code", "二级编码"), ("level2", "二级模块"), ("level2_definition", "二级定义"),
    ("code", "三级编码"), ("name", "三级监测指标"), ("definition", "三级定义"),
    ("positive", "正向判定定义"), ("positive_example", "正向表达示例（模拟）"),
    ("negative", "负向判定定义"), ("negative_example", "负向表达示例（模拟）"),
    ("boundary", "排除/易混淆边界"), ("benchmark", "对应测试/Benchmark"),
    ("status", "状态"), ("neutral_criteria", "中性描述与期待判定")]
AXES = {"overall_satisfaction_kei", "product_module", "experience_dimension", "user_scene"}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def local(root, name):
    if not isinstance(name, str) or Path(name).is_absolute():
        raise ValueError("资源路径必须是相对路径。")
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError("资源路径越界。")
    return path


def resources(root=ROOT, domain=None, axis=None):
    root = Path(root)
    doc = read(root / "索引.json")
    if doc.get("schema_version") != "voc-resource-index-v1":
        raise ValueError("不支持的资源索引版本。")
    rows = doc["resources"]
    return [r for r in rows if (domain is None or r["domain"] == domain) and (axis is None or r["axis"] == axis)]


def export_dictionary(data, output):
    """Generate the same 17-column workbook accepted by the existing tagger."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    output = Path(output)
    if output.exists():
        raise ValueError("输出已存在，请另存以保留历史字典。")
    book = Workbook(); sheet = book.active; sheet.title = "01_三级指标字典"
    def put(cell, value):
        cell.value = str(value); cell.data_type = "s"
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        cell.font = Font(name="Microsoft YaHei", size=10)
    for n, value in enumerate((data["title"], data["version"], data["scope"]), 1):
        sheet.merge_cells(start_row=n, start_column=1, end_row=n, end_column=17)
        put(sheet.cell(n, 1), value); sheet.row_dimensions[n].height = 45 if n == 3 else 28
    for i, (_, title) in enumerate(FIELDS, 1):
        cell = sheet.cell(5, i); put(cell, title)
        cell.fill = PatternFill("solid", fgColor="244664"); cell.font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF")
        sheet.column_dimensions[get_column_letter(i)].width = 14 if i in (1, 4, 7) else 38
    for n, leaf in enumerate(data["leaves"], 6):
        for i, (key, _) in enumerate(FIELDS, 1):
            put(sheet.cell(n, i), leaf[key])
        sheet.row_dimensions[n].height = 120
    sheet.freeze_panes = "B6"; sheet.auto_filter.ref = f"A5:Q{sheet.max_row}"; sheet.sheet_view.showGridLines = False
    overview = book.create_sheet("02_分类总览")
    overview.append(["一级维度", "二级模块", "三级数量（含其他）", "三级名称"])
    groups = {}
    for item in data["leaves"]:
        groups.setdefault((item["level1"], item["level2"]), []).append(item["name"])
    for (first, second), names in groups.items():
        overview.append([first, second, len(names), "、".join(names)])
    rules = book.create_sheet("03_打标与统计规则")
    rules.append([data["title"]]); rules.append([data["scope"]]); rules.append([])
    rules.append(["规则类别", "规则名称", "执行要求"])
    for row in data["rules"]:
        rules.append([row["category"], row["name"], row["rule"]])
    mapped = book.create_sheet("04_来源层级映射")
    mapped.append(["源条目ID", "源一级", "源二级", "源三级", "源四级", "源定义", "当前三级编码", "补充说明"])
    for item in data["source_items"]:
        mapped.append([item["source_id"], *item["source_levels"], item["source_definition"], item.get("code", ""), item.get("note", "")])
    for auxiliary in list(book.worksheets)[1:]:
        auxiliary.freeze_panes = "A2"
        for row in auxiliary:
            for cell in row:
                if cell.value is not None:
                    put(cell, cell.value)
        for i in range(1, auxiliary.max_column + 1):
            auxiliary.column_dimensions[get_column_letter(i)].width = 32 if i < 3 else 60
    output.parent.mkdir(parents=True, exist_ok=True); book.save(output); book.close()


def validate(root=ROOT):
    import workbooks
    root = Path(root)
    errors, summary, seen = [], [], set()
    try:
        rows = resources(root)
        for r in rows:
            try:
                if r["id"] in seen or r["axis"] not in AXES:
                    raise ValueError("重复资源ID或未知维度。")
                seen.add(r["id"])
                jp, xp = local(root, r["json"]), local(root, r["xlsx"])
                for name, path in (("json", jp), ("xlsx", xp)):
                    if sha(path) != r["sha256"][name]:
                        raise ValueError(name + " 哈希不符")
                data = read(jp)
                if data["resource"]["domain"] != r["domain"] or data["resource"]["axis"] != r["axis"]:
                    raise ValueError("领域或维度元数据不符。")
                leaves = data["leaves"]
                if not 1 <= len(leaves) <= 300 or len({x["code"] for x in leaves}) != len(leaves):
                    raise ValueError("条目数量或编码唯一性不合规。")
                modules = {}
                for item in leaves:
                    if any(not isinstance(item.get(k), str) or not item[k].strip() for k, _ in FIELDS):
                        raise ValueError("17列存在缺失值。")
                    if not item["positive_example"].startswith("【模拟】") or not item["negative_example"].startswith("【模拟】"):
                        raise ValueError("示例必须明确标为模拟。")
                    if item["code"].rpartition(".")[0] != item["level2_code"] or item["level2_code"].rpartition(".")[0] != item["level1_code"]:
                        raise ValueError("编码父子层级错误。")
                    if item["code"].endswith(".99") != (item["name"] == "其他"):
                        raise ValueError("其他编码与名称不符。")
                    modules.setdefault(item["level2_code"], []).append(item)
                if any(len(v) < 2 or sum(x["name"] == "其他" for x in v) != 1 for v in modules.values()):
                    raise ValueError("每个模块须有专属项及一个其他。")
                native = workbooks.load_taxonomy(xp)
                if native["leaf_count"] != len(leaves):
                    raise ValueError("原打标器读取数量不一致。")
                for item in leaves:
                    entry = native["entries"][item["code"]]
                    mapping = {"level1": "level1_name", "level2": "level2_name"}
                    if any(entry.get(mapping.get(k, k)) != item[k] for k, _ in FIELDS):
                        raise ValueError("Excel与JSON的17列不一致：" + item["code"])
                if r["axis"] == "overall_satisfaction_kei" and data["resource"].get("other_dimensions") != "create_from_project_evidence":
                    raise ValueError("KEI不得冒充全维度标签库。")
                summary.append({"id": r["id"], "domain": r["domain"], "axis": r["axis"], "source_items": len(data["source_items"]), "leaves": len(leaves)})
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append(r.get("id", "?") + ": " + str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(str(exc))
    return {"ok": not errors, "errors": errors, "resources": summary,
            "semantic_validation": "Definitions and simulated examples are editorial candidates, not measured KEI validity."}


def main():
    p = argparse.ArgumentParser(description=__doc__); p.add_argument("--root", type=Path, default=ROOT)
    sub = p.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list"); listing.add_argument("--domain"); listing.add_argument("--axis", choices=sorted(AXES))
    sub.add_parser("validate")
    exp = sub.add_parser("export"); exp.add_argument("resource_id"); exp.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    try:
        if args.command == "list":
            result = {"resources": resources(args.root, args.domain, args.axis)}
        elif args.command == "validate":
            result = validate(args.root)
        else:
            selected = [r for r in resources(args.root) if r["id"] == args.resource_id]
            if len(selected) != 1:
                raise ValueError("资源ID不存在或不唯一。")
            export_dictionary(read(local(args.root, selected[0]["json"])), args.output)
            result = {"ok": True, "output": str(args.output)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)); return 2


if __name__ == "__main__":
    raise SystemExit(main())

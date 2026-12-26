"""Offline journey-stage evaluation: prepare semantic coding, aggregate, render, validate.

Python standard library only. No model calls; labels come from mapped existing
columns or explicit AI/reviewer coding. Never infer labels from keywords.
"""
import argparse
import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import journey_tables

POLARITIES = {"正向": "positive", "正面": "positive", "正性": "positive", "positive": "positive",
              "负向": "negative", "负面": "negative", "负性": "negative", "negative": "negative",
              "中性": "neutral", "neutral": "neutral", "混合": "mixed", "mixed": "mixed"}
UNKNOWN = {"", "unknown", "未知", "待打标", "未说明", "pending"}
TRUE = {"是", "true", "1", "yes"}
FALSE = {"否", "false", "0", "no", ""}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def validate_config(config):
    if config.get("schema_version") != "journey-evaluation-config-v1":
        raise ValueError("配置版本应为 journey-evaluation-config-v1。")
    if not isinstance(config.get("source"), dict) or not config["source"].get("path"):
        raise ValueError("请选择数据文件。")
    if config.get("assignment_mode", "primary") not in {"primary", "multi"}:
        raise ValueError("阶段统计方式应为 primary 或 multi。")
    if config.get("weight_mode", "records") not in {"records", "column"}:
        raise ValueError("计数方式应为 records 或 column。")
    if type(config.get("include_review", False)) is not bool:
        raise ValueError("是否纳入待复核记录必须为布尔值。")
    threshold = config.get("small_sample_threshold", 5)
    if type(threshold) is not int or threshold < 1:
        raise ValueError("小样本阈值须为正整数，依据去重记录数判断。")
    stages = config.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("请定义至少一个旅程阶段。")
    ids, labels = set(), set()
    for s in stages:
        if not isinstance(s, dict) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", str(s.get("id", ""))):
            raise ValueError("阶段 ID 须以字母开头且只含字母、数字、下划线、短横线。")
        if any(not isinstance(s.get(k), str) or not s[k].strip() for k in ("label", "definition", "boundary")):
            raise ValueError("每个阶段须有名称、定义和边界。")
        if s["id"] in ids or s["label"] in labels:
            raise ValueError("阶段 ID 和名称不可重复。")
        ids.add(s["id"]); labels.add(s["label"])
    if ids & labels:
        raise ValueError("阶段名称不可与阶段 ID 混淆。")
    fields = config.get("fields", {})
    for key in ("id", "text"):
        if not fields.get(key):
            raise ValueError("请选择记录编号和原文字段。")
    if config.get("weight_mode") == "column" and not fields.get("weight"):
        raise ValueError("加权统计须明确选择声量字段。")
    return config


def load_config(path):
    config = validate_config(read(path))
    source = Path(config["source"]["path"]).expanduser()
    if not source.is_absolute():
        source = Path(path).resolve().parent / source
    config["source"]["path"] = str(source.resolve())
    return config


def values(config):
    """Return rows plus exact input hashes; ignore old workbook summary sheets."""
    path = Path(config["source"]["path"])
    original_hash = sha(path)
    if config.get("source_sha256") and config["source_sha256"] != original_hash:
        raise ValueError("数据已不同于弹窗确认版本，请重新确认。")
    dependencies = []
    if path.suffix.lower() == ".json":
        import validate_opinions
        checked = validate_opinions.validate(path)
        if checked["errors"]:
            raise ValueError("opinions.json 未通过仓库观点契约：" + str(checked["errors"][:3]))
        doc = read(path)
        source_analysis = (path.parent / doc["meta"]["source_analysis"]).resolve()
        dependencies.append((source_analysis, "source-analysis.json", sha(source_analysis)))
        rows = [(i, r) for i, r in enumerate(doc["opinions"])]
        kind = "opinions"
        if config.get("weight_mode", "records") != "records":
            raise ValueError("规范观点层按去重观点计数，不把一个来源的合并声量重复加到每个观点。")
    else:
        _, rows = journey_tables.table_rows(path, config["source"].get("sheet", "CSV"), config["source"].get("header_row", 1))
        kind = "table"
    if sha(path) != original_hash:
        raise ValueError("输入在读取期间发生变化，请重新选择。")
    return rows, kind, [(path, "source" + path.suffix.lower(), original_hash)] + dependencies


def normalize(config, source_rows, kind):
    fields = config["fields"]
    stages = {s["id"]: s["id"] for s in config["stages"]}
    stages.update({s["label"]: s["id"] for s in config["stages"]})
    records, seen, duplicates = [], {}, []
    def get(row, key):
        field = fields.get(key)
        if not field:
            return ""
        if field not in row:
            raise ValueError("所选字段不存在：" + field)
        return row[field] if row[field] is not None else ""
    def stage_list(raw):
        if raw in (None, ""):
            return []
        parts = raw if isinstance(raw, list) else re.split(r"[;；\n]+", str(raw))
        result = []
        for part in parts:
            part = str(part).strip()
            if part in UNKNOWN:
                continue
            if part not in stages:
                raise ValueError("存在未定义阶段：" + part + "；请补充阶段定义或修正映射。")
            if stages[part] not in result:
                result.append(stages[part])
        return result
    for rownum, row in source_rows:
        rid = str(get(row, "id")).strip()
        if not rid or rid == "[公式缺少缓存值]":
            raise ValueError("每条记录须有稳定且非空的编号；行/索引 " + str(rownum))
        text = str(get(row, "text"))
        rawpol = str(get(row, "polarity")).strip()
        if rawpol not in UNKNOWN and rawpol not in POLARITIES:
            raise ValueError(rid + " 的评价标签未识别：" + rawpol)
        rv = str(get(row, "review")).lower().strip()
        if rv not in TRUE | FALSE:
            raise ValueError(rid + " 的待复核值不明确：" + rv)
        weight = 1.0
        if config.get("weight_mode", "records") == "column":
            raw_weight = get(row, "weight")
            try:
                weight = float(raw_weight)
            except (TypeError, ValueError):
                raise ValueError(rid + " 的声量须为明确的正数，缺失值不能自动补 1。")
            if not math.isfinite(weight) or weight <= 0:
                raise ValueError(rid + " 的声量须为有限正数。")
        stage_ids = stage_list(get(row, "stage"))
        secondary = stage_list(get(row, "secondary_stage"))
        all_ids = list(dict.fromkeys(stage_ids + secondary))
        if config.get("assignment_mode", "primary") == "primary":
            if len(stage_ids) > 1:
                raise ValueError(rid + " 有多个主阶段，请明确主阶段或选择多阶段统计。")
            assigned = stage_ids
        else:
            assigned = all_ids
        reason = str(get(row, "rationale")) or "沿用所选数据的既有标签；本轮未重新语义打标。"
        record = {"id": rid, "source_key": str(get(row, "source_key")) or rid,
                  "evidence_role": row.get("evidence_role", "unknown") if kind == "opinions" else "unverified",
                  "source_row": rownum, "source_kind": kind, "text": text,
                  "text_kind": "opinion_quote" if kind == "opinions" else config.get("text_kind", "provided_text"),
                  "url": str(get(row, "url")), "stage_ids": assigned, "secondary_stage_ids": secondary,
                  "polarity": POLARITIES.get(rawpol, "unknown"), "weight": weight,
                  "needs_review": rv in TRUE, "rationale": reason,
                  "label_origin": "existing_columns", "status": "eligible" if text.strip() else "excluded",
                  "exclusion_reason": "" if text.strip() else "empty_text"}
        if kind == "opinions" and row.get("evidence_role") != "experience":
            record.update(status="excluded", exclusion_reason="non_experience_opinion")
        if rid in seen:
            previous = dict(seen[rid]); current = dict(record)
            previous.pop("source_row"); current.pop("source_row")
            if previous != current:
                raise ValueError("重复编号存在冲突，不能静默合并：" + rid)
            duplicates.append({"id": rid, "source_row": rownum, "reason": "identical_duplicate_id"})
            continue
        seen[rid] = record; records.append(record)
    return records, duplicates


def apply_coding(records, coding, config):
    if coding.get("schema_version") != "journey-coding-v1":
        raise ValueError("打标版本应为 journey-coding-v1。")
    if coding.get("config_sha256") != config["_config_sha256"] or coding.get("source_sha256") != config["_source_sha256"]:
        raise ValueError("打标文件对应的输入或配置已变化。")
    assignments = coding.get("assignments", [])
    indexed = {a["id"]: a for a in assignments}
    if len(indexed) != len(assignments) or set(indexed) != {r["id"] for r in records}:
        raise ValueError("打标结果须覆盖每条去重记录且不可重复或增加编号。")
    allowed = {s["id"] for s in config["stages"]}
    for r in records:
        a = indexed[r["id"]]
        if a.get("status") not in {"coded", "excluded", "unknown"}:
            raise ValueError(r["id"] + " 尚未完成处理。")
        if not isinstance(a.get("rationale"), str) or not a["rationale"].strip():
            raise ValueError("打标结果须说明理由。")
        ids = a.get("stage_ids")
        if not isinstance(ids, list) or any(s not in allowed for s in ids) or len(ids) != len(set(ids)):
            raise ValueError("打标包含未知或重复阶段。")
        if config.get("assignment_mode", "primary") == "primary" and len(ids) > 1:
            raise ValueError("主阶段模式不可分配多个主阶段。")
        polarity = a.get("polarity")
        if polarity not in {"positive", "negative", "neutral", "mixed", "unknown"}:
            raise ValueError("打标包含未知评价值。")
        if a["status"] == "coded" and (not ids or polarity == "unknown"):
            raise ValueError("coded 须有阶段和评价。")
        if type(a.get("needs_review")) is not bool:
            raise ValueError("打标须明确是否待复核。")
        basis = a.get("basis", "")
        if a["status"] == "coded" and (not isinstance(basis, str) or not basis or basis not in r["text"]):
            raise ValueError("打标依据须为该条所选原文的连续子串。")
        r.update(stage_ids=ids, polarity=polarity, rationale=a["rationale"], needs_review=a["needs_review"],
                 label_origin="semantic_coding", basis=basis,
                 status="excluded" if a["status"] == "excluded" else "eligible",
                 exclusion_reason=a["rationale"] if a["status"] == "excluded" else "")
        if r["source_kind"] == "opinions" and r.get("evidence_role") not in (None, "experience"):
            r.update(status="excluded", exclusion_reason="non_experience_opinion")
    return coding.get("stage_notes", {})


def aggregate(records, config, notes=None):
    notes = notes or {}
    valid_stages = {s["id"] for s in config["stages"]}
    if not set(notes) <= valid_stages:
        raise ValueError("阶段摘要引用了未定义阶段。")
    included = [r for r in records if r["status"] == "eligible" and (config.get("include_review", False) or not r["needs_review"])]
    included_ids = {r["id"] for r in included}
    excluded = [r for r in records if r["id"] not in included_ids]
    facts = {"schema_version": "journey-evaluation-facts-v1", "unit": "opinion" if records and records[0]["source_kind"] == "opinions" else "record",
             "weight_mode": config.get("weight_mode", "records"), "assignment_mode": config.get("assignment_mode", "primary"),
             "include_review": config.get("include_review", False), "record_count": len(records), "included_count": len(included),
             "excluded_count": len(excluded), "review_excluded_count": sum(r["needs_review"] and r["status"] == "eligible" for r in excluded),
             "unknown_stage_count": sum(not r["stage_ids"] for r in included),
             "unknown_polarity_count": sum(r["polarity"] == "unknown" for r in included), "stages": []}
    facts["unknown_stage_ids"] = [r["id"] for r in included if not r["stage_ids"]]
    facts["excluded_ids"] = [r["id"] for r in excluded]
    for s in config["stages"]:
        members = [r for r in included if s["id"] in r["stage_ids"]]
        valid = [r for r in members if r["polarity"] != "unknown"]
        weights = {p: sum(r["weight"] for r in members if r["polarity"] == p) for p in ("positive", "negative", "neutral", "mixed", "unknown")}
        denominator = sum(weights[p] for p in ("positive", "negative", "neutral", "mixed"))
        net = 100 * (weights["positive"] - weights["negative"]) / denominator if denominator else None
        entry = {**s, "record_count": len(members), "valid_record_count": len(valid), "total_weight": sum(weights.values()),
                 "denominator": denominator, **weights, "net_percent": net,
                 "small_sample": len(valid) < config.get("small_sample_threshold", 5),
                 "member_ids": [r["id"] for r in members], "denominator_ids": [r["id"] for r in valid],
                 "polarity_members": {p: [r["id"] for r in members if r["polarity"] == p] for p in weights}, "notes": {}}
        for p in ("positive", "negative", "neutral", "mixed"):
            entry[p + "_percent"] = weights[p] / denominator * 100 if denominator else None
        for key, values_ in notes.get(s["id"], {}).items():
            if key not in {"actions", "touchpoints", "frictions", "strengths"} or not isinstance(values_, list):
                raise ValueError("阶段摘要只支持行为、触点、痛点和优势的证据列表。")
            for note in values_:
                refs = note.get("record_ids")
                if not isinstance(note.get("text"), str) or not note["text"].strip() or not isinstance(refs, list) or not refs or not set(refs) <= set(entry["member_ids"]):
                    raise ValueError("阶段摘要须有本阶段已纳入记录作为依据。")
            entry["notes"][key] = values_
        facts["stages"].append(entry)
    return facts


def prepare(config_path, output):
    config = load_config(config_path)
    # Preparation deliberately permits unmapped stage/polarity fields.
    rows, kind, deps = values(config)
    records, duplicates = normalize(config, rows, kind)
    output = Path(output)
    if output.exists():
        raise ValueError("打标文件已存在，请另选路径。")
    result = {"schema_version": "journey-coding-v1", "config_sha256": sha(config_path), "source_sha256": deps[0][2],
              "stages": config["stages"], "stage_notes": {}, "assignments": []}
    for r in records:
        result["assignments"].append({"id": r["id"], "source_row": r["source_row"], "text": r["text"],
                                      "stage_ids": r["stage_ids"], "polarity": r["polarity"],
                                      "status": "pending", "needs_review": True, "rationale": "", "basis": ""})
    output.parent.mkdir(parents=True, exist_ok=True)
    dump(output, result)
    return {"status": "prepared", "records": len(records), "duplicates": len(duplicates), "output": str(output)}


def load_notes(path, config_hash, source_hash):
    value = read(path)
    if value.get("schema_version") != "journey-stage-notes-v1" or value.get("config_sha256") != config_hash or value.get("source_sha256") != source_hash:
        raise ValueError("阶段摘要的版本、配置或源文件哈希不符。")
    if not isinstance(value.get("notes"), dict):
        raise ValueError("阶段摘要应为按阶段 ID 组织的 notes 对象。")
    return value["notes"]


def analyze(config_path, output, coding_path=None, png_browser=None, notes_path=None):
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("输出目录已存在；请用新目录保留历史版本。")
    config = load_config(config_path)
    rows, kind, deps = values(config)
    records, duplicates = normalize(config, rows, kind)
    notes = {}
    if coding_path and notes_path:
        raise ValueError("编码和独立阶段摘要不可同时提供；请将摘要保留在编码文件的 stage_notes 中。")
    if coding_path:
        config["_config_sha256"] = sha(config_path); config["_source_sha256"] = deps[0][2]
        notes = apply_coding(records, read(coding_path), config)
        config.pop("_config_sha256"); config.pop("_source_sha256")
    elif not config["fields"].get("stage") or not config["fields"].get("polarity"):
        raise ValueError("缺少阶段或评价字段，请先 prepare，再由当前 AI 完成语义打标并通过 --coding 传入。")
    if notes_path:
        notes = load_notes(notes_path, sha(config_path), deps[0][2])
    facts = aggregate(records, config, notes)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".journey-build-", dir=output.parent))
    try:
        inputs = temporary / "input"; inputs.mkdir()
        hashes = {}
        for source, name, expected in deps:
            target = inputs / name; shutil.copyfile(source, target)
            if sha(target) != expected or sha(source) != expected:
                raise ValueError("输入在冻结时变化，请重新运行。")
            hashes["input/" + name] = expected
        shutil.copyfile(config_path, inputs / "confirmed-config.json")
        hashes["input/confirmed-config.json"] = sha(config_path)
        if coding_path:
            shutil.copyfile(coding_path, inputs / "journey-coding.json")
            hashes["input/journey-coding.json"] = sha(coding_path)
        if notes_path:
            shutil.copyfile(notes_path, inputs / "journey-notes.json")
            hashes["input/journey-notes.json"] = sha(notes_path)
        # The executable snapshot uses only portable relative paths.
        frozen_config = dict(config)
        frozen_config["source"] = {**config["source"], "path": "input/" + deps[0][1]}
        dump(temporary / "journey-config.json", frozen_config)
        with (temporary / "journey-records.jsonl").open("w", encoding="utf-8") as stream:
            for r in records:
                stream.write(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n")
        dump(temporary / "facts.json", facts)
        dump(temporary / "journey-evaluation.json", {"schema_version": "journey-evaluation-v1", "created_at": datetime.now(timezone.utc).isoformat(),
             "source_hashes": hashes, "config_sha256": sha(temporary / "journey-config.json"),
             "records_sha256": sha(temporary / "journey-records.jsonl"), "facts_sha256": sha(temporary / "facts.json"),
             "duplicates": duplicates, "notes": notes, "semantic_review_performed": False,
             "interpretation": "各阶段跨来源评价分布；不是同一用户的连续情绪变化。"})
        import journey_render
        journey_render.render(temporary, facts, records, frozen_config)
        if png_browser:
            journey_render.export_png(temporary, png_browser)
        manifest = read(temporary / "journey-evaluation.json")
        manifest["artifact_hashes"] = {name: sha(temporary / name) for name in ("report.html", "report-bindings.json", "journey-chart.svg", "journey-summary.csv", "journey-detail.xlsx")}
        if (temporary / "journey-chart.png").exists():
            manifest["artifact_hashes"]["journey-chart.png"] = sha(temporary / "journey-chart.png")
        dump(temporary / "journey-evaluation.json", manifest)
        checked = validate(temporary)
        if not checked["ok"]:
            raise ValueError("输出未通过复算：" + str(checked["errors"]))
        dump(temporary / "journey-validation.json", checked)
        temporary.rename(output)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"status": "completed", "output": str(output), "record_count": len(records), "included_count": facts["included_count"],
            "stage_net_percent": [s["net_percent"] for s in facts["stages"]], "validation": checked}


def validate(run):
    """Re-derive records from frozen input, then recompute all member sets and facts."""
    run = Path(run).resolve()
    errors = []
    try:
        meta = read(run / "journey-evaluation.json")
        if meta.get("schema_version") != "journey-evaluation-v1":
            raise ValueError("不支持的阶段评价契约。")
        def local(name):
            if not isinstance(name, str) or Path(name).is_absolute() or not (run / name).resolve().is_relative_to(run):
                raise ValueError("文件路径越界。")
            return run / name
        for name, expected in meta["source_hashes"].items():
            if sha(local(name)) != expected:
                errors.append("源文件哈希不符：" + name)
        required_artifacts = {"report.html", "report-bindings.json", "journey-chart.svg", "journey-summary.csv", "journey-detail.xlsx"}
        if not required_artifacts <= set(meta.get("artifact_hashes", {})):
            errors.append("缺少必要输出的快照哈希。")
        for name, expected in meta.get("artifact_hashes", {}).items():
            if sha(local(name)) != expected:
                errors.append("输出文件哈希不符：" + name)
        for name, key in (("journey-config.json", "config_sha256"), ("journey-records.jsonl", "records_sha256"), ("facts.json", "facts_sha256")):
            if sha(local(name)) != meta[key]:
                errors.append("冻结文件哈希不符：" + name)
        config = validate_config(read(run / "journey-config.json"))
        confirmed = read(run / "input/confirmed-config.json")
        confirmed["source"]["path"] = config["source"]["path"]
        if config != confirmed:
            errors.append("运行配置与已确认配置不一致。")
        source = local(config["source"]["path"])
        if source.suffix == ".json":
            doc = read(source); rows = list(enumerate(doc["opinions"])); kind = "opinions"
        else:
            _, rows = journey_tables.table_rows(source, config["source"].get("sheet", "CSV"), config["source"].get("header_row", 1)); kind = "table"
        expected_records, duplicates = normalize(config, rows, kind)
        coding = run / "input/journey-coding.json"
        notes = {}
        if coding.exists():
            config["_config_sha256"] = sha(run / "input/confirmed-config.json"); config["_source_sha256"] = sha(source)
            notes = apply_coding(expected_records, read(coding), config)
            config.pop("_config_sha256"); config.pop("_source_sha256")
        notes_path = run / "input/journey-notes.json"
        if notes_path.exists():
            if coding.exists():
                errors.append("不能同时存在语义编码和独立阶段摘要。")
            notes = load_notes(notes_path, sha(run / "input/confirmed-config.json"), sha(source))
        actual_records = [json.loads(l) for l in (run / "journey-records.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        if actual_records != expected_records or duplicates != meta["duplicates"] or notes != meta["notes"]:
            errors.append("逐条记录、去重或阶段摘要与冻结输入不一致。")
        actual_facts = read(run / "facts.json")
        recomputed = aggregate(expected_records, config, notes)
        if recomputed != actual_facts:
            errors.append("阶段成员、分母或净评价与逐条数据复算不一致。")
        import validate_report_bindings
        bindings = validate_report_bindings.validate(run)
        errors.extend(bindings["errors"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        errors.append(str(exc))
    return {"schema_version": "journey-evaluation-validation-v1", "ok": not errors, "errors": errors,
            "semantic_accuracy_verified": False, "visual_qa_verified": False,
            "warnings": ["只复算已有标签与静态报告绑定；不证明阶段划分、评价判断正确或样本有代表性。"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "analyze"):
        p = sub.add_parser(name); p.add_argument("--config", required=True, type=Path); p.add_argument("--output", required=True, type=Path)
        if name == "analyze":
            p.add_argument("--coding", type=Path); p.add_argument("--notes", type=Path)
            p.add_argument("--png-browser", help="可选：本机 Chrome/Chromium 可执行文件，用于 PNG 导出")
    p = sub.add_parser("validate"); p.add_argument("run", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.config, args.output)
        elif args.command == "analyze":
            result = analyze(args.config, args.output, args.coding, args.png_browser, args.notes)
        else:
            result = validate(args.run)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if result.get("ok", True) else 1
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"ok": False, "errors": [str(exc)]}, ensure_ascii=False)); return 2


if __name__ == "__main__":
    raise SystemExit(main())

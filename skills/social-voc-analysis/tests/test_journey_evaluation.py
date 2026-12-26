"""Journey evaluation regression; synthetic fixtures unless explicitly given a local workbook."""
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import journey_evaluation as j
import journey_tables as tables
import start_journey
import validate_report_bindings


def stages():
    return [{"id": "setup", "label": "准备", "definition": "准备环境", "boundary": "不含实际执行"},
            {"id": "use", "label": "执行", "definition": "执行任务", "boundary": "不含环境准备"},
            {"id": "finish", "label": "完成", "definition": "完成交付", "boundary": "不含执行中的调试"}]


class JourneyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.xlsx"
        self.rows = [["id", "text", "stage", "secondary", "polarity", "weight", "review"],
                     ["10000000000000000001", "安装很顺利", "准备", "", "正向", 2, "否"],
                     ["n1", "安装失败", "准备", "执行", "负向", 1, "否"],
                     ["n2", "速度尚可", "执行", "", "中性", 1, "是"],
                     ["n3", "一半方便一半麻烦", "执行", "", "混合", 1, "否"],
                     ["n4", "没有评价", "执行", "", "", 1, "否"],
                     ["n5", "阶段未说明", "", "", "正向", 1, "否"]]
        tables.write_xlsx(self.source, {"旧汇总": [["阶段", "错误旧数字"], ["准备", "999"]], "明细": self.rows})
        self.config = {"schema_version": "journey-evaluation-config-v1", "scope": "模拟测试材料",
                       "source": {"path": str(self.source), "sheet": "明细", "header_row": 1},
                       "fields": {"id": "id", "text": "text", "stage": "stage", "secondary_stage": "secondary", "polarity": "polarity", "weight": "weight", "review": "review"},
                       "stages": stages(), "weight_mode": "column", "assignment_mode": "primary", "include_review": False,
                       "small_sample_threshold": 3, "text_kind": "provided_text"}
        self.config_path = self.root / "confirmed.json"; j.dump(self.config_path, self.config)

    def run_analysis(self, name="run", coding=None):
        j.dump(self.config_path, self.config)
        out = self.root / name
        result = j.analyze(self.config_path, out, coding)
        self.assertTrue(result["validation"]["ok"], result)
        return out, j.read(out / "facts.json")

    def test_weighted_counts_unknown_and_empty_stage(self):
        out, facts = self.run_analysis()
        self.assertEqual(facts["record_count"], 6)
        self.assertEqual(facts["included_count"], 5)
        self.assertEqual(facts["unknown_stage_count"], 1)
        setup, use, finish = facts["stages"]
        self.assertEqual(setup["denominator"], 3)
        self.assertAlmostEqual(setup["net_percent"], 100 / 3)
        self.assertEqual(use["mixed"], 1)
        self.assertEqual(use["unknown"], 1)
        self.assertEqual(use["denominator"], 1)
        self.assertIsNone(finish["net_percent"])
        self.assertIn("无数据", (out / "journey-chart.svg").read_text())
        self.assertTrue(setup["small_sample"])
        self.assertTrue(validate_report_bindings.validate(out)["ok"])

    def test_include_review_and_unweighted(self):
        self.config.update(include_review=True, weight_mode="records")
        _, facts = self.run_analysis()
        self.assertEqual(facts["included_count"], 6)
        self.assertEqual(facts["stages"][0]["net_percent"], 0)
        self.assertEqual(facts["stages"][1]["denominator"], 2)

    def test_multiple_stages_explicitly_overlap(self):
        self.config["assignment_mode"] = "multi"
        _, facts = self.run_analysis()
        self.assertIn("n1", facts["stages"][0]["member_ids"])
        self.assertIn("n1", facts["stages"][1]["member_ids"])

    def test_invalid_missing_nonfinite_or_negative_weight_rejected(self):
        for weight in ("", "NaN", "inf", "-1", "0"):
            with self.subTest(weight=weight):
                rows = [(2, dict(zip(self.rows[0], self.rows[1])))]
                rows[0][1]["weight"] = weight
                with self.assertRaises(ValueError): j.normalize(self.config, rows, "table")

    def test_duplicate_id_deduplicates_only_identical_content(self):
        row = dict(zip(self.rows[0], self.rows[1]))
        records, dup = j.normalize(self.config, [(2, row), (3, row)], "table")
        self.assertEqual(len(records), 1); self.assertEqual(len(dup), 1)
        other = {**row, "polarity": "负向"}
        with self.assertRaises(ValueError): j.normalize(self.config, [(2, row), (3, other)], "table")

    def test_prepare_requires_actual_semantic_coding(self):
        self.config["fields"].update(stage="", polarity="")
        j.dump(self.config_path, self.config)
        coding = self.root / "coding.json"
        j.prepare(self.config_path, coding)
        draft = j.read(coding)
        self.assertTrue(all(a["status"] == "pending" for a in draft["assignments"]))
        with self.assertRaises(ValueError): self.run_analysis(coding=coding)
        for a in draft["assignments"]:
            a.update(status="coded", stage_ids=["use"], polarity="neutral", needs_review=False,
                     rationale="模拟标注，只用于验证流程", basis=a["text"])
        draft["stage_notes"] = {"use": {"actions": [{"text": "模拟任务行为", "record_ids": [draft["assignments"][0]["id"]]}]}}
        j.dump(coding, draft)
        out, facts = self.run_analysis(coding=coding)
        self.assertEqual(facts["stages"][1]["record_count"], 6)
        self.assertIn("模拟任务行为", (out / "report.html").read_text())

    def test_fabricated_coding_quote_rejected(self):
        coding = self.root / "coding.json"; j.prepare(self.config_path, coding)
        draft = j.read(coding)
        for a in draft["assignments"]:
            a.update(status="coded", stage_ids=["use"], polarity="positive", needs_review=False, rationale="模拟", basis="原文里没有这句话")
        j.dump(coding, draft)
        with self.assertRaises(ValueError): self.run_analysis(coding=coding)

    def test_stage_notes_keep_existing_labels_and_enforce_stage_membership(self):
        path = self.root / "notes.json"
        notes = {"schema_version": "journey-stage-notes-v1", "config_sha256": j.sha(self.config_path),
                 "source_sha256": j.sha(self.source),
                 "notes": {"setup": {"frictions": [{"text": "模拟：安装遇到困难", "record_ids": ["n1"]}]}}}
        j.dump(path, notes)
        out = self.root / "notes-run"
        j.analyze(self.config_path, out, notes_path=path)
        self.assertTrue(j.validate(out)["ok"])
        self.assertIn("模拟：安装遇到困难", (out / "report.html").read_text())
        records = [json.loads(l) for l in (out / "journey-records.jsonl").read_text().splitlines()]
        self.assertTrue(all(r["label_origin"] == "existing_columns" for r in records))
        notes["notes"]["setup"]["frictions"][0]["record_ids"] = ["n3"]
        j.dump(path, notes)
        with self.assertRaises(ValueError): j.analyze(self.config_path, self.root / "bad-notes", notes_path=path)

    def test_bad_stage_and_review_values_are_not_silently_unknown(self):
        row = dict(zip(self.rows[0], self.rows[1]))
        for key, value in (("stage", "未定义阶段"), ("review", "待定"), ("polarity", "非常棒")):
            with self.assertRaises(ValueError): j.normalize(self.config, [(2, {**row, key: value})], "table")

    def test_source_change_after_confirmation_rejected(self):
        self.config["source_sha256"] = "0" * 64
        with self.assertRaises(ValueError): self.run_analysis()

    def test_frozen_bundle_is_portable_and_inputs_untouched(self):
        before = j.sha(self.source)
        out, _ = self.run_analysis()
        import shutil
        moved = self.root / "moved"; shutil.copytree(out, moved)
        self.source.unlink()
        self.assertTrue(j.validate(moved)["ok"])
        self.assertEqual(j.sha(moved / "input/source.xlsx"), before)
        with self.assertRaises(ValueError): j.analyze(self.config_path, out)

    def test_tampering_facts_or_record_labels_is_detected_even_rehashed(self):
        for name in ("facts", "record"):
            out, _ = self.run_analysis(name=name)
            meta = j.read(out / "journey-evaluation.json")
            if name == "facts":
                facts = j.read(out / "facts.json"); facts["stages"][0]["net_percent"] = 99
                j.dump(out / "facts.json", facts); meta["facts_sha256"] = j.sha(out / "facts.json")
            else:
                p = out / "journey-records.jsonl"; p.write_text(p.read_text().replace('"polarity": "positive"', '"polarity": "negative"', 1))
                meta["records_sha256"] = j.sha(p)
            j.dump(out / "journey-evaluation.json", meta)
            self.assertFalse(j.validate(out)["ok"])

    def test_modified_csv_svg_and_html_fail_validation(self):
        for i, name in enumerate(("journey-summary.csv", "journey-chart.svg", "report.html")):
            out, _ = self.run_analysis(name="change-" + str(i))
            p = out / name; p.write_text(p.read_text(encoding="utf-8-sig") + "tampered", encoding="utf-8")
            self.assertFalse(j.validate(out)["ok"])

    def test_excel_long_ids_formula_strings_and_html_escaping(self):
        source = self.root / "escape.csv"
        source.write_text('id,text,stage,secondary,polarity,weight,review\n001234567890123456789,=HYPERLINK("x"),准备,,正向,1,否\nx,<script>alert(1)</script>,执行,,中性,1,否\n', encoding="utf-8")
        self.config["source"] = {"path": str(source), "sheet": "CSV", "header_row": 1}
        out, _ = self.run_analysis()
        sheets = tables.read_tables(out / "journey-detail.xlsx")
        self.assertEqual(sheets["打标明细"][1][0], "001234567890123456789")
        self.assertEqual(sheets["打标明细"][1][11], '=HYPERLINK("x")')
        with zipfile.ZipFile(out / "journey-detail.xlsx") as z:
            self.assertNotIn("<f>", z.read("xl/worksheets/sheet2.xml").decode())
        self.assertIn("&lt;script&gt;", (out / "report.html").read_text())

    def intake(self):
        uploads = self.root / "uploads"; uploads.mkdir()
        output = self.root / "receipt.json"
        intake = start_journey.Intake(output, uploads, [self.source], self.config)
        return intake, output

    def test_dialog_persists_confirmation_and_rejects_replay(self):
        intake, output = self.intake()
        token, _ = intake.present(); key = next(iter(intake.entries))
        intake.submit({"presentation_id": token, "source_id": key, "config": self.config})
        self.assertEqual(intake.status, "confirmed")
        self.assertEqual(j.read(output)["submitted_via"], "journey_dialog")
        with self.assertRaises(ValueError): intake.submit({"presentation_id": token})

    def test_cancel_timeout_invalid_token_and_changed_file_do_not_confirm(self):
        intake, output = self.intake()
        key = next(iter(intake.entries))
        with self.assertRaises(ValueError): intake.submit({"presentation_id": "fake", "source_id": key, "config": self.config})
        token, _ = intake.present()
        self.source.write_bytes(self.source.read_bytes() + b'changed')
        with self.assertRaises(ValueError): intake.submit({"presentation_id": token, "source_id": key, "config": self.config})
        intake.cancel(); self.assertFalse(output.exists())
        with self.assertRaises(ValueError): intake.present()

    def test_native_opinions_import_uses_existing_contract(self):
        from test_run_validation import opinion_fixture
        source = self.root / "native"; source.mkdir()
        doc = opinion_fixture(source)
        doc["opinions"][0]["journey_stage"] = "准备"
        j.dump(source / "opinions.json", doc)
        self.config["source"] = {"path": str(source / "opinions.json")}
        self.config["fields"] = {"id": "id", "text": "quote", "stage": "journey_stage", "polarity": "polarity", "source_key": "source_key"}
        self.config["weight_mode"] = "records"
        out, facts = self.run_analysis()
        self.assertEqual(facts["unit"], "opinion")
        self.assertEqual(facts["stages"][0]["denominator"], 1)
        self.assertTrue((out / "input/source-analysis.json").exists())
        doc["meta"]["source_sha256"] = "0" * 64; j.dump(source / "opinions.json", doc)
        with self.assertRaises(ValueError): self.run_analysis(name="invalid")

    def test_formal_run_checks_submodule_and_stale_opinion_input(self):
        from test_run_validation import opinion_fixture
        import validate_run
        native = self.root / "formal"; native.mkdir()
        doc = opinion_fixture(native)
        doc["opinions"][0]["journey_stage"] = "准备"
        j.dump(native / "opinions.json", doc)
        plan = j.read(native / "research-spec.json")
        plan["module_plan"] = [{"module": "journey_evaluation", "selected": True, "question_ids": ["Q1"],
                                "required_artifacts": ["journey-report/journey-evaluation.json"]}]
        plan["journey_evaluation_plan"] = {"run_dir": "journey-report"}
        j.dump(native / "research-spec.json", plan)
        self.config["source"] = {"path": str(native / "opinions.json")}
        self.config["fields"] = {"id": "id", "text": "quote", "stage": "journey_stage", "polarity": "polarity", "source_key": "source_key"}
        self.config["weight_mode"] = "records"
        j.dump(self.config_path, self.config)
        j.analyze(self.config_path, native / "journey-report")
        result = validate_run.validate(native)
        self.assertTrue(result["checks"]["journey_evaluation"]["ok"], result)
        doc["opinions"][0]["statement"] = "Revised statement"
        j.dump(native / "opinions.json", doc)
        result = validate_run.validate(native)
        self.assertFalse(result["checks"]["journey_evaluation"]["ok"])
        self.assertTrue(any("older opinion" in e for e in result["checks"]["journey_evaluation"]["errors"]))


@unittest.skipUnless(os.environ.get("JOURNEY_REAL_WORKBOOK"), "Set JOURNEY_REAL_WORKBOOK for local-only historical regression")
class HistoricalRegression(unittest.TestCase):
    def test_historical_133_records_150_weighted_voices(self):
        stages_ = ["环境搭建", "模型调用", "RAG/工具集成", "智能体构建", "调试评估", "部署交付"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            config = {"schema_version": "journey-evaluation-config-v1", "source": {"path": os.environ["JOURNEY_REAL_WORKBOOK"], "sheet": "打标明细", "header_row": 1},
                      "fields": {"id": "sample_id", "text": "content_zh", "stage": "主步骤", "secondary_stage": "次步骤", "polarity": "情绪极性", "weight": "merged_voice_count", "review": "需人工复核"},
                      "stages": [{"id": "s"+str(i), "label": name, "definition": "历史阶段定义沿用，仅作算术验证", "boundary": "历史标签不在本测试重新判断"} for i, name in enumerate(stages_)],
                      "weight_mode": "column", "include_review": True}
            j.dump(path / "config.json", config)
            result = j.analyze(path / "config.json", path / "run")
            facts = j.read(path / "run/facts.json")
            self.assertEqual(result["record_count"], 133)
            self.assertEqual([s["denominator"] for s in facts["stages"]], [36, 44, 4, 27, 37, 2])
            self.assertEqual(sum(s["denominator"] for s in facts["stages"]), 150)
            self.assertEqual([round(s["net_percent"]) for s in facts["stages"]], [-3, 23, 0, 67, 38, 0])
            self.assertTrue(j.validate(path / "run")["ok"])


if __name__ == "__main__":
    unittest.main()

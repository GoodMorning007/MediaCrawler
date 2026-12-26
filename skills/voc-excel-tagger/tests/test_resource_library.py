"""Bundled references and existing tagging workflow; only synthetic feedback."""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import resource_library as library
import start_intake
import tag_workbooks
import workbooks
from openpyxl import Workbook, load_workbook


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_all_twelve_read_in_original_tagger_and_match_seventeen_columns(self):
        result = library.validate()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["resources"]), 12)

    def test_kei_only_covers_satisfaction_and_preserves_134_source_items(self):
        kei = library.resources(axis="overall_satisfaction_kei")
        self.assertEqual(len(kei), 9)
        self.assertEqual(sum(r["source_item_count"] for r in kei), 134)
        for r in kei:
            doc = library.read(library.ROOT / r["json"])
            self.assertEqual(doc["resource"]["other_dimensions"], "create_from_project_evidence")
            originals = {x["source_id"] for x in doc["source_items"]}
            leaves = {x["source_id"] for x in doc["leaves"] if not x.get("generated_other")}
            self.assertEqual(originals, leaves)
            self.assertTrue(all("【模拟】" in x["positive_example"] for x in doc["leaves"]))

    def test_filter_by_domain_and_axis_never_combines_unrelated_axes(self):
        self.assertEqual(len(library.resources(domain="开发者", axis="overall_satisfaction_kei")), 1)
        self.assertEqual(len(library.resources(domain="计算一体机")), 3)
        self.assertEqual(library.resources(domain="开发者", axis="product_module"), [])
        self.assertEqual(library.resources(domain="不存在的领域"), [])

    def test_nps_nss_are_notes_not_labels_or_invented_scores(self):
        row = library.resources(domain="通用")[0]
        data = library.read(library.ROOT / row["json"])
        self.assertEqual(len(data["resource"]["measurement_notes"]), 2)
        self.assertTrue(any("NSS" in text and "待确认" in text for text in data["resource"]["measurement_notes"]))
        self.assertFalse(any("NPS" in x["name"] or "NSS" in x["name"] for x in data["leaves"]))

    def test_original_missing_terminal_details_are_not_invented_submetrics(self):
        row = library.resources(domain="终端")[0]
        data = library.read(library.ROOT / row["json"])
        missing = [x for x in data["source_items"] if not x["source_levels"][1]]
        self.assertEqual(len(missing), 2)
        for original in missing:
            leaf = next(x for x in data["leaves"] if x.get("source_id") == original["source_id"])
            self.assertEqual(leaf["name"], original["source_levels"][0])
            self.assertIn("源二级为空", original["note"])

    def test_compute_three_source_axes_and_unknown_boundary_preserved(self):
        rows = library.resources(domain="计算一体机")
        self.assertEqual({r["axis"]: r["source_item_count"] for r in rows}, {"product_module":8,"experience_dimension":5,"user_scene":6})
        for r in rows:
            data = library.read(library.ROOT / r["json"])
            self.assertIn("其他/无法判断", data["resource"]["original_enum"])
            self.assertTrue(any("待复核/未知" in x["rule"] for x in data["rules"]))

    def test_other_is_adaptation_not_a_source_kei_item(self):
        for r in library.resources():
            data = library.read(library.ROOT / r["json"])
            others = [x for x in data["leaves"] if x.get("generated_other")]
            self.assertTrue(others)
            for other in others:
                self.assertEqual(other["name"], "其他")
                self.assertTrue(other["code"].endswith(".99"))
                self.assertNotIn("source_id", other)
                self.assertIn("边界反例", other["positive_example"])

    def test_source_mapping_keeps_original_definitions(self):
        for domain in ("通用", "车"):
            data = library.read(library.ROOT / library.resources(domain=domain)[0]["json"])
            self.assertTrue(all(x["source_definition"] for x in data["source_items"]))
        car = library.read(library.ROOT / library.resources(domain="车")[0]["json"])
        self.assertTrue(any("定义近似" in x["note"] for x in car["source_items"]))

    def test_export_roundtrip_compatible_and_does_not_overwrite(self):
        r = library.resources(domain="ICT")[0]
        doc = library.read(library.ROOT / r["json"])
        path = self.folder / "roundtrip.xlsx"
        library.export_dictionary(doc, path)
        native = workbooks.load_taxonomy(path)
        self.assertEqual(native["leaf_count"], len(doc["leaves"]))
        with self.assertRaises(ValueError): library.export_dictionary(doc, path)

    def test_index_path_escape_and_modified_files_are_rejected(self):
        for path in ("../escape.json", str(self.folder / "absolute.json")):
            with self.assertRaises(ValueError): library.local(library.ROOT, path)
        root = self.folder / "copy"; shutil.copytree(library.ROOT, root)
        target = root / library.resources(root)[0]["json"]
        target.write_text(target.read_text() + " ")
        self.assertFalse(library.validate(root)["ok"])

    def test_original_card_prepare_and_export_work_with_builtin_dictionary(self):
        # This is an explicit test fixture, not a real user's confirmation.
        taxonomy = library.ROOT / library.resources(domain="开发者")[0]["xlsx"]
        source = self.folder / "synthetic.xlsx"
        book = Workbook(); sheet = book.active; sheet.title = "反馈"
        sheet.append(["记录ID", "原文"])
        sheet.append(["001234567890123456789", "【模拟反馈】SDK只给出未知错误，没有定位信息。"])
        sheet.append(["b", "【模拟反馈】文档步骤很完整，照着就能运行示例。"])
        sheet.append(["c", "【模拟反馈】不好说。"])
        book.save(source); book.close()
        uploads = self.folder / "uploads"; uploads.mkdir()
        receipt = self.folder / "test-receipt.json"
        intake = start_intake.Intake(receipt, uploads, [taxonomy], [source])
        token, _ = intake.present()
        tid = next(k for k, v in intake.entries.items() if v["role"] == "taxonomy")
        sid = next(k for k, v in intake.entries.items() if v["role"] == "data")
        table = intake.entries[sid]["tables"][0]
        text_col = next(x["id"] for x in table["columns"] if x["label"] == "原文")
        intake.submit({"presentation_id":token,"taxonomy_id":tid,"sources":[{"id":sid,"tables":[{"sheet":table["id"],"column_ids":[text_col]}]}]})
        prepared = self.folder / "prepared"
        tag_workbooks.prepare(SimpleNamespace(intake=receipt,output=prepared,allow_parent=False))
        entries = workbooks.load_taxonomy(taxonomy)["entries"]
        error_code = next(k for k, v in entries.items() if v["name"] == "报错提示有效性")
        docs_code = next(k for k, v in entries.items() if v["name"] == "资料有效性")
        results = self.folder / "results.jsonl"
        rows = [{"id":1,"status":"done","matches":[{"code":error_code,"evidence":"只给出未知错误，没有定位信息"}]},
                {"id":2,"status":"done","matches":[{"code":docs_code,"evidence":"文档步骤很完整，照着就能运行示例"}]},
                {"id":3,"status":"review","matches":[],"note":"没有明确评价对象，不将其强行标为其他。"}]
        results.write_text("".join(json.dumps(x,ensure_ascii=False)+"\n" for x in rows),encoding="utf-8")
        output = self.folder / "export"
        report = tag_workbooks.export(SimpleNamespace(intake=receipt,prepared=prepared,results=[results],output=output,allow_partial=False))
        self.assertEqual(report["source_records"], 3)
        self.assertEqual(report["counts"]["text"]["matched"], 2)
        self.assertEqual(report["counts"]["text"]["review"], 1)
        out = load_workbook(output / report["files"][0]["file"])
        self.assertEqual(out["反馈"].cell(2,1).value, "001234567890123456789")
        headers = {c.value:c.column for c in out["反馈"][1]}
        self.assertEqual(out["反馈"].cell(2,headers["维度相关性"]).value, 4)
        self.assertIn("报错提示有效性", out["反馈"].cell(2,headers["命中标签"]).value)
        out.close()


if __name__ == "__main__": unittest.main()

"""Small offline XLSX/CSV adapter; no spreadsheet engine or network required."""
import csv
import posixpath
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def column_number(name):
    value = 0
    for char in name:
        value = value * 26 + ord(char) - 64
    return value


def column_name(value):
    result = ""
    while value:
        value, tail = divmod(value - 1, 26)
        result = chr(65 + tail) + result
    return result


def _read_tables(path):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return {"CSV": list(csv.reader(stream))}
    if path.suffix.lower() != ".xlsx":
        raise ValueError("请选择 .xlsx、.csv，或规范的 opinions.json。")
    with zipfile.ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ["".join(node.itertext()) for node in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
        rels = {r.attrib["Id"]: r.attrib["Target"] for r in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))}
        tables = {}
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        for sheet in workbook.findall("s:sheets/s:sheet", NS):
            rid = sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]
            target = rels[rid]
            name = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
            root = ET.fromstring(archive.read(name))
            rows = []
            for node in root.findall("s:sheetData/s:row", NS):
                rownum = int(node.attrib["r"])
                while len(rows) < rownum:
                    rows.append([])
                row = rows[rownum - 1]
                for cell in node:
                    col = column_number(re.match(r"[A-Z]+", cell.attrib["r"])[0])
                    while len(row) < col:
                        row.append("")
                    value = cell.find("s:v", NS)
                    kind = cell.attrib.get("t")
                    if kind == "inlineStr":
                        value = "".join(t.text or "" for t in cell.findall(".//s:t", NS))
                    else:
                        value = value.text if value is not None else ""
                        if kind == "s":
                            value = strings[int(value)]
                    if cell.find("s:f", NS) is not None and value == "":
                        value = "[公式缺少缓存值]"
                    row[col - 1] = value
            tables[sheet.attrib["name"]] = rows
        return tables


def read_tables(path):
    try:
        return _read_tables(path)
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError("无法读取工作簿结构，请选择有效的 XLSX 文件。") from exc


def table_rows(path, sheet, header_row):
    tables = read_tables(path)
    if sheet not in tables:
        raise ValueError("工作表不存在：" + str(sheet))
    rows = tables[sheet]
    if type(header_row) is not int or not 1 <= header_row <= len(rows):
        raise ValueError("表头行无效。")
    headers = [str(v).strip() for v in rows[header_row - 1]]
    nonempty = [h for h in headers if h]
    if len(nonempty) != len(set(nonempty)):
        raise ValueError("表头存在重复列名，请先另存修正。")
    result = []
    for rownum, values in enumerate(rows[header_row:], header_row + 1):
        if any(str(v).strip() for v in values):
            result.append((rownum, {h: str(values[i]) if i < len(values) else "" for i, h in enumerate(headers) if h}))
    return headers, result


def inspect(path):
    result = []
    for name, rows in read_tables(path).items():
        if not rows:
            continue
        header = max(range(min(len(rows), 30)), key=lambda i: sum(bool(str(v).strip()) for v in rows[i]))
        result.append({"name": name, "header_row": header + 1,
                       "columns": [str(v).strip() for v in rows[header]],
                       "samples": rows[header + 1:header + 4],
                       "rows": sum(any(str(v).strip() for v in r) for r in rows[header + 1:])})
    return result


def write_xlsx(path, sheets):
    """Write values as literal strings, never formulas; full texts remain in JSONL."""
    ns = NS["s"]
    def xml(value):
        return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value)))
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as archive:
        types = ['<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>', '<Default Extension="xml" ContentType="application/xml"/>', '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>']
        workbook, relationships = [], []
        for i, (name, rows) in enumerate(sheets.items(), 1):
            types.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
            workbook.append(f'<sheet name="{xml(name)}" sheetId="{i}" r:id="rId{i}"/>')
            relationships.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
            rendered = []
            for j, row in enumerate(rows, 1):
                cells = []
                for k, value in enumerate(row, 1):
                    if value is None:
                        value = ""
                    content = str(value)
                    if len(content) > 32000:
                        content = content[:31900] + "\n[长文本见 journey-records.jsonl 中同一 ID 的原文]"
                    # A literal cell also preserves long IDs and CSV-like formula text.
                    cells.append(f'<c r="{column_name(k)}{j}" t="inlineStr"><is><t xml:space="preserve">{xml(content)}</t></is></c>')
                rendered.append(f'<row r="{j}">{"".join(cells)}</row>')
            archive.writestr(f"xl/worksheets/sheet{i}.xml", f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{ns}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" state="frozen"/></sheetView></sheetViews><sheetData>{"".join(rendered)}</sheetData></worksheet>')
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' + "".join(types) + '</Types>')
        archive.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>{"".join(workbook)}</sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(relationships) + '</Relationships>')

"""Open the existing two-step local-card workflow for journey evaluation."""
import argparse
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path

import journey_evaluation as evaluation
import journey_tables
from journey_http import event, handler_for

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def save_new(path, value):
    """Persist confirmation before acknowledging HTTP; never replace a prior run."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    try:
        if os.name == "nt":
            temporary.rename(path)
        else:
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class Intake:
    def __init__(self, output, uploads, paths, prefill=None):
        self.output = output
        self.uploads = uploads
        self.entries, self.paths, self.hashes = {}, {}, {}
        self.status, self.presentation = "waiting", None
        self.lock = threading.Lock()
        self.selected_upload = None
        self.prefill = dict(prefill or {})
        for path in dict.fromkeys(Path(p).expanduser().resolve() for p in paths):
            self.add(path)

    def ensure_waiting(self):
        if self.status != "waiting":
            raise ValueError("本轮配置已经结束。")

    def add(self, path):
        key = secrets.token_hex(12)
        entry = {"id": key, "name": path.name, "usable": False}
        try:
            before = evaluation.sha(path)
            if path.suffix.lower() == ".json":
                doc = evaluation.read(path)
                if doc.get("meta", {}).get("schema_version") != "opinions-v1" or not isinstance(doc.get("opinions"), list):
                    raise ValueError("JSON 输入须符合仓库 opinions-v1，不接受任意 JSON。")
                rows = doc["opinions"]
                columns = list(dict.fromkeys(k for row in rows for k in row))
                tables = [{"name": "opinions", "header_row": 1, "columns": columns, "rows": len(rows), "samples": rows[:3], "distinct": {}}]
            else:
                tables = journey_tables.inspect(path)
                for t in tables:
                    headers, rows = journey_tables.table_rows(path, t["name"], t["header_row"])
                    t["distinct"] = {h: list(dict.fromkeys(str(r.get(h, "")) for _, r in rows))[:100] for h in headers if h}
            if before != evaluation.sha(path):
                raise ValueError("文件在读取时变化。")
            entry.update(tables=tables, usable=bool(tables))
            self.hashes[key] = before
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            entry["error"] = str(exc)
        self.entries[key] = entry; self.paths[key] = path
        return entry

    def state(self):
        with self.lock:
            self.ensure_waiting()
            return {"entries": list(self.entries.values()), "prefill": self.prefill}

    def present(self):
        with self.lock:
            self.ensure_waiting()
            first = self.presentation is None
            self.presentation = secrets.token_urlsafe(24)
            return self.presentation, first

    def upload(self, role, name, stream, length):
        if role != "data" or Path(name).name != name or "\\" in name or Path(name).suffix.lower() not in {".xlsx", ".csv", ".json"}:
            raise ValueError("请选择有效的 .xlsx、.csv 或 opinions.json 文件。")
        if Path(name).suffix.lower() == ".json":
            raise ValueError("观点文件需要关联来源文件；请让 AI 客户端将本机已保存的 opinions.json 加入候选资料，再在卡片中选择。")
        if length > 128 * 1024 * 1024:
            raise ValueError("弹窗上传上限为128MB；更大的文件请通过 --source 预填本机路径。")
        folder = Path(tempfile.mkdtemp(dir=self.uploads))
        path = folder / name
        try:
            with path.open("xb") as target:
                while length:
                    chunk = stream.read(min(length, 1024 * 1024))
                    if not chunk:
                        raise ValueError("文件未上传完整。")
                    target.write(chunk); length -= len(chunk)
            with self.lock:
                self.ensure_waiting()
                return self.add(path)
        except BaseException:
            shutil.rmtree(folder)
            raise

    def submit(self, data):
        with self.lock:
            self.ensure_waiting()
            if not self.presentation or data.get("presentation_id") != self.presentation:
                raise ValueError("请在本轮弹窗中确认配置。")
            key = data.get("source_id")
            entry = self.entries.get(key)
            if not entry or not entry["usable"]:
                raise ValueError("请选择可用数据。")
            path = self.paths[key]
            if evaluation.sha(path) != self.hashes[key]:
                raise ValueError("数据文件已变化，请重新添加。")
            config = dict(data.get("config", {}))
            config["source"] = {**config.get("source", {}), "path": str(path)}
            table = next((t for t in entry["tables"] if t["name"] == config["source"].get("sheet")), None)
            if table is None:
                raise ValueError("请选择本轮数据的工作表。")
            for field in config.get("fields", {}).values():
                if field and field not in table["columns"]:
                    raise ValueError("所选字段不存在。")
            config["source"]["header_row"] = table["header_row"]
            config["source_sha256"] = self.hashes[key]
            config["submitted_via"] = "journey_dialog"
            evaluation.validate_config(config)
            save_new(self.output, config)
            self.selected_upload = path.parent
            self.status = "confirmed"

    def cancel(self):
        with self.lock:
            self.ensure_waiting(); self.status = "cancelled"

    def stop(self, status):
        with self.lock:
            if self.status == "waiting":
                self.status = status

    def cleanup(self):
        for p in self.uploads.iterdir():
            if p != self.selected_upload:
                shutil.rmtree(p)
        if not any(self.uploads.iterdir()):
            self.uploads.rmdir()


def run(args):
    output = args.output.expanduser().resolve()
    if output.exists():
        raise ValueError("本轮配置已存在，请另选输出路径。")
    output.parent.mkdir(parents=True, exist_ok=True)
    prefill = evaluation.read(args.prefill) if args.prefill else {}
    sources = list(args.source)
    if prefill.get("source", {}).get("path"):
        p = Path(prefill["source"]["path"]).expanduser()
        sources.append(p if p.is_absolute() else args.prefill.resolve().parent / p)
    uploads = Path(tempfile.mkdtemp(prefix="journey-inputs-", dir=output.parent))
    intake = Intake(output, uploads, sources, prefill)
    html = (ASSETS / "journey-intake.html").read_text(encoding="utf-8").replace("/* INLINE_DIALOG_CSS */", (ASSETS / "journey-dialog.css").read_text(encoding="utf-8")).encode("utf-8")
    prefix = "/" + secrets.token_urlsafe(24) + "/"
    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(intake, prefix, html)) as server:
            server.timeout = .15
            url = f"http://127.0.0.1:{server.server_port}{prefix}"
            event("waiting", url=url)
            if not args.no_browser:
                webbrowser.open(url)
            deadline = time.monotonic() + args.timeout
            while intake.status == "waiting" and time.monotonic() < deadline:
                server.handle_request()
            intake.stop("timeout")
    finally:
        intake.cleanup()
    event(intake.status, **({"output": str(output)} if intake.status == "confirmed" else {}))
    return 0 if intake.status == "confirmed" else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", action="append", type=Path, default=[])
    p.add_argument("--prefill", type=Path)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()
    if args.timeout < 1:
        p.error("等待时间须为正数。")
    try:
        return run(args)
    except KeyboardInterrupt:
        event("cancelled"); return 1
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr); return 2


if __name__ == "__main__":
    raise SystemExit(main())

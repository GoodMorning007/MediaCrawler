"""Local dialog transport reused from voc-excel-tagger; no external services."""
import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

def event(status, **payload):
    print(json.dumps({"status": status, **payload}, ensure_ascii=False), flush=True)

def handler_for(intake, prefix, html):
    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *args):
            pass

        def send_body(self, status, media_type, content):
            self.send_response(status)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(content)

        def reply(self, status, payload):
            self.send_body(status, "application/json; charset=utf-8",
                           json.dumps(payload, ensure_ascii=False).encode("utf-8"))

        def route(self):
            parsed = urlsplit(self.path)
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or not parsed.path.startswith(prefix):
                return None
            return parsed.path[len(prefix):]

        def do_GET(self):
            route = self.route()
            if route == "":
                self.send_body(200, "text/html; charset=utf-8", html)
            elif route == "state":
                try:
                    self.reply(200, intake.state())
                except ValueError as error:
                    self.reply(409, {"error": str(error)})
            else:
                self.reply(404, {"error": "弹窗地址无效。"})

        def do_POST(self):
            route = self.route()
            if route not in {"file", "present", "submit", "cancel"}:
                self.reply(404, {"error": "弹窗地址无效。"})
                return
            origin = f"http://127.0.0.1:{self.server.server_port}"
            media_type = "application/octet-stream" if route == "file" else "application/json"
            if (self.headers.get("Origin") != origin or self.headers.get("Sec-Fetch-Site") != "same-origin"
                    or self.headers.get("Sec-Fetch-Mode") not in ("cors", "same-origin")
                    or self.headers.get_content_type() != media_type):
                self.reply(403, {"error": "请在本机浏览器的旅程分析弹窗内操作。"})
                return
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if length < 1:
                    raise ValueError("未收到完整内容。")
                self.connection.settimeout(30)
                if route == "file":
                    params = parse_qs(urlsplit(self.path).query)
                    role = params.get("role", [""])[0]
                    name = params.get("name", [""])[0]
                    self.reply(200, {"entry": intake.upload(role, name, self.rfile, length)})
                    return
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("请提交有效的弹窗配置。")
                if route == "present":
                    token, first = intake.present()
                    self.reply(200, {"presentation_id": token})
                    if first:
                        event("presented")
                    return
                if route == "submit":
                    intake.submit(data)
                else:
                    intake.cancel()
                self.reply(200, {"ok": True})
            except ValueError as error:
                self.reply(400, {"error": str(error)})
            except FileExistsError:
                self.reply(409, {"error": "配置文件已存在，请为本轮使用新的路径。"})
            except (BrokenPipeError, ConnectionResetError):
                return
            except OSError:
                self.reply(500, {"error": "本机文件读写失败，请检查权限或存储空间。"})

    return Handler


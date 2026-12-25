"""Open a local configuration dialog, accept confirmation, then collect."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
from pathlib import Path
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory

from collect import load_config, preflight, run, redact, write_json

FORM = Path(__file__).resolve().parents[1] / "assets/configure.html"
TEMPLATE = FORM.with_name("config.example.json")


def defaults(prefill=None):
    config = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    end = datetime.now(timezone(timedelta(hours=8)))
    config.update(date_from=(end-timedelta(days=7)).isoformat(), date_to=end.isoformat(), research_object="", research_question="")
    for source in ("reddit", "github", "youtube"):
        config[source]["queries"] = []
    config["sources"] = ["reddit", "github", "youtube"]
    config["nvidia_forum"]["category_url"] = ""
    if prefill:
        incoming=json.loads(Path(prefill).read_text(encoding="utf-8-sig"))
        if not isinstance(incoming,dict): raise ValueError("预填配置须为 JSON 对象")
        import re
        if re.search(r'"[^"\n]*(?:token|secret|api[_-]?key|password|authorization|bearer)[^"\n]*"\s*:',json.dumps(incoming),re.I):
            raise ValueError("预填文件不能包含凭据，请通过环境变量提供")
        for key,value in incoming.items():
            if isinstance(value,dict) and isinstance(config.get(key),dict): config[key].update(value)
            else: config[key]=value
    return config


def validate_form(config):
    with TemporaryDirectory(prefix="overseas-form-") as temp:
        path=Path(temp)/"config.json"
        path.write_text(json.dumps(config,ensure_ascii=False),encoding="utf-8")
        return load_config(path)


def serve(config, output, *, timeout=600, open_browser=True, preserve_window=False):
    if output.exists(): raise FileExistsError("输出目录已存在，请使用新的运行目录")
    route="/"+secrets.token_urlsafe(24)+"/"
    state={"done":False,"config":None}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def respond(self,status,data,kind="application/json; charset=utf-8"):
            body=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
            self.send_response(status)
            for key,value in {"Content-Type":kind,"Content-Length":str(len(body)),"Cache-Control":"no-store","X-Frame-Options":"DENY","Referrer-Policy":"no-referrer"}.items():self.send_header(key,value)
            self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError):pass
        def do_GET(self):
            if self.path==route:self.respond(200,FORM.read_bytes(),"text/html; charset=utf-8")
            elif self.path==route+"prefill":self.respond(200,{"config":config,"readiness":preflight(config),"output":str(output),"prefilled":preserve_window})
            else:self.respond(404,{"error":"Not found"})
        def do_POST(self):
            if self.headers.get("Origin") not in (None,origin):self.respond(403,{"error":"Origin rejected"});return
            if self.path==route+"cancel":state["done"]=True;self.respond(200,{"ok":True});return
            if self.path!=route+"confirm":self.respond(404,{"error":"Not found"});return
            if self.headers.get_content_type()!="application/json":self.respond(415,{"error":"JSON required"});return
            try:
                length=int(self.headers.get("Content-Length",0))
                if not 0<length<=131072:raise ValueError("配置过大或为空")
                confirmed=validate_form(json.loads(self.rfile.read(length)))
                check=preflight(confirmed)
                if not check["ready"]:raise ValueError("本地运行条件不足，请根据下方依赖与凭据提示处理后重新打开")
                if output.exists():raise ValueError("输出目录已存在，请重新选择运行目录")
            except (ValueError,TypeError,KeyError,OSError) as exc:self.respond(400,{"error":redact(exc)});return
            try:
                output.mkdir(parents=True,exist_ok=False)
                write_json(output/"confirmed-config.json",confirmed)
                write_json(output/"manifest.json",{"status":"configured","run_id":output.name,"config":confirmed})
            except OSError as exc:self.respond(500,{"error":redact(exc)});return
            state.update(done=True,config=confirmed)
            self.respond(200,{"ok":True})
    class Server(HTTPServer):
        def get_request(self):
            connection,address=super().get_request();connection.settimeout(2);return connection,address
    with Server(("127.0.0.1",0),Handler) as server:
        server.timeout=.5
        origin=f"http://127.0.0.1:{server.server_port}"
        url=origin+route
        print(url,file=sys.stderr,flush=True)
        if open_browser:webbrowser.open(url,new=1)
        deadline=time.monotonic()+timeout
        while not state["done"] and time.monotonic()<deadline:server.handle_request()
    return state["config"]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--prefill",type=Path)
    parser.add_argument("--timeout",type=int,default=600)
    parser.add_argument("--no-open",action="store_true")
    parser.add_argument("--limit",type=int,help="Optional pilot topic/video limit")
    args=parser.parse_args()
    try:
        if args.timeout<1 or (args.limit is not None and args.limit<1):raise ValueError("等待时间和试采上限须为正数")
        config=serve(defaults(args.prefill),args.output.resolve(),timeout=args.timeout,open_browser=not args.no_open,preserve_window=bool(args.prefill))
        if config is None:print(json.dumps({"status":"cancelled"}));return 0
        manifest=run(config,args.output,args.limit,prepared=True)
        from report import build_report
        print(json.dumps(build_report(args.output),ensure_ascii=False,indent=2))
        return 2 if manifest["status"]=="partial" else 0
    except (ValueError,TypeError,KeyError,OSError) as exc:
        print(json.dumps({"ok":False,"error":redact(exc)},ensure_ascii=False));return 1
    except KeyboardInterrupt:return 130


if __name__=="__main__":sys.exit(main())

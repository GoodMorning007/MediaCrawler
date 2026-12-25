"""Offline regression tests. No live API credentials or network access required."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
import io
from email.message import Message
from unittest.mock import patch
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import collect
import collectors
import start

DATE = "2026-08-15T00:00:00Z"
OLD = "2026-07-01T00:00:00Z"
END = "2026-09-01T00:00:00Z"


def config():
    value = collect.load_config(ROOT / "assets/config.example.json")
    value["research_object"] = "Test product"
    value["research_question"] = "What problems are reported?"
    value["reddit"]["queries"] = ["Test product"]
    value["reddit"]["pilot_queries"] = ["Test product"]
    value["github"]["queries"] = ['"Test product" in:title,body is:issue']
    value["youtube"]["queries"] = ["Test product review"]
    return value


class Request:
    def __init__(self, value):
        self.value = value

    def execute(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class YouTube:
    def __init__(self):
        self.kind = None
        self.calls = []

    def search(self):
        self.kind = "search"
        return self

    def commentThreads(self):
        self.kind = "threads"
        return self

    def comments(self):
        self.kind = "replies"
        return self

    def list(self, **params):
        self.calls.append((self.kind, params))
        if self.kind == "search":
            video = "v2" if params.get("pageToken") else "v1"
            result = {"items": [{"id": {"videoId": video}, "snippet": {"title": "A title"}}]}
            if video == "v1":
                result["nextPageToken"] = "next"
            return Request(result)
        if self.kind == "threads":
            identifier = params["videoId"] + "-c"
            return Request({"items": [{"snippet": {"topLevelComment": {"id": identifier, "snippet": {
                "textDisplay": "A comment", "publishedAt": OLD, "likeCount": 2}}, "totalReplyCount": 1}}]})
        return Request({"items": [{"id": params["parentId"] + "-r", "snippet": {
            "textDisplay": "An in-window reply", "publishedAt": DATE, "likeCount": 3}}]})


def github_client():
    def comment(identifier, date):
        return SimpleNamespace(id=identifier, body="Comment", created_at=datetime.fromisoformat(date.replace("Z", "+00:00")),
                               updated_at=None, html_url="https://github.com/test/repo/issues/1#issuecomment-" + str(identifier),
                               user=SimpleNamespace(login="public-user"), author_association="NONE",
                               raw_data={"id": identifier, "body": "Comment", "created_at": date})
    issue = SimpleNamespace(id=111, title="Test product", body="Issue body", created_at=datetime.fromisoformat(DATE.replace("Z", "+00:00")),
                            updated_at=None, user=SimpleNamespace(login="public-user"), author_association="NONE", state="open",
                            html_url="https://github.com/test/repo/issues/1", comments=2, raw_data={"id":111,"body":"Issue body"})
    issue.get_comments = lambda: [comment(222, DATE), comment(333, END)]
    return SimpleNamespace(search_issues=lambda **kw: iter([issue]), close=lambda: None)


def fake_http(self, url, **kwargs):
    params = kwargs.get("params", {})
    if "/c/" in url:
        # An older thread with a new reply must still be visited.
        result = {"topic_list": {"topics": [{"id": 10, "created_at": OLD, "title": "Older thread"}] if params["page"] == 0 else []}}
    elif "/posts.json" in url:
        result = {"post_stream": {"posts": [{"id": 102, "post_number": 2, "created_at": DATE, "cooked": "<p>New reply</p>"}]}}
    elif "/t/" in url:
        result = {"title": "Older thread", "post_stream": {"stream": [101,102], "posts": [{"id":101, "post_number":1,"created_at":OLD,"cooked":"<p>Old post</p>"}]}}
    elif "/posts/search" in url:
        result = {"data": [{"id":"abc", "title":"Test product", "selftext":"Reddit post", "subreddit":"LocalLLaMA", "created_utc":1786752000, "num_comments":2,"score":-2}]}
    elif "/comments/tree" in url:
        result = {"data": [{"kind":"t1","data":{"id":"def","body":"Reddit comment","parent_id":"t3_abc","created_utc":1786752000,"score":4,
                   "replies":{"data":{"children":[{"kind":"t1","data":{"id":"ghi","body":"Nested reply","parent_id":"t1_def","created_utc":1786752000}}]}}}}]}
    else:
        raise AssertionError(url)
    return result, None


class CollectionTests(unittest.TestCase):
    def test_form_confirmation_automatically_runs_collection(self):
        value=config()
        with patch.object(sys,"argv",["start.py","unused-new-run","--no-open"]), patch.object(start,"serve",return_value=value), patch.object(start,"run",return_value={"status":"bounded_complete"}) as execute, patch("report.build_report",return_value={"status":"bounded_complete"}), patch("builtins.print"):
            self.assertEqual(start.main(),0)
            self.assertEqual(execute.call_args.args[0],value)

    def test_form_cancel_does_not_collect(self):
        with patch.object(sys,"argv",["start.py","unused-new-run","--no-open"]), patch.object(start,"serve",return_value=None), patch.object(start,"run") as execute, patch("builtins.print"):
            self.assertEqual(start.main(),0)
            execute.assert_not_called()

    def test_confirmation_is_persisted_before_http_acknowledgement(self):
        value=config()
        with tempfile.TemporaryDirectory() as temp:
            output=Path(temp)/"new-run"
            class Server:
                def __init__(self,address,handler):self.handler=handler;self.server_port=9999
                def __enter__(self):return self
                def __exit__(self,*args):pass
                def handle_request(self):
                    handler=object.__new__(self.handler)
                    handler.path='/fixed/confirm'
                    body=json.dumps(value).encode()
                    handler.rfile=io.BytesIO(body)
                    handler.headers=Message()
                    handler.headers['Origin']='http://127.0.0.1:9999'
                    handler.headers['Content-Type']='application/json'
                    handler.headers['Content-Length']=str(len(body))
                    def response(status,data,kind=None):
                        self_test.assertEqual(status,200)
                        self_test.assertEqual(json.loads((output/'manifest.json').read_text())['status'],'configured')
                        self_test.assertTrue((output/'confirmed-config.json').exists())
                    handler.respond=response
                    handler.do_POST()
            self_test=self
            with patch.object(start,'HTTPServer',Server),patch.object(start.secrets,'token_urlsafe',return_value='fixed'),patch.object(start,'preflight',return_value={'ready':True}),patch.object(sys,'stderr',io.StringIO()):
                confirmed=start.serve(value,output,open_browser=False)
            with patch.object(collectors.ApiClient,'get_json',fake_http),patch('github.Github',return_value=github_client()),patch('googleapiclient.discovery.build',return_value=YouTube()),patch.dict(os.environ,{'YOUTUBE_API_KEY':'test'}),patch.object(collectors.time,'sleep'):
                collect.run(confirmed,output,prepared=True)
            self.assertTrue((output/'采集结果.xlsx').exists())

    def test_workbook_can_be_regenerated_with_literal_ids_and_text(self):
        import report
        from openpyxl import load_workbook
        class One(collectors.RedditCollector):
            def collect(self):
                self.raw('single',{'id':'12345678901234567890','body':'=HYPERLINK("https://example.com")'})
                return [self.base_record(record_id='reddit_post_12345678901234567890',source_type='reddit_post',thread_id='reddit_post_12345678901234567890',text_original='=HYPERLINK("https://example.com")',created_at=DATE)]
        value=config();value['sources']=['reddit']
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)/'run'
            collect.run(value,directory,collector_classes={'reddit':One})
            before=(directory/'items.jsonl').read_bytes()
            report.build_report(directory)
            book=load_workbook(directory/'采集结果.xlsx')
            self.assertEqual(book.sheetnames,['采集概览','主帖','评论与回复','任务记录'])
            self.assertEqual(book['主帖']['B2'].value,'12345678901234567890')
            self.assertEqual(book['主帖']['F2'].data_type,'s')
            self.assertEqual(before,(directory/'items.jsonl').read_bytes())

    def test_retry_after_is_not_shortened(self):
        throttled = SimpleNamespace(status_code=429, headers={"Retry-After":"45"})
        success = SimpleNamespace(status_code=200, headers={}, content=b'{"ok": true}', raise_for_status=lambda: None)
        client = collectors.ApiClient(1)
        with patch.object(client.session, "get", side_effect=[throttled, success]), patch.object(collectors.time, "sleep") as sleep:
            self.assertTrue(client.get_json("https://example.com")[0]["ok"])
            self.assertEqual(sleep.call_args_list[0].args, (45,))

    def test_youtube_forbidden_is_reported(self):
        class Forbidden(Exception):
            resp = SimpleNamespace(status=403)
        class ForbiddenYouTube(YouTube):
            def list(self, **params):
                if self.kind == "threads":
                    return Request(Forbidden("Comments unavailable"))
                return super().list(**params)
        value=config();value["sources"]=["youtube"]
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,{"YOUTUBE_API_KEY":"test-key"}), patch("googleapiclient.discovery.build",return_value=ForbiddenYouTube()), patch.object(collectors.time,"sleep"):
            manifest=collect.run(value,Path(temp)/"run")
            self.assertEqual(manifest["status"],"partial")
            self.assertEqual(manifest["coverage"]["exported_units"],0)
            self.assertTrue(any("comments_forbidden" in w for w in manifest["sources"]["youtube"]["warnings"]))

    def test_config_rejects_bad_ranges_and_secrets(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"config.json"
            for update in ({"date_to":"2026-01-01T00:00:00Z"}, {"github_token":"secret"}, {"sources":["unsupported"]}, {"request_delay_seconds":float('nan')}):
                value = config(); value.update(update); path.write_text(json.dumps(value))
                with self.assertRaises(ValueError): collect.load_config(path)

    def test_time_boundary(self):
        self.assertFalse(collectors.in_window(END, collect.stamp(DATE), collect.stamp(END)))
        self.assertTrue(collectors.in_window(DATE, collect.stamp(DATE), collect.stamp(END)))

    def test_four_platform_package_and_import(self):
        youtube = YouTube()
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,{"YOUTUBE_API_KEY":"test-key"}), \
             patch.object(collectors.ApiClient,"get_json",fake_http), patch("github.Github",return_value=github_client()), \
             patch("googleapiclient.discovery.build",return_value=youtube), patch.object(collectors.time,"sleep"):
            directory = Path(temp)/"run"
            manifest = collect.run(config(),directory)
            self.assertEqual(manifest["status"],"bounded_complete")
            self.assertEqual(collect.validate_package(directory)["items"],8)
            rows=[json.loads(x) for x in (directory/"items.jsonl").read_text().splitlines()]
            self.assertEqual({x["platform"] for x in rows},set(collect.SOURCES))
            self.assertEqual(len([x for x in rows if x["platform"]=="youtube"]),2)
            self.assertEqual(len([x for x in youtube.calls if x[0]=="search"]),2)
            nested=next(x for x in rows if x["unit_id"]=="ghi")
            self.assertEqual((nested["unit_type"],nested["parent_unit_id"]),("reply","def"))
            reddit=next(x for x in rows if x["unit_id"]=="abc")
            self.assertEqual(reddit["unmapped_metrics"]["score"],-2)
            for x in rows:
                self.assertEqual(collect.pointer_read(directory,x["raw_ref"]),x["text"])
            # Opt-in integration test against the actual upstream files, without vendoring them.
            upstream=os.environ.get("VOC_UPSTREAM_SCRIPTS")
            if upstream:
                sys.path.insert(0,upstream)
                from prepare_analysis import prepare
                result=prepare(directory)
                self.assertEqual(len(result["evidence"]),8)
                self.assertTrue(all(x["status"]=="pending" for x in result["annotations"]))
                from prepare_coverage_review import prepare as prepare_review
                (directory/'analysis.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
                review=prepare_review(directory)
                self.assertEqual(review['sources'],8)
                self.assertTrue(review['all_pending'])
            with self.assertRaises(FileExistsError): collect.run(config(),directory)

    def test_partial_failure_preserves_captured_records_and_redacts(self):
        class Failed(collectors.RedditCollector):
            def collect(self):
                self.raw("before_failure",{"id":"abc","body":"kept before failure"})
                self.base_record(record_id="reddit_post_abc", source_type="reddit_post",thread_id="reddit_post_abc",text_original="kept before failure",created_at=DATE)
                raise RuntimeError("network https://example.com/?key=secret-value")
        value=config();value["sources"]=["reddit"]
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)/"run"
            manifest=collect.run(value,directory,collector_classes={"reddit":Failed})
            self.assertEqual(manifest["status"],"partial")
            self.assertEqual(manifest["coverage"]["exported_units"],1)
            self.assertNotIn("secret-value",(directory/"manifest.json").read_text())

    def test_validator_detects_modified_text(self):
        class One(collectors.RedditCollector):
            def collect(self):
                self.raw("single",{"id":"abc","body":"original"})
                return [self.base_record(record_id="reddit_post_abc",source_type="reddit_post",thread_id="reddit_post_abc",text_original="original",created_at=DATE)]
        value=config();value["sources"]=["reddit"]
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)/"run"
            collect.run(value,directory,collector_classes={"reddit":One})
            row=json.loads((directory/"items.jsonl").read_text());row["text"]="modified"
            (directory/"items.jsonl").write_text(json.dumps(row)+'\n')
            with self.assertRaisesRegex(ValueError,"Text does not match"):collect.validate_package(directory)


if __name__ == "__main__":
    unittest.main()

"""Adapted from the user-provided DGX Spark collection pipeline. See references/origin.md."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RAW = DATA / "raw"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def in_window(value: str | None, start: datetime, end: datetime) -> bool:
    parsed = parse_date(value)
    return bool(parsed and start <= parsed < end)


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value)[:120]


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    soup = BeautifulSoup(value, "html.parser")
    for node in soup.select("blockquote, aside.quote, script, style"):
        node.decompose()
    text = soup.get_text("\n")
    return clean_text(text)


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    value = html.unescape(str(value)).replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in value.splitlines():
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if re.fullmatch(r"[-=_*]{3,}", stripped):
            continue
        lines.append(stripped)
    value = "\n".join(lines)
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


class ApiClient:
    def __init__(self, delay: float = 0.35, headers: dict[str, str] | None = None):
        self.delay = delay
        self.timeout = 45
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "OverseasVOCCollector/1.0",
            "Accept": "application/json",
        })
        if headers:
            self.session.headers.update(headers)

    def get_json(self, url: str, **kwargs: Any) -> tuple[Any, requests.Response]:
        for attempt in range(5):
            response = self.session.get(url, timeout=self.timeout, **kwargs)
            if response.status_code == 429 or response.status_code >= 500:
                wait = int(response.headers.get("Retry-After", 2 ** attempt))
                time.sleep(wait)
                continue
            response.raise_for_status()
            time.sleep(self.delay)
            # Discourse occasionally omits an explicit charset; JSON is UTF-8 by
            # specification, so do not let requests guess a legacy encoding.
            return json.loads(response.content.decode("utf-8")), response
        response.raise_for_status()
        raise RuntimeError(f"Failed request: {url}")


class Collector:
    source = "unknown"

    def __init__(self, config: dict[str, Any], limit: int | None = None):
        self.config = config
        self.limit = limit
        self.start = parse_date(config["date_from"])
        self.end = parse_date(config["date_to"])
        assert self.start and self.end
        self.client = ApiClient(float(config.get("request_delay_seconds", 0.35)))
        self.client.timeout = config.get("request_timeout_seconds", 45)
        self.warnings: list[str] = []
        self.raw_dir = RAW / self.source / datetime.now().strftime("%Y%m%d_%H%M%S")
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def raw(self, name: str, payload: Any) -> None:
        write_json(self.raw_dir / f"{safe_name(name)}.json", payload)

    def base_record(self, **values: Any) -> dict[str, Any]:
        record = {
            "record_id": "",
            "source": self.source,
            "source_type": "user_comment",
            "product": self.config["research_object"],
            "product_variant": "unknown",
            "thread_id": None,
            "parent_id": None,
            "author": None,
            "author_role": "user",
            "thread_title": "",
            "title_original": "",
            "text_original": "",
            "created_at": None,
            "updated_at": None,
            "url": None,
            "score": None,
            "reply_count": None,
            "views": None,
            "issue_status": None,
            "collected_at": utc_now(),
        }
        record.update(values)
        return record


class NvidiaForumCollector(Collector):
    source = "nvidia_forum"

    def collect(self) -> list[dict[str, Any]]:
        settings = self.config["nvidia_forum"]
        topics: dict[int, dict[str, Any]] = {}
        max_pages = int(settings.get("max_pages", 40))
        max_topics = min(int(settings.get("max_topics", 400)), self.limit or 10**9)
        base_url = settings["category_url"]
        for page in range(max_pages):
            payload, _ = self.client.get_json(base_url, params={"page": page})
            self.raw(f"category_page_{page}", payload)
            page_topics = payload.get("topic_list", {}).get("topics", [])
            if not page_topics:
                break
            for topic in page_topics:
                created = topic.get("created_at")
                if parse_date(created) and parse_date(created) < self.end:
                    topics[int(topic["id"])] = topic
            if len(topics) >= max_topics:
                self.warnings.append("topic_cap_reached: discovery stopped at configured topic limit")
                break
        else:
            self.warnings.append("page_cap_reached: forum discovery may be incomplete")

        records: list[dict[str, Any]] = []
        for topic_id, summary in list(topics.items())[:max_topics]:
            payload, _ = self.client.get_json(f"https://forums.developer.nvidia.com/t/{topic_id}.json")
            self.raw(f"topic_{topic_id}", payload)
            stream_ids = payload.get("post_stream", {}).get("stream", [])
            posts = {int(p["id"]): p for p in payload.get("post_stream", {}).get("posts", [])}
            missing = [post_id for post_id in stream_ids if int(post_id) not in posts] if settings.get("include_comments", True) else []
            for offset in range(0, len(missing), 20):
                batch = missing[offset:offset + 20]
                params = [("post_ids[]", post_id) for post_id in batch]
                extra, _ = self.client.get_json(
                    f"https://forums.developer.nvidia.com/t/{topic_id}/posts.json", params=params
                )
                self.raw(f"topic_{topic_id}_posts_{offset}", extra)
                for post in extra.get("post_stream", {}).get("posts", []):
                    posts[int(post["id"])] = post

            if settings.get("include_comments", True) and len(posts) < len(stream_ids):
                self.warnings.append(f"missing_posts: topic {topic_id} returned incomplete stream")
            title = payload.get("title") or summary.get("title") or ""
            for post in sorted(posts.values(), key=lambda p: p.get("post_number", 0)):
                if not settings.get("include_comments", True) and post.get("post_number") != 1:
                    continue
                if not in_window(post.get("created_at"), self.start, self.end):
                    continue
                role = "platform_staff" if (
                    post.get("admin") or post.get("moderator") or
                    "nvidia" in str(post.get("primary_group_name", "")).lower()
                ) else "user"
                slug = payload.get("slug", "topic")
                url = f"https://forums.developer.nvidia.com/t/{slug}/{topic_id}/{post.get('post_number', 1)}"
                records.append(self.base_record(
                    record_id=f"nvidia_forum_post_{post['id']}",
                    source_type="forum_post" if post.get("post_number") == 1 else "forum_reply",
                    thread_id=f"nvidia_forum_topic_{topic_id}",
                    parent_id=None if post.get("post_number") == 1 else f"nvidia_forum_topic_{topic_id}",
                    author=post.get("username"), author_role=role,
                    thread_title=title,
                    title_original=title if post.get("post_number") == 1 else "",
                    text_original=html_to_text(post.get("cooked")),
                    created_at=post.get("created_at"), updated_at=post.get("updated_at"),
                    url=url, score=post.get("reads") or post.get("like_count"),
                    reply_count=summary.get("reply_count"), views=summary.get("views"),
                    issue_status="closed" if payload.get("closed") else "open",
                ))
        return records


class GitHubCollector(Collector):
    source = "github"

    def __init__(self, config: dict[str, Any], limit: int | None = None):
        super().__init__(config, limit)
        from github import Auth, Github

        token = os.getenv("GITHUB_TOKEN")
        auth = Auth.Token(token) if token else None
        self.github = Github(
            auth=auth,
            per_page=100,
            seconds_between_requests=float(config.get("request_delay_seconds", 0.35)),
            retry=2,
        )
        self.authenticated = bool(token)

    def collect(self) -> list[dict[str, Any]]:
        from github import GithubException, RateLimitExceededException

        settings = self.config["github"]
        cap = min(int(settings.get("max_issues", 120)), self.limit or 10**9)
        if not self.authenticated:
            cap = min(cap, 35)
        date_filter = f"created:{self.start.date().isoformat()}..{self.end.date().isoformat()}"
        issues: dict[int, dict[str, Any]] = {}
        for query in settings["queries"]:
            query_results = []
            try:
                for issue in self.github.search_issues(
                    query=f"{query} {date_filter}", sort="created", order="desc"
                ):
                    if getattr(issue, "pull_request", None):
                        continue
                    issues[int(issue.id)] = issue
                    query_results.append(issue.raw_data)
                    if len(issues) >= cap:
                        break
            except (RateLimitExceededException, GithubException) as exc:
                self.warnings.append(f"GitHub search stopped: {exc}")
            self.raw(f"search_{hashlib.sha1(query.encode()).hexdigest()[:8]}", query_results)
            if len(issues) >= cap or self.warnings:
                break

        if not issues and self.warnings:
            self.github.close()
            raise RuntimeError(self.warnings[-1])

        records: list[dict[str, Any]] = []
        for issue in list(issues.values())[:cap]:
            thread_id = f"github_issue_{issue.id}"
            records.append(self.base_record(
                record_id=thread_id, source_type="github_issue", thread_id=thread_id,
                author=issue.user.login if issue.user else None,
                author_role=(issue.author_association or "user").lower(),
                thread_title=issue.title or "",
                title_original=issue.title or "", text_original=clean_text(issue.body),
                created_at=issue.created_at.isoformat() if issue.created_at else None,
                updated_at=issue.updated_at.isoformat() if issue.updated_at else None,
                url=issue.html_url, score=None,
                reply_count=issue.comments, issue_status=issue.state,
            ))
            if not settings.get("include_comments", True) or not issue.comments:
                continue
            try:
                comments = list(issue.get_comments())
            except (RateLimitExceededException, GithubException) as exc:
                self.warnings.append(f"GitHub comments stopped at {issue.html_url}: {exc}")
                break
            self.raw(f"issue_{issue.id}_comments", [comment.raw_data for comment in comments])
            for comment in comments:
                if not in_window(comment.created_at.isoformat() if comment.created_at else None, self.start, self.end):
                    continue
                records.append(self.base_record(
                    record_id=f"github_comment_{comment.id}", source_type="github_comment",
                    thread_id=thread_id, parent_id=thread_id,
                    author=comment.user.login if comment.user else None,
                    author_role=(comment.author_association or "user").lower(),
                    thread_title=issue.title or "",
                    text_original=clean_text(comment.body),
                    created_at=comment.created_at.isoformat() if comment.created_at else None,
                    updated_at=comment.updated_at.isoformat() if comment.updated_at else None,
                    url=comment.html_url, score=None,
                    issue_status=issue.state,
                ))
        if len(issues) >= cap:
            self.warnings.append("issue_cap_reached: search coverage may be incomplete")
        self.github.close()
        return records


class RedditCollector(Collector):
    source = "reddit"

    def __init__(self, config: dict[str, Any], limit: int | None = None):
        super().__init__(config, limit)
        settings = config["reddit"]
        self.api_base = str(
            settings.get("arctic_shift_base_url", "https://arctic-shift.photon-reddit.com/api")
        ).rstrip("/")

    def collect(self) -> list[dict[str, Any]]:
        settings = self.config["reddit"]
        configured_query_cap = int(settings.get("max_posts_per_query", 100))
        per_query_cap = configured_query_cap
        if self.limit is not None:
            # A pilot still needs enough candidates to select threads that have
            # actual discussion instead of merely taking the newest N posts.
            per_query_cap = min(configured_query_cap, max(20, self.limit * 10))
        subreddits = list(settings["subreddits"])
        queries = list(settings["queries"])
        if self.limit is not None:
            subreddits = list(settings.get("pilot_subreddits", subreddits[:2]))
            queries = list(settings.get("pilot_queries", queries[:2]))
        posts: dict[str, dict[str, Any]] = {}
        for subreddit in subreddits:
            for query in queries:
                for post in self._search_posts(subreddit, query, per_query_cap):
                    post_id = str(post.get("id") or "").removeprefix("t3_")
                    created = self._epoch_iso(post.get("created_utc"))
                    if post_id and in_window(created, self.start, self.end):
                        posts[post_id] = post

        selected_posts = self._select_posts(
            posts,
            self.limit if self.limit is not None else int(settings.get("max_total_posts", 300)),
        )

        if len(selected_posts) < len(posts):
            self.warnings.append("post_cap_reached: not all discovered Reddit posts were selected")
        records: list[dict[str, Any]] = []
        for post_id, post in selected_posts:
            created = self._epoch_iso(post.get("created_utc"))
            thread_id = f"reddit_post_{post_id}"
            subreddit = str(post.get("subreddit") or "unknown")
            title = clean_text(post.get("title"))
            post_text = clean_text(post.get("selftext"))
            if not post_text or post_text.lower() in {"[deleted]", "[removed]"}:
                post_text = title
            post_url = f"https://www.reddit.com/r/{quote(subreddit)}/comments/{post_id}/"
            records.append(self.base_record(
                record_id=thread_id, source_type="reddit_post", thread_id=thread_id,
                author=post.get("author"), title_original=title,
                thread_title=title,
                text_original=post_text, created_at=created,
                url=post_url, score=post.get("score"),
                reply_count=post.get("num_comments"), community=f"r/{subreddit}",
                archive_source="arctic_shift",
            ))
            if not settings.get("include_comments", True) or not post.get("num_comments"):
                continue
            comments = self._comment_tree(
                post_id, int(settings.get("max_comments_per_thread", 1000))
            )
            for comment in comments:
                comment_id = str(comment.get("id") or "").removeprefix("t1_")
                if not comment_id:
                    continue
                created_comment = self._epoch_iso(comment.get("created_utc"))
                if not in_window(created_comment, self.start, self.end):
                    continue
                body = clean_text(comment.get("body"))
                if not body or body.lower() in {"[deleted]", "[removed]"}:
                    continue
                parent_id = self._parent_record_id(comment.get("parent_id"), thread_id)
                records.append(self.base_record(
                    record_id=f"reddit_comment_{comment_id}", source_type="reddit_comment",
                    thread_id=thread_id, parent_id=parent_id,
                    author=comment.get("author"), thread_title=title,
                    text_original=body, created_at=created_comment,
                    updated_at=self._epoch_iso(comment.get("edited")) if isinstance(comment.get("edited"), (int, float)) else None,
                    url=f"{post_url}_/{comment_id}/", score=comment.get("score"),
                    reply_count=comment.get("_direct_reply_count", 0),
                    community=f"r/{subreddit}", archive_source="arctic_shift",
                    reply_depth=comment.get("_depth", 0),
                ))
        return records

    @staticmethod
    def _epoch_iso(value: Any) -> str | None:
        if value in (None, "", False):
            return None
        try:
            return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            return None

    @staticmethod
    def _parent_record_id(value: Any, thread_id: str) -> str:
        parent = str(value or "")
        if parent.startswith("t1_"):
            return f"reddit_comment_{parent[3:]}"
        return thread_id

    @staticmethod
    def _flatten_comment_nodes(nodes: list[dict[str, Any]], depth: int = 0) -> list[dict[str, Any]]:
        flattened: list[dict[str, Any]] = []
        for node in nodes:
            if node.get("kind") != "t1" or not isinstance(node.get("data"), dict):
                continue
            data = dict(node["data"])
            replies = data.get("replies")
            children = []
            if isinstance(replies, dict):
                children = replies.get("data", {}).get("children", []) or []
            data.pop("replies", None)
            data["_depth"] = depth
            data["_direct_reply_count"] = sum(
                child.get("kind") == "t1" for child in children if isinstance(child, dict)
            )
            flattened.append(data)
            flattened.extend(RedditCollector._flatten_comment_nodes(children, depth + 1))
        return flattened

    def _search_posts(self, subreddit: str, query: str, cap: int) -> list[dict[str, Any]]:
        if cap <= 0:
            return []
        normalized_query = str(query).strip().strip('"')
        digest = hashlib.sha1(normalized_query.encode()).hexdigest()[:8]
        params = {
            "subreddit": subreddit,
            "title": normalized_query,
            "after": self.start.date().isoformat(),
            "before": self.end.date().isoformat(),
            "limit": min(cap, 100),
            "sort": "desc",
            "fields": "id,title,selftext,author,subreddit,created_utc,score,num_comments,url",
        }
        try:
            payload, _ = self.client.get_json(f"{self.api_base}/posts/search", params=params)
            self.raw(f"search_{subreddit}_{digest}", payload)
            rows = list(payload.get("data") or [])
            if len(rows) >= min(cap, 100):
                self.warnings.append("query_cap_reached: Arctic Shift search is bounded and not paginated")
            return rows[:cap]
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status != 422:
                self.warnings.append(f"Arctic Shift search failed for r/{subreddit} {normalized_query!r}: {exc}")
                return []
            if self.limit is not None:
                self.warnings.append(
                    f"Arctic Shift search timed out for r/{subreddit} {normalized_query!r}; "
                    "retried over the two most recent 31-day slices"
                )
                return self._search_posts_by_slices(
                    subreddit, normalized_query, cap, digest, max_slices=2
                )
            self.warnings.append(
                f"Arctic Shift broad search timed out for r/{subreddit} {normalized_query!r}; "
                "retried over recent 31-day slices"
            )
            return self._search_posts_by_slices(
                subreddit,
                normalized_query,
                cap,
                digest,
                max_slices=int(self.config["reddit"].get("timeout_retry_slices", 2)),
            )

    def _search_posts_by_slices(
        self, subreddit: str, query: str, cap: int, digest: str,
        max_slices: int | None = None,
    ) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        chunk_end = self.end
        slice_number = 0
        while (
            chunk_end > self.start
            and len(found) < cap
            and (max_slices is None or slice_number < max_slices)
        ):
            chunk_start = max(self.start, chunk_end - timedelta(days=31))
            params = {
                "subreddit": subreddit,
                "title": query,
                "after": chunk_start.isoformat().replace("+00:00", "Z"),
                "before": chunk_end.isoformat().replace("+00:00", "Z"),
                "limit": min(cap - len(found), 100),
                "sort": "desc",
                "fields": "id,title,selftext,author,subreddit,created_utc,score,num_comments,url",
            }
            try:
                payload, _ = self.client.get_json(f"{self.api_base}/posts/search", params=params)
                self.raw(f"search_{subreddit}_{digest}_slice_{slice_number}", payload)
                for post in payload.get("data") or []:
                    post_id = str(post.get("id") or "").removeprefix("t3_")
                    if post_id:
                        found[post_id] = post
            except requests.HTTPError as exc:
                self.warnings.append(
                    f"Arctic Shift slice failed for r/{subreddit} {query!r} "
                    f"({chunk_start.date()}..{chunk_end.date()}): {exc}"
                )
            chunk_end = chunk_start
            slice_number += 1
        return list(found.values())[:cap]

    @staticmethod
    def _select_posts(
        posts: dict[str, dict[str, Any]], cap: int
    ) -> list[tuple[str, dict[str, Any]]]:
        grouped: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for post_id, post in posts.items():
            grouped[str(post.get("subreddit") or "unknown").lower()].append((post_id, post))
        for group in grouped.values():
            group.sort(
                key=lambda item: (
                    item[1].get("num_comments") or 0,
                    item[1].get("score") or 0,
                    item[1].get("created_utc") or 0,
                ),
                reverse=True,
            )
        selected: list[tuple[str, dict[str, Any]]] = []
        while len(selected) < cap and any(grouped.values()):
            for subreddit in sorted(grouped):
                if grouped[subreddit] and len(selected) < cap:
                    selected.append(grouped[subreddit].pop(0))
        return selected

    def _comment_tree(self, post_id: str, limit: int) -> list[dict[str, Any]]:
        try:
            payload, _ = self.client.get_json(
                f"{self.api_base}/comments/tree",
                params={"link_id": post_id, "limit": limit},
            )
            self.raw(f"comments_{post_id}", payload)
            rows = self._flatten_comment_nodes(payload.get("data") or [])
            if len(rows) >= limit:
                self.warnings.append("comment_cap_reached: Reddit comment tree may be incomplete")
            return rows
        except requests.HTTPError as exc:
            self.warnings.append(f"Arctic Shift comments failed for {post_id}: {exc}")
            return []


class YouTubeCollector(Collector):
    source = "youtube"

    def __init__(self, config: dict[str, Any], limit: int | None = None):
        super().__init__(config, limit)
        from googleapiclient.discovery import build

        self.key = os.getenv("YOUTUBE_API_KEY")
        if not self.key:
            raise RuntimeError("YouTube requires YOUTUBE_API_KEY")
        self.youtube = build("youtube", "v3", developerKey=self.key, cache_discovery=False)

    def collect(self) -> list[dict[str, Any]]:
        settings = self.config["youtube"]
        cap = min(int(settings.get("max_videos_per_query", 25)), self.limit or 10**9)
        video_ids: dict[str, dict[str, Any]] = {}
        for query in settings["queries"]:
            page_token = None
            selected = 0
            for page in range(settings.get("max_search_pages", 2)):
                params = dict(part="snippet", q=query, type="video", order="relevance",
                    publishedAfter=self.start.isoformat().replace("+00:00", "Z"),
                    publishedBefore=self.end.isoformat().replace("+00:00", "Z"),
                    maxResults=min(cap - selected, 50))
                if page_token:
                    params["pageToken"] = page_token
                time.sleep(self.client.delay)
                payload = self.youtube.search().list(**params).execute()
                self.raw(f"search_{hashlib.sha1(query.encode()).hexdigest()[:8]}_{page}", payload)
                for item in payload.get("items", []):
                    video_ids[item["id"]["videoId"]] = item.get("snippet", {})
                    selected += 1
                page_token = payload.get("nextPageToken")
                if not page_token:
                    break
                if selected >= cap:
                    self.warnings.append("video_cap_reached: more search results are available")
                    break
            else:
                if page_token:
                    self.warnings.append("search_page_cap_reached: more videos may be available")

        records: list[dict[str, Any]] = []
        for video_id, video in video_ids.items():
            page_token = None
            for page in range(int(settings.get("max_comment_pages", 20))):
                params = {
                    "part": "snippet,replies", "videoId": video_id,
                    "maxResults": 100, "textFormat": "plainText", "order": "relevance",
                }
                if page_token:
                    params["pageToken"] = page_token
                try:
                    time.sleep(self.client.delay)
                    payload = self.youtube.commentThreads().list(**params).execute()
                except Exception as exc:
                    status = getattr(getattr(exc, "resp", None), "status", None)
                    if status == 403:
                        self.warnings.append(f"comments_forbidden: video {video_id}; inspect project permissions, quota or disabled comments")
                        break
                    raise
                self.raw(f"comments_{video_id}_{page}", payload)
                for item in payload.get("items", []):
                    top = item["snippet"]["topLevelComment"]["snippet"]
                    comment_id = item["snippet"]["topLevelComment"]["id"]
                    if not in_window(top.get("publishedAt"), self.start, self.end):
                        # Replies can be in-window even when the parent is old.
                        if settings.get("include_replies", True):
                            records.extend(self._collect_replies(video_id, comment_id, f"youtube_video_{video_id}", video.get("title", "")))
                        continue
                    thread_id = f"youtube_video_{video_id}"
                    records.append(self.base_record(
                        record_id=f"youtube_comment_{comment_id}", source_type="youtube_comment",
                        thread_id=thread_id, author=top.get("authorChannelId", {}).get("value"),
                        title_original=video.get("title", ""), text_original=clean_text(top.get("textDisplay")),
                        thread_title=video.get("title", ""),
                        created_at=top.get("publishedAt"), updated_at=top.get("updatedAt"),
                        url=f"https://www.youtube.com/watch?v={video_id}&lc={comment_id}", score=top.get("likeCount"),
                        reply_count=item["snippet"].get("totalReplyCount"),
                    ))
                    if settings.get("include_replies", True):
                        records.extend(self._collect_replies(
                            video_id, comment_id, thread_id, video.get("title", "")
                        ))
                page_token = payload.get("nextPageToken")
                if not page_token:
                    break
            else:
                if page_token:
                    self.warnings.append(f"comment_page_cap_reached: video {video_id}")
        return records

    def _collect_replies(
        self, video_id: str, parent_id: str, thread_id: str, thread_title: str
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        page_token = None
        page = 0
        while page < self.config["youtube"].get("max_reply_pages", 20):
            params = {"part": "snippet", "parentId": parent_id, "maxResults": 100, "textFormat": "plainText"}
            if page_token:
                params["pageToken"] = page_token
            time.sleep(self.client.delay)
            payload = self.youtube.comments().list(**params).execute()
            self.raw(f"replies_{video_id}_{parent_id}_{page}", payload)
            for item in payload.get("items", []):
                snippet = item["snippet"]
                if not in_window(snippet.get("publishedAt"), self.start, self.end):
                    continue
                records.append(self.base_record(
                    record_id=f"youtube_comment_{item['id']}", source_type="youtube_reply",
                    thread_id=thread_id, parent_id=f"youtube_comment_{parent_id}",
                    author=snippet.get("authorChannelId", {}).get("value"),
                    thread_title=thread_title,
                    text_original=clean_text(snippet.get("textDisplay")),
                    created_at=snippet.get("publishedAt"), updated_at=snippet.get("updatedAt"),
                    url=f"https://www.youtube.com/watch?v={video_id}&lc={item['id']}", score=snippet.get("likeCount"),
                ))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
            page += 1
        else:
            self.warnings.append(f"reply_page_cap_reached: comment {parent_id}")
        return records


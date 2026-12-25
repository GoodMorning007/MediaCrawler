"""Collect four platforms into a local package for social-voc-analysis.

All collection happens only with the run command. preflight and validate are offline.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import uuid4

SOURCES = ("nvidia_forum", "reddit", "github", "youtube")


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def stamp(value):
    if not isinstance(value, str):
        raise ValueError("Dates must be timezone-aware ISO strings")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("Date timezone is required")
    return result.astimezone(timezone.utc)


def positive(obj, key):
    value = obj.get(key)
    if type(value) is not int or not 1 <= value <= 100000:
        raise ValueError(f"{key} must be an integer from 1 to 100000")


def strings(obj, key):
    values = obj.get(key)
    if not isinstance(values, list) or not values or any(not isinstance(x, str) or not x.strip() for x in values):
        raise ValueError(f"{key} must be a non-empty list of non-empty strings")


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if re.search(r'"[^"\n]*(?:token|secret|api[_-]?key|password|authorization|bearer)[^"\n]*"\s*:', json.dumps(config), re.I):
        raise ValueError("Store credentials in environment variables, not configuration")
    for key in ("research_object", "research_question"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"{key} is required")
    if stamp(config["date_from"]) >= stamp(config["date_to"]):
        raise ValueError("date_from must precede date_to; window is [start, end)")
    strings(config, "sources")
    if len(set(config["sources"])) != len(config["sources"]) or set(config["sources"]) - set(SOURCES):
        raise ValueError("sources contains unsupported or duplicate platforms")
    for key in ("request_delay_seconds", "request_timeout_seconds"):
        value = config.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be positive and finite")
    for source in config["sources"]:
        settings = config.get(source)
        if not isinstance(settings, dict):
            raise ValueError(f"Missing {source} configuration")
        if source == "nvidia_forum":
            url = urlsplit(settings.get("category_url", ""))
            if url.scheme != "https" or url.netloc != "forums.developer.nvidia.com" or not url.path.endswith(".json"):
                raise ValueError("NVIDIA category_url must be a public HTTPS .json category on forums.developer.nvidia.com")
            for key in ("max_pages", "max_topics"):
                positive(settings, key)
        else:
            strings(settings, "queries")
        if source == "reddit":
            strings(settings, "subreddits")
            if any(not re.fullmatch(r"[A-Za-z0-9_]+", x) for x in settings["subreddits"]):
                raise ValueError("Use subreddit names without r/ or URL")
            settings["provider"] = "arctic_shift"
            settings["arctic_shift_base_url"] = "https://arctic-shift.photon-reddit.com/api"
            for key in ("max_posts_per_query", "max_total_posts", "max_comments_per_thread", "timeout_retry_slices"):
                positive(settings, key)
            if settings["max_posts_per_query"] > 100:
                raise ValueError("This Arctic Shift adapter supports at most 100 candidates per community/query")
            settings["pilot_subreddits"] = settings["subreddits"][:2]
            settings["pilot_queries"] = settings["queries"][:2]
        if source == "github":
            positive(settings, "max_issues")
            if any(not re.search(r"\bis:issue\b", q) for q in settings["queries"]):
                raise ValueError("GitHub queries must explicitly include is:issue")
        if source == "youtube":
            for key in ("max_videos_per_query", "max_search_pages", "max_comment_pages", "max_reply_pages"):
                positive(settings, key)
        for key in ("include_comments", "include_replies"):
            if key in settings and type(settings[key]) is not bool:
                raise ValueError(f"{source}.{key} must be true or false")
    return config


def preflight(config):
    checks = {"requests": bool(importlib.util.find_spec("requests")),
              "beautifulsoup4": bool(importlib.util.find_spec("bs4")),
              "openpyxl": bool(importlib.util.find_spec("openpyxl"))}
    platforms = {}
    for source in config["sources"]:
        required = source == "youtube"
        env = "YOUTUBE_API_KEY" if required else "GITHUB_TOKEN" if source == "github" else None
        module = "googleapiclient" if required else "github" if source == "github" else None
        platforms[source] = {"credential_env": env, "credential_present": bool(os.getenv(env)) if env else None,
                             "credential_required": required, "dependency_available": bool(importlib.util.find_spec(module)) if module else True}
    return {"offline_check_only": True, "dependencies": checks, "platforms": platforms,
            "ready": all(checks.values()) and all(x["dependency_available"] and (not x["credential_required"] or x["credential_present"]) for x in platforms.values())}


def redact(text):
    text = str(text)
    for key in ("GITHUB_TOKEN", "YOUTUBE_API_KEY"):
        if os.getenv(key):
            text = text.replace(os.environ[key], "[REDACTED]")
    return re.sub(r"([?&](?:key|access_token|token)=)[^&\s\"']+", r"\1[REDACTED]", text, flags=re.I)


def native_id(record):
    prefixes = ("nvidia_forum_post_", "github_comment_", "github_issue_", "reddit_comment_", "reddit_post_", "youtube_comment_")
    return next((record["record_id"][len(p):] for p in prefixes if record["record_id"].startswith(p)), record["record_id"])


def content_id(record):
    prefixes = {"nvidia_forum": "nvidia_forum_topic_", "github": "github_issue_", "reddit": "reddit_post_", "youtube": "youtube_video_"}
    return str(record["thread_id"]).removeprefix(prefixes[record["source"]])


def walk_ids(node, pointer=""):
    if isinstance(node, dict):
        if isinstance(node.get("id"), (int, str)):
            yield str(node["id"]), pointer
        for key, child in node.items():
            yield from walk_ids(child, pointer + "/" + str(key).replace("~", "~0").replace("/", "~1"))
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from walk_ids(child, pointer + "/" + str(index))


def normalize(record, record_ref, roots):
    source = record["source"]
    kind = record["source_type"]
    top = kind in ("forum_post", "github_issue", "reddit_post")
    unit_type = "note" if top else "reply" if kind in ("forum_reply", "youtube_reply") or (source == "reddit" and record.get("parent_id", "").startswith("reddit_comment_")) else "comment"
    parent = None
    if not top:
        parent_key = record.get("parent_id")
        if source == "nvidia_forum":
            parent = roots.get((source, record["thread_id"]))
            # The old forum collector kept only a topic-level parent, so do not invent nested reply identity.
            unit_type = "comment"
        elif source == "github":
            parent = content_id(record)
        elif parent_key:
            for prefix in ("reddit_post_", "reddit_comment_", "youtube_comment_"):
                if parent_key.startswith(prefix):
                    parent = parent_key[len(prefix):]
                    break
    raw_score = record.get("score")
    metrics = {}
    unmapped = {}
    if source == "reddit":
        if isinstance(raw_score, (int, float)) and raw_score >= 0:
            metrics["score"] = raw_score
        elif raw_score is not None:
            unmapped["score"] = raw_score
    elif source == "youtube" and raw_score is not None:
        metrics["like_count"] = raw_score
    elif source == "nvidia_forum" and raw_score is not None:
        # Legacy collector mixes reads and likes, keep the ambiguous metric outside comparable metrics.
        unmapped["legacy_reads_or_likes"] = raw_score
    for old, new in (("views", "views"), ("reply_count", "reported_reply_count")):
        value = record.get(old)
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            metrics[new] = value
    metric_pointers = {}
    for name, value in list(metrics.items()):
        field = "score" if name in ("score", "like_count") else "reply_count" if name == "reported_reply_count" else name
        metric_pointers[name] = "/" + field
        metrics[name] = {"raw": value, "value": value}
    provider = record.get("provider_ref")
    return {
        "platform": source, "content_id": content_id(record), "unit_id": native_id(record),
        "unit_type": unit_type, "text_kind": "full_text", "title": record.get("thread_title") or "",
        "text": record.get("text_original", ""), "url": record.get("url"),
        "published_at": record.get("created_at"), "collected_at": record["collected_at"],
        "author_id": record.get("author"), "author_name": None, "parent_unit_id": parent,
        "metrics": metrics, "unmapped_metrics": unmapped,
        "raw_ref": {"file": record_ref, "pointer": "/text_original"},
        "record_ref": {"file": record_ref, "pointer": ""},
        "raw_field": {"text": "/text_original", "metrics": metric_pointers}, "raw_fields": {"provider_record": provider},
        "raw_time": record.get("created_at"), "time_source": "normalized.created_at", "time_unit": "iso8601",
        "profile": "overseas-voc-v1", "provenance_layer": "normalized_collector_record",
        "content_sha256": hashlib.sha256(record.get("text_original", "").encode()).hexdigest(),
    }


def pointer_read(root, ref):
    path = (Path(root) / ref["file"]).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError("Reference escapes run directory")
    node = json.loads(path.read_text(encoding="utf-8"))
    for part in ref["pointer"].split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        node = node[int(key)] if isinstance(node, list) else node[key]
    return node


def validate_package(directory):
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    ids = set()
    count = 0
    for line in (directory / "items.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        identity = (row["platform"], row["content_id"], row["unit_id"])
        if identity in ids:
            raise ValueError("Duplicate source identity")
        ids.add(identity)
        if pointer_read(directory, row["raw_ref"]) != row["text"]:
            raise ValueError("Text does not match raw reference")
        if not stamp(manifest["window"]["start"]) <= stamp(row["published_at"]) < stamp(manifest["window"]["end"]):
            raise ValueError("Record outside configured window")
        if not isinstance(row["text"], str) or not row["text"].strip():
            raise ValueError("Empty text in items")
        stamp(row["collected_at"])
        record = pointer_read(directory, row["record_ref"])
        if not record.get("provider_ref"):
            raise ValueError("Missing provider response link")
        pointer_read(directory, record["provider_ref"])
        count += 1
    if manifest["coverage"]["exported_units"] != count:
        raise ValueError("Manifest count does not match items")
    return {"ok": True, "items": count, "collection_status": manifest["status"]}


def run(config, directory, limit=None, collector_classes=None, *, prepared=False):
    if limit is not None and limit <= 0:
        raise ValueError("--limit must be positive")
    directory = Path(directory).resolve()
    if prepared:
        reservation=json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        saved=json.loads((directory / "confirmed-config.json").read_text(encoding="utf-8"))
        if reservation.get("status") != "configured" or saved != config or (directory / "raw").exists():
            raise ValueError("Reserved run does not match confirmed configuration")
    else:
        directory.mkdir(parents=True, exist_ok=False)
    raw = directory / "raw"
    raw.mkdir()
    (raw / "normalized").mkdir()
    manifest = {"schema_version": "overseas-voc-v1", "run_id": directory.name,
                # Current analysis skill accepts this as an already-created local collection package.
                "collection_mode": "offline", "acquisition_method": "public_api",
                "research_question": config["research_question"], "research_object": config["research_object"],
                "window": {"start": config["date_from"], "end": config["date_to"], "boundary": "[start,end)"},
                "started_at": now(), "status": "running", "sources": {}, "coverage": {"exported_units": 0},
                "config": config, "pilot_limit": limit,
                "limitations": ["Bounded discovery is not full-platform coverage.", "Old GitHub issues and YouTube videos outside discovery window can contain missed in-window comments.", "Forum nested reply parent is not retained by the reused adapter."]}
    write_json(directory / "manifest.json", manifest)
    write_json(directory / "confirmed-config.json", config)
    import collectors
    collectors.RAW = raw
    if collector_classes is None:
        collector_classes = {"nvidia_forum": collectors.NvidiaForumCollector, "reddit": collectors.RedditCollector,
                             "github": collectors.GitHubCollector, "youtube": collectors.YouTubeCollector}
    captures = {}
    statuses = manifest["sources"]
    for source in config["sources"]:
        status = {"status": "running", "captured_units": 0, "warnings": [], "configured_limits": config[source], "pilot_limit": limit}
        statuses[source] = status
        collector = None
        try:
            collector = collector_classes[source](copy.deepcopy(config), limit=limit)
            provider_index = {}
            raw_serial = 0
            original_raw = collector.raw
            original_base = collector.base_record

            def capture_raw(name, payload):
                nonlocal raw_serial
                raw_serial += 1
                name = f"{raw_serial:06d}_{name}"
                original_raw(name, payload)
                import collectors
                file = collector.raw_dir / (collectors.safe_name(name) + ".json")
                for identifier, pointer in walk_ids(payload):
                    provider_index[identifier] = {"file": str(file.relative_to(directory)), "pointer": pointer}

            def capture_record(**values):
                record = original_base(**values)
                record["provider_ref"] = provider_index.get(native_id(record))
                # A stable identity snapshot is retained before any filtering and even on later request failure.
                key = record["record_id"]
                snapshot = "raw/normalized/" + hashlib.sha256(key.encode()).hexdigest() + "_" + uuid4().hex[:12] + ".json"
                write_json(directory / snapshot, record)
                if key in captures:
                    collector.warnings.append(f"duplicate_snapshot: {key}; retained all raw snapshots, selected last captured snapshot")
                captures[key] = (record, snapshot)
                return record

            collector.raw = capture_raw
            collector.base_record = capture_record
            collector.collect()
            status["warnings"] = [redact(x) for x in collector.warnings]
            status["status"] = "partial" if status["warnings"] else "bounded_complete"
        except Exception as error:
            status["status"] = "partial" if any(v[0]["source"] == source for v in captures.values()) else "failed"
            status["error"] = redact(error)
            if collector:
                status["warnings"] = [redact(x) for x in collector.warnings]
        status["captured_units"] = sum(v[0]["source"] == source for v in captures.values())
        write_json(directory / "manifest.json", manifest)
    roots = {(r["source"], r["thread_id"]): native_id(r) for r, _ in captures.values() if r["source_type"] in ("forum_post", "github_issue", "reddit_post")}
    ledger = []
    items = []
    for record, snapshot in captures.values():
        reason = None
        try:
            date = stamp(record.get("created_at"))
            if not stamp(config["date_from"]) <= date < stamp(config["date_to"]):
                reason = "outside_window"
        except (ValueError, TypeError):
            reason = "unknown_published_at"
        if not reason and not record.get("text_original", "").strip():
            reason = "empty_text"
        if not reason and not record.get("provider_ref"):
            reason = "missing_provider_reference"
        if not reason:
            items.append(normalize(record, snapshot, roots))
        ledger.append({"record_id": record["record_id"], "source": record["source"], "status": "excluded" if reason else "exported", "reason": reason, "snapshot": snapshot})
    items.sort(key=lambda r: (r["platform"], r["content_id"], r["unit_id"]))
    for name, rows in (("items.jsonl", items), ("selection-ledger.jsonl", ledger)):
        with (directory / name).open("w", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    manifest["coverage"] = {"captured_units": len(captures), "exported_units": len(items), "excluded_units": sum(x["status"] == "excluded" for x in ledger)}
    identities = {(x["platform"], x["unit_id"]) for x in items}
    manifest["coverage"]["comments_without_exported_parent"] = sum(x["unit_type"] in ("comment", "reply") and (not x["parent_unit_id"] or (x["platform"], x["parent_unit_id"]) not in identities) for x in items)
    for source in config["sources"]:
        statuses[source]["exported_units"] = sum(x["platform"] == source for x in items)
    manifest["status"] = "partial" if any(x["status"] in ("partial", "failed") for x in statuses.values()) else "bounded_complete"
    manifest["finished_at"] = now()
    write_json(directory / "manifest.json", manifest)
    # CSV is a convenience view. JSONL and raw files retain exact text and types.
    with (directory / "items.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        fields = ["platform", "content_id", "unit_id", "unit_type", "title", "text", "published_at", "url"]
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(items)
    validate_package(directory)
    from report import build_report
    build_report(directory)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("preflight", "run"):
        p = sub.add_parser(command)
        p.add_argument("--config", type=Path, required=True)
        if command == "run":
            p.add_argument("--output", type=Path, required=True, help="New directory; existing directories are never overwritten")
            p.add_argument("--limit", type=int)
    sub.add_parser("validate").add_argument("run_dir", type=Path)
    sub.add_parser("report").add_argument("run_dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "report":
            validate_package(args.run_dir)
            from report import build_report
            result = build_report(args.run_dir)
        elif args.command == "validate":
            result = validate_package(args.run_dir)
        else:
            config = load_config(args.config)
            result = preflight(config) if args.command == "preflight" else run(config, args.output, args.limit)
        if args.command == "run":
            from report import build_report
            result=build_report(args.output)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "preflight":
            return 0 if result["ready"] else 2
        return 0 if result.get("status") != "partial" else 2
    except Exception as error:
        print(json.dumps({"ok": False, "error": redact(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())

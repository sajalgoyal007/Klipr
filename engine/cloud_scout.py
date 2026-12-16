"""Small, bounded HTTP-only discovery pool for cloud IPs (no yt-dlp)."""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import quote_plus

import requests

try:
    import feedparser  # type: ignore
except Exception:  # pragma: no cover - optional in minimal envs
    feedparser = None

log = logging.getLogger("klipr.cloud_scout")


def _get(url: str) -> str:
    # Bounded bytes as well as socket time: no multi-megabyte video/player data.
    with requests.get(url, timeout=(1, 2), stream=True, headers={
        "User-Agent": "Klipr/1.0 (public RSS reader)",
    }) as response:
        response.raise_for_status()
        chunks, size = [], 0
        deadline = time.monotonic() + 3
        for chunk in response.iter_content(32768):
            size += len(chunk)
            if size > 2_000_000 or time.monotonic() > deadline:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")


def youtube_snippets(query: str) -> list[dict]:
    html = _get("https://www.youtube.com/results?search_query=" + quote_plus(query + " Hindi shorts"))
    match = re.search(r'(?:var\s+)?ytInitialData\s*=\s*', html)
    if not match:
        return []
    data, _ = json.JSONDecoder().raw_decode(html[match.end():])
    rows = []

    def walk(node):
        if len(rows) >= 8:
            return
        if isinstance(node, dict):
            card = node.get("videoRenderer")
            if card and card.get("videoId"):
                title = "".join(r.get("text", "") for r in card.get("title", {}).get("runs", []))
                description = " ".join(r.get("text", "") for s in card.get("detailedMetadataSnippets", []) for r in s.get("snippetText", {}).get("runs", []))
                rows.append({"id": card["videoId"], "title": title, "summary": description, "source_type": "youtube"})
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(data)
    return rows


def rss_snippets(url: str, source: str) -> list[dict]:
    if feedparser is None:
        return []
    feed = feedparser.parse(_get(url))
    return [{"id": str(e.get("id") or e.get("link") or e.title),
             "title": str(e.title), "summary": re.sub(r"<[^>]+>", " ", str(e.get("summary") or "")),
             "source_type": source} for e in feed.entries[:8] if e.get("title")]


def discover(query: str, subreddit: str) -> list[dict]:
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="cloud-feed")
    tasks = [pool.submit(youtube_snippets, query),
             pool.submit(rss_snippets, "https://news.google.com/rss/search?q=" + quote_plus(query + " when:1d") + "&hl=hi&gl=IN&ceid=IN:hi", "news"),
             pool.submit(rss_snippets, "https://www.reddit.com/r/" + quote_plus(subreddit) + "/hot/.rss", "reddit")]
    done, pending = wait(tasks, timeout=4)
    rows = []
    for task in done:
        try:
            rows.extend(task.result())
        except Exception as exc:
            log.info("Cloud source unavailable: %s", type(exc).__name__)
    for task in pending:
        task.cancel()
    pool.shutdown(wait=False, cancel_futures=True)
    return rows

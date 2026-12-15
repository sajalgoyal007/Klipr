from __future__ import annotations

import logging
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scout
from config import CFG


def _config(**overrides):
    values = dict(
        low_memory_mode=False,
        news_niches=("mystery",),
        reddit_subreddits=("nosleep",),
        scout_news_limit=1,
        scout_reddit_limit=1,
        scout_search_limit=2,
        scout_enrich_limit=2,
        daily_top_n=5,
        min_story_score=40,
    )
    values.update(overrides)
    return replace(CFG, **values)


def _db() -> Mock:
    db = Mock()
    db.get_active_channels.return_value = []
    db.get_settings.return_value = {}
    db.existing_source_ids.return_value = []
    db.get_queued_ideas.return_value = []
    return db


def _brain() -> Mock:
    brain = Mock()
    brain.find_duplicate.return_value = False
    return brain


def _entry() -> dict:
    return {
        "video_id": "vid12345678",
        "title": "रहस्य: गायब हुआ आदमी",
        "description": "अजीब सबूत मिला, पुलिस जांच जारी",
        "views": 1200,
        "duration_seconds": 30,
        "published_ts": int(time.time()) - 3600,
        "url": "https://www.youtube.com/watch?v=vid12345678",
    }


class CloudScoutTests(unittest.TestCase):
    def test_low_memory_scores_snippets_without_ytdlp(self):
        db = _db()
        entry = _entry()
        started = time.monotonic()
        with patch.object(scout, "Brain", return_value=_brain()), \
             patch.object(scout, "search_youtube", return_value=[entry]) as search, \
             patch.object(scout, "fetch_ytdlp_info",
                          side_effect=AssertionError("yt-dlp enrichment must be skipped")) as info, \
             patch.object(scout, "fetch_transcript",
                          side_effect=AssertionError("yt-dlp transcript must be skipped")) as transcript, \
             patch.object(scout, "fetch_youtube_trending",
                          side_effect=AssertionError("yt-dlp trending must be skipped")) as trending, \
             patch.object(scout, "fetch_google_news", return_value=[]), \
             patch.object(scout, "fetch_reddit_hot", return_value=[]), \
             patch.object(scout.time, "sleep", return_value=None):
            rows = scout.scout_once(db=db, config=_config(low_memory_mode=True), dry_run=True)
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 5.0)
        self.assertEqual(search.call_count, 1)
        info.assert_not_called()
        transcript.assert_not_called()
        trending.assert_not_called()
        queued = [row for row in rows if row.get("status") == "queued"]
        self.assertEqual([row["title"] for row in queued], [entry["title"]])
        self.assertEqual(queued[0]["source_type"], "youtube")

    def test_slow_search_is_bounded_in_fast_mode(self):
        db = _db()
        gate = threading.Event()

        def slow_search(query, limit=2, sort="date"):
            gate.wait(10)
            return []

        started = time.monotonic()
        with patch.object(scout, "YOUTUBE_FAST_TIMEOUT_SECONDS", 0.05), \
             patch.object(scout, "Brain", return_value=_brain()), \
             patch.object(scout, "search_youtube", side_effect=slow_search) as search, \
             patch.object(scout, "fetch_ytdlp_info",
                          side_effect=AssertionError("no enrichment after timeout")) as info, \
             patch.object(scout, "fetch_google_news", return_value=[]), \
             patch.object(scout, "fetch_reddit_hot", return_value=[]), \
             patch.object(scout.time, "sleep", return_value=None):
            scout.scout_once(db=db, config=_config(low_memory_mode=True), dry_run=True)
        elapsed = time.monotonic() - started
        gate.set()

        self.assertLess(elapsed, 1.0)
        search.assert_called_once()
        info.assert_not_called()

    def test_raised_bot_check_stops_remaining_youtube_calls(self):
        db = _db()
        with patch.object(scout, "Brain", return_value=_brain()), \
             patch.object(scout, "search_youtube",
                          side_effect=RuntimeError("ERROR: Sign in to confirm you're not a bot")) as search, \
             patch.object(scout, "fetch_ytdlp_info",
                          side_effect=AssertionError("no enrichment after bot check")) as info, \
             patch.object(scout, "fetch_youtube_trending",
                          side_effect=AssertionError("no trending after bot check")) as trending, \
             patch.object(scout, "fetch_google_news", return_value=[]) as news, \
             patch.object(scout, "fetch_reddit_hot", return_value=[]) as reddit, \
             patch.object(scout.time, "sleep", return_value=None):
            scout.scout_once(db=db, config=_config(), dry_run=True)

        self.assertEqual(search.call_count, 1)
        info.assert_not_called()
        trending.assert_not_called()
        news.assert_called_once()
        reddit.assert_called_once()

    def test_swallowed_media_bot_check_stops_remaining_youtube_calls(self):
        db = _db()
        calls = []

        def fake_search(query, limit=2, sort="date"):
            calls.append(query)
            logging.getLogger("klipr.media").warning(
                "yt-dlp flat extraction failed for %r: Sign in to confirm you're not a bot",
                query,
            )
            return []

        with patch.object(scout, "Brain", return_value=_brain()), \
             patch.object(scout, "search_youtube", side_effect=fake_search) as search, \
             patch.object(scout, "fetch_youtube_trending",
                          side_effect=AssertionError("no trending after bot check")) as trending, \
             patch.object(scout, "fetch_google_news", return_value=[]) as news, \
             patch.object(scout, "fetch_reddit_hot", return_value=[]) as reddit, \
             patch.object(scout.time, "sleep", return_value=None):
            scout.scout_once(db=db, config=_config(), dry_run=True)

        self.assertEqual(len(calls), 1)
        self.assertEqual(search.call_count, 1)
        trending.assert_not_called()
        news.assert_called_once()
        reddit.assert_called_once()


if __name__ == "__main__":
    unittest.main()

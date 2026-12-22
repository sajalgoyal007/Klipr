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
    db.is_posted_topic.return_value = None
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
             patch("cloud_scout.discover", return_value=[{"id":entry["video_id"],"title":entry["title"],"summary":entry["description"],"source_type":"youtube"}]) as search, \
             patch.object(scout, "search_youtube", side_effect=AssertionError("no yt-dlp search")), \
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

    def test_cloud_source_wait_is_bounded(self):
        import cloud_scout
        db = _db()
        gate = threading.Event()

        def slow_search(*args):
            gate.wait(10)
            return []

        started = time.monotonic()
        try:
            with patch.object(cloud_scout, "youtube_snippets", side_effect=slow_search), \
                 patch.object(cloud_scout, "rss_snippets", return_value=[]):
                cloud_scout.discover("mystery", "nosleep")
            self.assertLess(time.monotonic() - started, 5.0)
        finally:
            gate.set()

    def test_raised_bot_check_stops_remaining_youtube_calls(self):
        db = _db()
        with patch.object(scout, "Brain", return_value=_brain()), \
             patch("cloud_scout.discover", return_value=[]) as cloud, \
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
        cloud.assert_called_once()
        news.assert_not_called()
        reddit.assert_not_called()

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
             patch("cloud_scout.discover", return_value=[]) as cloud, \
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
        cloud.assert_called_once()
        news.assert_not_called()
        reddit.assert_not_called()

    def test_calibration_and_low_quality_floor(self):
        for source in ("youtube", "news", "reddit"):
            score = scout.cloud_story_score("रहस्य: रात में गायब हुआ आदमी?", "पुलिस को मिले अजीब सबूत", source)
            self.assertGreaterEqual(score, 65)
            self.assertLessEqual(score, 95)
        self.assertLess(scout.cloud_story_score("Top 10 facts and tips", "", "youtube"), 60)
        self.assertLess(scout.cloud_story_score("Hi", "", "reddit"), 60)

    def test_youtube_http_snippet_parser(self):
        import cloud_scout
        import json
        data = {"contents": [{"videoRenderer": {"videoId": "vid12345678", "title": {"runs": [{"text": "एक रहस्यमयी कहानी"}]}}}]}
        with patch.object(cloud_scout, "_get", return_value="var ytInitialData = " + json.dumps(data) + ";"):
            rows = cloud_scout.youtube_snippets("रहस्य")
        self.assertEqual(rows[0]["title"], "एक रहस्यमयी कहानी")


    def test_targeted_excerpt_and_hook_gate(self):
        import cloud_scout

        entry = {
            "title": "ISRO's APPLE Satellite and the Bullock-Cart Test",
            "hook_terms": ["APPLE", "bullock cart", "non magnetic", "150"],
        }
        text = (
            "APPLE was India's first experimental communication satellite. "
            "It was designed and built in industrial sheds. "
            "Engineers used a bullock cart to provide a non-magnetic environment "
            "for the antenna test. Hiring the cart cost about ₹150 for the test."
        )
        packet = {"facts": [{"fact_id": "stale-01", "statement": text}]}
        self.assertEqual(cloud_scout.missing_hook_terms(entry["hook_terms"], packet), [])
        stale = {"facts": [{"fact_id": "stale-01", "statement": text.split(". ")[0]}]}
        self.assertEqual(
            cloud_scout.missing_hook_terms(entry["hook_terms"], stale),
            ["bullock cart", "non magnetic", "150"],
        )
        excerpt = cloud_scout._targeted_excerpt(text, entry["hook_terms"])
        self.assertIn("bullock cart", excerpt)
        self.assertIn("150", excerpt)
        self.assertNotIn("industrial sheds", excerpt)

    def _curated_payload(self, source_id="living-root-bridges-meghalaya", score=69):
        import cloud_scout
        entry = next(e for e in cloud_scout.load_story_bank() if e["id"] == source_id)
        return {
            "title": entry["title"],
            "source_video_id": source_id,
            "source_type": "story_bank",
            "story_score": score,
            "views": 0,
            "velocity_multiplier": 0.0,
            "video_mode": "cinematic_story",
            "metadata": {"fact_packet": entry["fact_packet"]},
        }

    def test_curated_story_bank_score_69_not_dropped_by_discovery_floor(self):
        import cloud_scout
        db, brain, seen = _db(), _brain(), set()
        generic = {
            "title": "Wikipedia: An Obscure Village in Bihar",
            "source_video_id": "wikipedia:obscure-village",
            "source_type": "wikipedia",
            "story_score": 69,
            "views": 0,
            "velocity_multiplier": 0.0,
        }
        with patch.object(cloud_scout, "is_denied_topic", return_value=False):
            curated_row = scout._record(
                db, brain, seen, self._curated_payload(), "mystery",
                dry_run=True, config=_config(min_story_score=70),
            )
            generic_row = scout._record(
                db, brain, seen, generic, "mystery",
                dry_run=True, config=_config(min_story_score=70),
            )
        self.assertEqual(curated_row["status"], "queued")
        self.assertEqual(generic_row["status"], "skipped")
        self.assertEqual(generic_row["skip_reason"], "Low story score (69/100)")

    def test_curated_story_bank_score_69_survives_daily_curation(self):
        db = _db()
        curated = {**self._curated_payload(), "id": 901, "status": "queued"}
        generic_low = {
            "id": 902, "title": "Wikipedia: An Obscure Village in Bihar",
            "source_type": "wikipedia", "story_score": 69, "status": "queued",
        }
        higher = [
            {"id": 900 + i, "title": f"News Story Number {i}", "source_type": "news",
             "story_score": 80 + i, "status": "queued"}
            for i in range(3, 9)
        ]
        db.get_queued_ideas.return_value = higher + [curated, generic_low]
        kept = scout.curate_daily_top(db, config=_config(daily_top_n=5), dry_run=False)
        kept_ids = {row["id"] for row in kept}
        self.assertIn(901, kept_ids)
        self.assertNotIn(902, kept_ids)
        db.skip_idea.assert_any_call(902, "Low story score (69/100)")

    def test_supporting_facts_drop_browser_chrome(self):
        import cloud_scout

        fragment = (
            "You are using an outdated browser. Invest in Apple, Nvidia and more. "
            "Engineers put APPLE on a bullock cart for a non-magnetic test. "
            "The bullock cart hire cost ₹150 for the antenna experiment."
        )
        facts = cloud_scout._clean_supporting_facts(
            fragment,
            "https://example.com/report",
            ["APPLE", "bullock cart", "non magnetic", "150"],
            "support-test",
        )
        statements = " ".join(str(f["statement"]) for f in facts)
        self.assertNotIn("outdated browser", statements)
        self.assertNotIn("Nvidia", statements)
        self.assertIn("bullock cart", statements)
        self.assertIn("150", statements)


if __name__ == "__main__":
    unittest.main()

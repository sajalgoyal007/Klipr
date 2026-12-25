"""Regression tests for zero-review V2 auto-publish and 2026 Shorts SEO."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api_server import StudioService, _v2_publish_eligibility
from producer import v2_auto_publish_ready, v2_duration_verified, v2_hard_qa_verified
from uploader import build_upload_metadata, publish_draft
from youtube_metadata import (
    MAX_BACKEND_TAG_CHARS,
    MAX_BACKEND_TAG_TOTAL,
    MAX_HASHTAGS,
    MAX_TITLE_CHARS,
    build_youtube_metadata,
    sanitize_backend_tags,
    sanitize_youtube_title,
)


HASHTAG_RE = re.compile(r"#[A-Za-z0-9_]+")
BANNED_TAGS = {"#viral", "#trending", "#fyp", "#explore", "#reels", "#short"}


def _draft(qa_score: int, *, warnings: list[str] | None = None, **overrides):
    metadata = {
        "pipeline": "cinematic_story",
        "qa_score": qa_score,
        "qa_status": "passed",
        "qa_breakdown": {"factual_grounding": 25},
        "qa_warnings": warnings if warnings is not None else ["weak incident"],
        "qa_hard_failures": [],
        "has_unsupported_number_or_fact": False,
        "controller_checks": {
            "audio_ok": True, "captions_ok": True, "visuals_ok": True,
            "duration_ok": True, "size_ok": True,
        },
        "duration_seconds": 32.4,
        "video_duration": 32.38,
        "vo_duration": 32.31,
        "file_size_bytes": 1_240_000,
        "review_required": True,
    }
    metadata.update(overrides.pop("metadata", {}))
    draft = {
        "id": 58,
        "idea_id": 723,
        "status": "review",
        "video_mode": "cinematic_story",
        "metadata": metadata,
    }
    draft.update(overrides)
    return draft


class V2AutoPublishTests(unittest.TestCase):
    def _service_db(self, draft, *, v2_auto_publish=True, collision=None):
        idea = {"id": draft["idea_id"], "status": "queued", "title": "Lothal and the Ancient Dockyard Debate"}
        db = Mock()
        db.get_idea.return_value = idea
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 3
        db.is_posted_topic.return_value = collision
        db.get_settings.return_value = {
            "mode": "autopilot", "auto_publish": True,
            "v2_auto_publish": v2_auto_publish,
        }
        return db, idea

    def test_qa_84_and_qa_91_with_non_blocking_warnings_auto_publish(self):
        for score in (84, 91):
            with self.subTest(qa_score=score):
                draft = _draft(
                    score,
                    warnings=[
                        "weak incident: REPAIRABLE: strengthen the opening stake",
                        "alignment_fallback:word_coverage",
                    ],
                )
                db, _idea = self._service_db(draft)
                with patch("db.Database", return_value=db), \
                     patch("producer.Producer") as producer, \
                     patch("uploader.publish_draft", return_value={"published": True, "video_id": "yt123"}) as publish:
                    producer.return_value.run.return_value = draft
                    result = StudioService().produce(723)
                publish.assert_called_once_with(db, draft, allow_v2=True)
                self.assertTrue(result["publish"]["published"])
                self.assertEqual(result["draft_status"], "posted")

    def test_grounded_75_with_25_grounding_passes_hard_qa(self):
        metadata = _draft(77, warnings=["cleanly grounded 25/25 script accepted under the 75/100 grounded allowance"])["metadata"]
        self.assertTrue(v2_hard_qa_verified(metadata))
        self.assertTrue(v2_duration_verified(metadata))
        # 79/100 with grounding < 25 stays blocked.
        lower = dict(metadata, qa_score=79, qa_breakdown={"factual_grounding": 20})
        self.assertFalse(v2_hard_qa_verified(lower))
        # Unsupported fact fails regardless of score.
        self.assertFalse(v2_hard_qa_verified(dict(metadata, has_unsupported_number_or_fact=True)))
        # Any hard failure blocks.
        self.assertFalse(v2_hard_qa_verified(dict(metadata, qa_hard_failures=["invented date"])))

    def test_optional_missing_controller_check_booleans_do_not_block(self):
        metadata = _draft(91)["metadata"]
        # Only known non-critical optional keys are absent; all 5 core media checks pass.
        self.assertTrue(v2_hard_qa_verified(metadata))
        ready, reason = v2_auto_publish_ready(metadata, {"id": 723}, Mock(is_posted_topic=Mock(return_value=None), count_drafts_today=Mock(return_value=1), daily_limit=Mock(return_value=3)), {"v2_auto_publish": True})
        self.assertTrue(ready, reason)

    def test_dedup_excludes_own_completed_idea_but_keeps_other_collisions(self):
        from db import _fingerprint, _normalize_row, _topics_collide

        own = _fingerprint(_normalize_row({"id": 723, "source_video_id": "lothal-dockyard-indus-valley", "title": "Lothal and the Ancient Dockyard Debate"}, from_idea=True))
        other = _fingerprint(_normalize_row({"id": 10, "source_video_id": "isro-apple-bullock-cart", "title": "ISRO APPLE Satellite"}, from_idea=True))
        # Excluding own idea prevents the self-collision that kept QA 84/91 in review.
        self.assertTrue(_topics_collide(own, own))
        db = SimpleNamespace(
            is_posted_topic=Mock(return_value=None),
            count_drafts_today=Mock(return_value=1),
            daily_limit=Mock(return_value=3),
        )
        draft = _draft(84)
        eligible, reason = _v2_publish_eligibility(draft, {"id": 723}, {"v2_auto_publish": True}, db)
        self.assertTrue(eligible, reason)
        db.is_posted_topic.assert_called_once_with({"id": 723}, exclude_idea_id=723)
        db.is_posted_topic.return_value = other
        eligible, reason = _v2_publish_eligibility(draft, {"id": 723}, {"v2_auto_publish": True}, db)
        self.assertFalse(eligible)
        self.assertEqual(reason, "duplicate_topic_already_posted")

    def test_v2_auto_publish_false_keeps_review_hold(self):
        draft = _draft(91)
        db, _idea = self._service_db(draft, v2_auto_publish=False)
        with patch("db.Database", return_value=db), \
             patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(723)
        publish.assert_not_called()
        self.assertEqual(result["publish"]["reason"], "v2_auto_publish=false (review mode)")


class YouTubeMetadataTests(unittest.TestCase):
    def _spam_draft(self):
        return {
            "id": 1,
            "title": "#Short #viral लोथल और प्राचीन बंदरगाह का रहस्य 🔥🔥 #trending #fyp #explore #reels",
            "description": "#Short #viral #fyp #trending #explore #reels",
            "tags": [
                "#Short", "#viral", "#fyp", "#trending", "v2:metadata=cinematic_story",
                "review_required", "v2", "cinematic_story", "lothal dockyard",
            ],
            "status": "review",
            "video_mode": "cinematic_story",
            "metadata": {
                "fact_packet": {
                    "topic": "Lothal and the Ancient Dockyard Debate",
                    "source_urls": ["https://asi.nic.in/pages/WorldHeritageSites"],
                    "facts": [
                        {"statement": "Lothal is an ancient Indus Valley Civilization site in Gujarat."},
                        {"statement": "The site is known for a large basin often identified as a dockyard."},
                    ],
                },
                "source_urls": ["https://asi.nic.in/pages/WorldHeritageSites"],
            },
        }

    def test_title_sanitizer_strips_spam_and_caps_and_caps_length(self):
        title = sanitize_youtube_title(
            "#Short #viral #fyp #trending LOTHAL DOCKYARD का सच 🔥🔥 " + "हैरान करने वाला " * 20
        )
        self.assertLessEqual(len(title), MAX_TITLE_CHARS)
        self.assertNotIn("#", title)
        self.assertFalse(HASHTAG_RE.search(title))
        self.assertNotIn("🔥", title)
        self.assertNotIn("LOTHAL", title)
        self.assertIn("Lothal", title)

    def test_metadata_builder_produces_clean_unique_structured_output(self):
        draft = self._spam_draft()
        clean = build_youtube_metadata(draft, idea={"title": "Lothal and the Ancient Dockyard Debate"})
        title, description, hashtags, tags = (
            clean["title"], clean["description"], clean["hashtags"], clean["tags"]
        )
        self.assertLessEqual(len(title), MAX_TITLE_CHARS)
        self.assertNotIn("#", title)
        self.assertFalse(HASHTAG_RE.search(title))

        lines = [line for line in description.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 4)
        self.assertNotEqual(description.strip(), title)
        self.assertIn("लोथल", lines[0])
        self.assertIn("Lothal", lines[0])
        self.assertIn("?", lines[1])
        self.assertIn("asi.nic.in", lines[2])
        self.assertNotIn("https://", lines[2])
        self.assertIn("AI", lines[2])
        self.assertEqual(lines[-1], " ".join(hashtags))

        combined_hashtags = HASHTAG_RE.findall(title + " " + description)
        self.assertGreaterEqual(len(combined_hashtags), 3)
        self.assertLessEqual(len(combined_hashtags), MAX_HASHTAGS)
        self.assertEqual(len(set(h.lower() for h in combined_hashtags)), len(combined_hashtags))
        self.assertFalse(BANNED_TAGS.intersection(h.lower() for h in combined_hashtags))
        self.assertTrue(combined_hashtags[0].lower() == "#shorts" or "#Shorts" in combined_hashtags)

        self.assertGreaterEqual(len(tags), 5)
        self.assertLessEqual(len(tags), 8)
        self.assertTrue(all(len(tag) < MAX_BACKEND_TAG_CHARS and "#" not in tag for tag in tags))
        self.assertLess(sum(len(tag) for tag in tags), MAX_BACKEND_TAG_TOTAL)
        self.assertFalse(any(tag.startswith("v2") or tag == "review_required" for tag in tags))
        self.assertTrue(any("lothal" in tag for tag in tags))

    def test_backend_tags_keep_five_to_eight_clean_phrase_variants(self):
        tags = sanitize_backend_tags(
            ["#Short", "#viral", "#fyp", "#trending", "v2:metadata=x", "review_required", ""],
            title="अपहरण और अफगानिस्तान का सफर",
            english_entity="Indian Airlines Flight 814",
            fact_text="Kandahar, Kathmandu, Delhi",
            description="अपहरण और अफगानिस्तान (Indian Airlines Flight 814)",
        )
        self.assertGreaterEqual(len(tags), 5)
        self.assertLessEqual(len(tags), 8)
        self.assertTrue(all(len(t) < 30 and "#" not in t for t in tags))
        self.assertLess(sum(len(t) for t in tags), 500)
        self.assertTrue(any("apaharan" in t or "afghanistan" in t for t in tags))
        self.assertTrue(any("indian" in t or "kandahar" in t for t in tags))
        self.assertFalse(any("v2" in t or "viral" in t or "fyp" in t for t in tags))

    def test_upload_payload_uses_clean_seo_and_keeps_synthetic_disclosure(self):
        draft = self._spam_draft()
        payload = build_upload_metadata(draft, allow_v2=True)
        self.assertIs(payload["status"]["containsSyntheticMedia"], True)
        self.assertEqual(payload["status"]["privacyStatus"], "public")
        self.assertEqual(payload["snippet"]["title"], build_youtube_metadata(draft)["title"])
        self.assertEqual(payload["snippet"]["description"], build_youtube_metadata(draft)["description"])
        self.assertEqual(payload["snippet"]["tags"], build_youtube_metadata(draft)["tags"])
        self.assertNotIn("#", payload["snippet"]["title"])


class V2PublishGateDecouplingTests(unittest.TestCase):
    def _service_db(self, draft, *, v2_auto_publish, auto_publish):
        idea = {"id": draft["idea_id"], "status": "queued", "title": "Lothal and the Ancient Dockyard Debate"}
        db = Mock()
        db.get_idea.return_value = idea
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 3
        db.is_posted_topic.return_value = None
        db.get_settings.return_value = {
            "mode": "autopilot",
            "auto_publish": auto_publish,
            "v2_auto_publish": v2_auto_publish,
        }
        return db, idea

    def test_v2_draft_publishes_when_v2_enabled_even_if_legacy_auto_publish_false(self):
        draft = _draft(91)
        db, _idea = self._service_db(draft, v2_auto_publish=True, auto_publish=False)
        with patch("db.Database", return_value=db), \
             patch("producer.Producer") as producer, \
             patch("uploader.publish_draft", return_value={"published": True, "video_id": "yt123"}) as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(723)
        publish.assert_called_once_with(db, draft, allow_v2=True)
        self.assertTrue(result["publish"]["published"])

        # uploader-level gate must also allow V2 when allow_v2=True and v2_auto_publish=True.
        db2 = Mock()
        db2.get_settings.return_value = {
            "mode": "autopilot",
            "auto_publish": False,
            "v2_auto_publish": True,
            "youtube_connected": True,
        }
        with patch("uploader._global_publish_lock") as lock, \
             patch("uploader._publish_draft_locked", return_value={"published": True, "video_id": "yt999"}) as locked:
            lock.return_value.__enter__ = Mock(return_value=None)
            lock.return_value.__exit__ = Mock(return_value=False)
            out = publish_draft(db2, draft, allow_v2=True)
        self.assertTrue(out["published"])
        locked.assert_called_once()

    def test_v2_draft_blocked_when_v2_auto_publish_false_even_if_legacy_auto_publish_true(self):
        draft = _draft(91)
        db, _idea = self._service_db(draft, v2_auto_publish=False, auto_publish=True)
        with patch("db.Database", return_value=db), \
             patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(723)
        publish.assert_not_called()
        self.assertEqual(result["publish"]["reason"], "v2_auto_publish=false (review mode)")

        db2 = Mock()
        db2.get_settings.return_value = {
            "mode": "autopilot",
            "auto_publish": True,
            "v2_auto_publish": False,
            "youtube_connected": True,
        }
        with patch("uploader._global_publish_lock") as lock, \
             patch("uploader._publish_draft_locked") as locked:
            out = publish_draft(db2, draft, allow_v2=True)
        self.assertFalse(out["published"])
        self.assertEqual(out["reason"], "auto_publish disabled")
        lock.assert_not_called()
        locked.assert_not_called()

    def test_legacy_non_v2_draft_blocked_when_auto_publish_false_even_if_v2_enabled(self):
        legacy = {
            "id": 59,
            "idea_id": 724,
            "status": "waiting_ok",
            "video_mode": "slideshow",
            "tags": [],
            "metadata": {},
            "title": "Legacy slideshow draft",
        }
        idea = {"id": 724, "status": "queued", "title": "Legacy topic"}
        db = Mock()
        db.get_idea.return_value = idea
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 3
        db.is_posted_topic.return_value = None
        db.get_settings.return_value = {
            "mode": "autopilot",
            "auto_publish": False,
            "v2_auto_publish": True,
        }
        with patch("db.Database", return_value=db), \
             patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = legacy
            result = StudioService().produce(724)
        publish.assert_not_called()
        self.assertNotEqual(result.get("draft_status"), "posted")

        db2 = Mock()
        db2.get_settings.return_value = {
            "mode": "autopilot",
            "auto_publish": False,
            "v2_auto_publish": True,
            "youtube_connected": True,
        }
        with patch("uploader._global_publish_lock") as lock, \
             patch("uploader._publish_draft_locked") as locked:
            out = publish_draft(db2, legacy, allow_v2=False)
        self.assertFalse(out["published"])
        self.assertEqual(out["reason"], "auto_publish disabled")
        lock.assert_not_called()
        locked.assert_not_called()


if __name__ == "__main__":
    unittest.main()

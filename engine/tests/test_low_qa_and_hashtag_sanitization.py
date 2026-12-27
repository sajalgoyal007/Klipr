"""Regression tests for low-QA auto-publish hold and single-token hashtags."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api_server import _v2_publish_eligibility
from producer import _v2_qa_gate_passed, v2_auto_publish_ready, v2_hard_qa_verified
from uploader import build_upload_metadata
from youtube_metadata import build_hashtags, build_youtube_metadata, public_hashtag_tokens
from tests.test_v2_overnight_fixes import _SCENE_TEXTS, _valid_package
from tests.test_v2_relaxation_failover import _curated_packet


HASHTAG_RE = re.compile(r"#[^\s#]+")


def _curated_meta(score: int, payoff: int = 0, grounding: int = 25, **extra):
    meta = {
        "pipeline": "cinematic_story",
        "qa_score": score,
        "qa_status": "passed",
        "qa_breakdown": {"factual_grounding": grounding, "hook": 0, "payoff": payoff},
        "qa_warnings": ["curated 3-fact story accepted with weak conflict/payoff"],
        "qa_hard_failures": [],
        "has_unsupported_number_or_fact": False,
        "curated_three_fact": True,
        "controller_checks": {
            "audio_ok": True, "captions_ok": True, "visuals_ok": True,
            "duration_ok": True, "size_ok": True,
        },
        "duration_seconds": 19.0,
        "video_duration": 19.0,
        "vo_duration": 19.0,
        "file_size_bytes": 4_779_628,
    }
    meta.update(extra)
    return meta


class LowQaAutoPublishHoldTests(unittest.TestCase):
    def _db(self):
        return SimpleNamespace(
            is_posted_topic=Mock(return_value=None),
            count_drafts_today=Mock(return_value=1),
            daily_limit=Mock(return_value=2),
        )

    def test_reel_61_shaped_63_no_payoff_renders_to_review_but_is_held(self):
        meta = _curated_meta(63, payoff=0)
        draft = {"id": 61, "idea_id": 748, "status": "review", "metadata": meta}
        idea = {"id": 748, "title": "Jatinga's Bird Phenomenon"}
        # Rendering gate still accepts curated 60-79 (a review draft is created).
        qa = {
            "passed": True, "score": 63, "grounding": 25,
            "has_unsupported_number_or_fact": False,
        }
        self.assertTrue(_v2_qa_gate_passed(qa, _valid_package(_SCENE_TEXTS), _curated_packet()))
        # Auto-publish gates must hold it in review.
        self.assertFalse(v2_hard_qa_verified(meta))
        ready, reason = v2_auto_publish_ready(meta, idea, self._db(), {"v2_auto_publish": True})
        self.assertFalse(ready)
        self.assertEqual(reason, "v2_hard_qa_not_verified")
        eligible, reason = _v2_publish_eligibility(draft, idea, {"v2_auto_publish": True}, self._db())
        self.assertFalse(eligible)
        self.assertEqual(reason, "v2_hard_qa_not_verified")

    def test_score_76_payoff_0_is_held_in_review(self):
        meta = _curated_meta(76, payoff=0)
        draft = {"id": 80, "idea_id": 748, "status": "review", "metadata": meta}
        self.assertFalse(v2_hard_qa_verified(meta))
        eligible, reason = _v2_publish_eligibility(
            draft, {"id": 748}, {"v2_auto_publish": True}, self._db()
        )
        self.assertFalse(eligible)
        self.assertEqual(reason, "v2_hard_qa_not_verified")

    def test_score_63_hook_0_payoff_10_is_held_in_review(self):
        meta = _curated_meta(63, payoff=10, hook=0)
        draft = {"id": 81, "idea_id": 748, "status": "review", "metadata": meta}
        self.assertFalse(v2_hard_qa_verified(meta))
        eligible, reason = _v2_publish_eligibility(
            draft, {"id": 748}, {"v2_auto_publish": True}, self._db()
        )
        self.assertFalse(eligible)
        self.assertEqual(reason, "v2_hard_qa_not_verified")

    def test_score_78_payoff_10_is_eligible(self):
        meta = _curated_meta(78, payoff=10)
        draft = {"id": 82, "idea_id": 748, "status": "review", "metadata": meta}
        self.assertTrue(v2_hard_qa_verified(meta))
        eligible, reason = _v2_publish_eligibility(
            draft, {"id": 748}, {"v2_auto_publish": True}, self._db()
        )
        self.assertTrue(eligible, reason)


class HashtagSanitizationTests(unittest.TestCase):
    def test_build_hashtags_never_emits_spaces_or_dup_base_words(self):
        tags = build_hashtags(
            ["#assam birds", "assam birds", "ghatna anokhi", "#ghatna anokhi"],
            english_entity="Jatinga's Bird Phenomenon",
            fact_text="Jatinga is a village in Assam, India.",
        )
        self.assertGreaterEqual(len(tags), 3)
        self.assertLessEqual(len(tags), 5)
        self.assertTrue(all(" " not in tag and "\t" not in tag for tag in tags))
        bases = [t.lstrip("#").lower().rstrip("s") for t in tags]
        self.assertEqual(len(bases), len(set(bases)))

    def test_public_hashtag_tokens_single_token_dedup_and_cap(self):
        tokens = public_hashtag_tokens(
            ["#Shorts", "#JatingaSBirdPhenomenon", "#Jatinga", "#IndianHistory", "#AssamBirds"]
        )
        self.assertGreaterEqual(len(tokens), 3)
        self.assertLessEqual(len(tokens), 5)
        self.assertTrue(all(" " not in t and not t.startswith("#") for t in tokens))
        self.assertNotIn("jatinga", tokens)  # base-word duplicate of jatingasbirdphenomenon

    def test_upload_payload_never_contains_spaced_hashtags(self):
        draft = {
            "id": 61,
            "status": "review",
            "title": "असम के इस गाँव में पक्षी अचानक क्यों भटक जाते हैं",
            "description": "जतिंगा के पक्षी #assam birds #ghatna anokhi",
            "tags": ["#assam birds", "ghatna anokhi", "jatinga"],
            "metadata": {
                "fact_packet": {
                    "topic": "Jatinga's Bird Phenomenon",
                    "facts": [
                        {"statement": "Jatinga is a village in Assam, India."},
                        {"statement": "Birds become disoriented on some foggy, dark nights."},
                    ],
                    "source_urls": ["https://www.britannica.com/place/Assam"],
                }
            },
        }
        payload = build_upload_metadata(draft, allow_v2=True)
        description = payload["snippet"]["description"]
        last_line = [line for line in description.splitlines() if line.strip()][-1]
        self.assertNotIn("#assam birds", last_line)
        self.assertNotIn("#ghatna anokhi", last_line)
        self.assertTrue(all(" " not in tag for tag in last_line.split()))
        self.assertEqual(HASHTAG_RE.findall(last_line), last_line.split())
        self.assertLessEqual(len(last_line.split()), 5)

    def test_stored_public_tags_for_jatinga_are_clean(self):
        draft = {
            "title": "असम के इस गाँव में पक्षी अचानक क्यों भटक जाते हैं",
            "description": "",
            "tags": ["#assam birds", "ghatna anokhi", "jatinga"],
            "metadata": {
                "fact_packet": {
                    "topic": "Jatinga's Bird Phenomenon",
                    "facts": [{"statement": "Jatinga is a village in Assam, India."}],
                    "source_urls": ["https://www.britannica.com/place/Assam"],
                }
            },
        }
        clean = build_youtube_metadata(draft, idea={"title": "Jatinga's Bird Phenomenon"})
        public_tags = public_hashtag_tokens(clean["hashtags"])
        self.assertGreaterEqual(len(public_tags), 3)
        self.assertLessEqual(len(public_tags), 5)
        self.assertTrue(all(" " not in tag for tag in public_tags))
        self.assertNotIn("assam birds", public_tags)
        self.assertNotIn("ghatna anokhi", public_tags)


if __name__ == "__main__":
    unittest.main()
